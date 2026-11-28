"""Host-agent V3: verification pack + verdict merge (no API key required)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import llm_verify  # noqa: E402
import util  # noqa: E402

REPORT = "\n".join(
    [
        "# 对比",
        "",
        "2024 年 B 公司营收 100 亿元，高于 A 公司的 120 亿元[1]。",
        "",
        "2024 年 A 公司营收 120 亿元[1]。",
        "",
        "## 参考来源",
        "",
        "1. 对比财报 https://example.org/a",
    ]
)
SNAPSHOT = "2024年A公司营收120亿元，高于B公司的100亿元。"


def make_run(root: Path) -> tuple[Path, Path]:
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True)
    text = SNAPSHOT
    (run_dir / "snapshots" / "s1.md").write_bytes(text.encode("utf-8"))
    util.write_jsonl(
        run_dir / "sources.jsonl",
        [
            {
                "source_id": "s1",
                "url": "https://example.org/a",
                "final_url": "https://example.org/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_bytes(text.encode("utf-8")),
                "snapshot_path": "snapshots/s1.md",
                "title": "对比财报",
                "published_at": util.now_iso(),
            }
        ],
    )
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "host",
            "status": "running",
            "snapshot_hashes": {
                "s1": util.sha256_bytes(text.encode("utf-8")),
            },
        },
    )
    report = root / "report.md"
    report.write_bytes(REPORT.encode("utf-8"))
    return run_dir, report


class HostPackTests(unittest.TestCase):
    def test_reversed_comparison_is_supportable_deterministically(self) -> None:
        """The deterministic layer cannot see the reversal: that is the known limit."""
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            summary = audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="none",
            )
            self.assertEqual(summary["passed"], 2, summary["counts"])

    def test_pack_is_written_and_lists_every_fact_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            summary = audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host",
            )
            self.assertFalse(summary["llm"]["ran"])
            self.assertTrue(summary["llm"]["waiting_for_verdicts"])
            self.assertEqual(summary["llm"]["claims"], 2)
            pack = Path(summary["llm"]["pack"])
            self.assertTrue(pack.exists())
            text = pack.read_text(encoding="utf-8")
            self.assertIn("claim_id", text)
            self.assertIn("verdicts", text)
            jobs = json.loads(
                (run_dir / "llm-verification" / "host" / "jobs.json").read_text(encoding="utf-8")
            )
            self.assertEqual([job["claim_id"] for job in jobs["claims"]], ["c1", "c2"])
            markdown = (run_dir / "outputs" / "audit.md").read_text(encoding="utf-8")
            self.assertIn("待宿主回填", markdown)
            self.assertIn("verify-host", markdown)

    def test_only_unsafe_narrows_the_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            summary = audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host", only_unsafe=True,
            )
            # Both claims are deterministically supported, so the narrow pack is empty
            # — that is exactly why the default must not be narrowed.
            self.assertEqual(summary["llm"]["claims"], 0)


class HostMergeTests(unittest.TestCase):
    def _write_verdicts(self, run_dir: Path, rows: list[dict]) -> Path:
        path = run_dir / "llm-verification" / "host" / "verdicts.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        # New semantics: a verdict must carry the fingerprint of the claim as it
        # appears in the pack (jobs.json), otherwise it is treated as a stale or
        # cross-run verdict.  The helper copies it from the generated pack.
        jobs_path = run_dir / "llm-verification" / "host" / "jobs.json"
        hashes: dict[str, str] = {}
        pack_sha256 = None
        if jobs_path.exists():
            jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
            hashes = {
                job["claim_id"]: job["claim_sha256"]
                for job in jobs.get("claims") or []
                if job.get("claim_sha256")
            }
            pack_sha256 = jobs.get("pack_sha256")
        enriched: list[dict] = []
        for row in rows:
            item = dict(row)
            claim_id = str(item.get("claim_id") or "")
            if claim_id in hashes:
                item.setdefault("claim_sha256", hashes[claim_id])
                if pack_sha256:
                    item.setdefault("pack_sha256", pack_sha256)
            enriched.append(item)
        path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in enriched) + "\n",
            encoding="utf-8",
        )
        return path

    def test_host_verdict_flips_a_supported_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host",
            )
            verdicts = self._write_verdicts(
                run_dir,
                [
                    {
                        "claim_id": "c1",
                        "verdict": "contradicted",
                        "confidence": "high",
                        "reason": "快照说 A 高于 B，报告写反了",
                    },
                    {"claim_id": "c2", "verdict": "supported", "confidence": "high",
                     "reason": "与快照一致"},
                ],
            )
            summary = audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host", verdicts=verdicts,
            )
            self.assertTrue(summary["llm"]["ran"], summary["llm"])
            self.assertEqual(summary["failed"], 1, summary["counts"])
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            by_id = {claim["claim_id"]: claim for claim in merged}
            self.assertEqual(by_id["c1"]["verdict"], "contradicted")
            self.assertEqual(by_id["c2"]["verdict"], "supported")
            markdown = (run_dir / "outputs" / "audit.md").read_text(encoding="utf-8")
            self.assertIn("独立 LLM 复核（V3）：已运行", markdown)

    def test_bad_verdict_lines_are_rejected_not_silently_applied(self) -> None:
        # New semantics (2026-11 P1): the default merge is all-or-nothing, so a
        # file with any bad line raises SystemExit and no ledger is written.
        # allow_partial=True is the explicit opt-in that keeps the old
        # "apply the good lines, report the bad ones" behaviour.
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host",
            )
            verdicts = self._write_verdicts(
                run_dir,
                [
                    {"claim_id": "c99", "verdict": "supported", "reason": "unknown id"},
                    {"claim_id": "c1", "verdict": "definitely_true", "reason": "bad enum"},
                ],
            )
            out_claims = run_dir / "claims" / "claims.llm-verified.jsonl"
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            self.assertIn("verdicts rejected", str(raised.exception))
            self.assertIn("2 invalid line", str(raised.exception))
            self.assertFalse(out_claims.exists(), "rejection must not write the ledger")

            result = llm_verify.merge_host_verdicts(
                run_dir, verdicts, config_mod.load_defaults(), allow_partial=True
            )
            self.assertEqual(result["provided"], 0)
            self.assertEqual(len(result["errors"]), 2)
            self.assertEqual(result["missing"], 2)
            self.assertTrue(out_claims.exists())

    def test_missing_verdicts_keep_deterministic_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, report = make_run(Path(tmp_name))
            audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host",
            )
            verdicts = self._write_verdicts(
                run_dir,
                [{"claim_id": "c2", "verdict": "supported", "confidence": "high", "reason": "ok"}],
            )
            summary = audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="host", verdicts=verdicts,
            )
            self.assertEqual(summary["passed"], 2, summary["counts"])
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            by_id = {claim["claim_id"]: claim for claim in merged}
            self.assertEqual(by_id["c1"]["llm_verdict"], "skipped")
            # New semantics (P1): a missing verdict must not rewrite provenance —
            # the claim was never seen by the host agent, so the deterministic
            # checked_by/checked_at stay.
            self.assertEqual(by_id["c1"]["checked_by"], "deterministic-verifier")
            self.assertIsNotNone(by_id["c1"]["checked_at"])
            self.assertEqual(by_id["c1"]["verdict"], "supported")


if __name__ == "__main__":
    unittest.main()
