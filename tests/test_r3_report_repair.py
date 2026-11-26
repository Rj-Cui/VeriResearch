"""Round-3 regression tests: report gate / V3 staleness and repair laundering.

Two defect families from the 2026-11 audit (F7, F9, F10, F14):

* ``scripts/report.py`` printed ``not_found`` rows but always exited 0, rendered
  a stale ``claims.llm-verified.jsonl`` silently, and disagreed with
  ``vr verify`` / ``vr audit`` on the same run.
* ``scripts/repair.py`` could "repair" ``not_found`` into ``supported`` with a
  same-number/different-subject snapshot slice, and ``--apply`` counted a
  downgrade-to-``inference`` or a ``drop`` as if the risk had disappeared.

No network, no LLM.  Every test builds a throwaway run directory.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config as config_mod  # noqa: E402
import repair  # noqa: E402
import report  # noqa: E402
import util  # noqa: E402


def make_run(root: Path) -> Path:
    run_dir = root / "run"
    for sub in ("snapshots", "claims", "outputs"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    util.write_jsonl(run_dir / "sources.jsonl", [])
    util.write_json(run_dir / "manifest.json", {"run_id": "r3"})
    return run_dir


def claim(claim_id: str, text: str, *, source_id=None, quote=None, value=None,
          unit=None, period=None, claim_type: str = "fact") -> dict:
    return {
        "claim_id": claim_id,
        "text": text,
        "value": value,
        "unit": unit,
        "period": period,
        "scope": None,
        "source_id": source_id,
        "quote": quote,
        "claim_type": claim_type,
        "verdict": "pending",
    }


def verified(row: dict, verdict: str, *, confidence=None, notes=None,
             audit: dict | None = None) -> dict:
    result = dict(row)
    result["verdict"] = verdict
    result["confidence"] = confidence
    result["notes"] = notes
    if audit is not None:
        result["audit"] = audit
    return result


def invoke_report(run_dir: Path, title: str = "T") -> tuple[int, dict, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        rc = report.main(["--run", str(run_dir), "--title", title])
    payload = json.loads(stdout.getvalue() or "{}")
    return rc, payload, stderr.getvalue()


def run_rows(run_dir: Path) -> list[dict]:
    return util.read_jsonl(run_dir / "claims" / "claims.jsonl")


# ---------------------------------------------------------------------------
# report.py: one gate, no stale V3
# ---------------------------------------------------------------------------

class ReportGateTests(unittest.TestCase):
    def test_main_returns_1_when_any_unsafe_verdict_is_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [
                {"claim_id": "c1", "text": "ok", "verdict": "supported"},
                {"claim_id": "c2", "text": "missing", "verdict": "not_found"},
                {"claim_id": "c3", "text": "weak", "verdict": "partially_supported"},
                {"claim_id": "c4", "text": "old", "verdict": "stale"},
                {"claim_id": "c5", "text": "unclear", "verdict": "ambiguous"},
                {"claim_id": "c6", "text": "guess", "verdict": "contradicted"},
            ])
            rc, payload, _stderr = invoke_report(run_dir)
            self.assertEqual(rc, 1)
            self.assertEqual(payload["gate"]["rc"], 1)
            self.assertEqual(payload["gate"]["unsafe"], 5)
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("- Gate: rc=1", text)
            self.assertIn('"not_found": 1', text)
            self.assertIn("## 未通过核查", text)

    def test_main_returns_0_for_clean_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [
                {"claim_id": "c1", "text": "ok", "verdict": "supported"},
            ])
            rc, payload, _stderr = invoke_report(run_dir)
            self.assertEqual(rc, 0)
            self.assertEqual(payload["gate"]["unsafe"], 0)
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("- Gate: rc=0", text)

    def test_gate_uses_merged_v3_verdict_not_just_deterministic(self) -> None:
        # F7/E10: deterministic = supported, V3 = contradicted.  The report
        # renders contradicted, so it must exit 1 (it used to exit 0).
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            row = {"claim_id": "c1", "text": "2024年公司营收10亿元",
                   "verdict": "supported", "source_id": "s1",
                   "quote": "2024年公司营收10亿元。"}
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [row])
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [row])
            llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
            util.write_jsonl(llm_path, [dict(
                row, verdict="contradicted", llm_verdict="contradicted",
                deterministic_verdict="supported", evidence_level="V1",
            )])
            # Keep the V3 ledger strictly newer than claims.jsonl.
            old = time.time() - 120
            os.utime(run_dir / "claims" / "claims.jsonl", (old, old))

            rc, payload, stderr = invoke_report(run_dir)
            self.assertEqual(rc, 1)
            self.assertEqual(payload["gate"]["unsafe"], 1)
            self.assertEqual(payload["gate"]["counts"].get("contradicted"), 1)
            self.assertFalse(payload["v3_stale"])
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("- Gate: rc=1", text)
            for line in text.splitlines():
                if line.startswith("| [c1]"):
                    self.assertIn("contradicted", line)
            self.assertEqual(stderr, "")

    def test_disagreement_with_current_deterministic_verdict_is_stale(self) -> None:
        # F7/E6: the snapshot changed, verify now says not_found, but the old V3
        # ledger still says supported.  It must not be rendered silently.
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            raw = {"claim_id": "c1", "text": "2024年公司营收10亿元",
                   "verdict": "supported", "source_id": "s1"}
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [raw])
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [
                dict(raw, verdict="not_found", notes="snapshot hash mismatch"),
            ])
            llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
            util.write_jsonl(llm_path, [dict(
                raw, verdict="supported", llm_verdict="supported",
                deterministic_verdict="supported", evidence_level="V3",
            )])
            old = time.time() - 120
            os.utime(run_dir / "claims" / "claims.jsonl", (old, old))

            rc, payload, stderr = invoke_report(run_dir)
            self.assertEqual(rc, 1)
            self.assertTrue(payload["v3_stale"])
            self.assertIn("确定性结论", payload["v3_stale_reason"])
            self.assertIn("V3 stale", stderr)
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("**V3 stale**", text)
            self.assertIn("改用确定性 ledger", text)
            # The stale V3 "supported" is not rendered as the final verdict.
            for line in text.splitlines():
                if line.startswith("| [c1]"):
                    self.assertIn("not_found", line)
                    self.assertNotIn("| supported |", line)

    def test_llm_ledger_older_than_claims_jsonl_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            raw = {"claim_id": "c1", "text": "2024年公司营收10亿元",
                   "verdict": "supported", "source_id": "s1"}
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [raw])
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [raw])
            llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
            util.write_jsonl(llm_path, [dict(
                raw, verdict="contradicted", llm_verdict="contradicted",
                deterministic_verdict="supported",
            )])
            # claims.jsonl written *after* the LLM pass -> mtime makes it stale.
            future = time.time() + 120
            os.utime(run_dir / "claims" / "claims.jsonl", (future, future))

            rc, payload, _stderr = invoke_report(run_dir)
            self.assertEqual(rc, 0)  # deterministic ledger says supported
            self.assertTrue(payload["v3_stale"])
            self.assertIn("比 claims.jsonl 旧", payload["v3_stale_reason"])
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("**V3 stale**", text)
            for line in text.splitlines():
                if line.startswith("| [c1]"):
                    self.assertNotIn("contradicted", line)

    def test_legacy_v3_ledger_weaker_than_deterministic_is_stale(self) -> None:
        # Older ledgers have no `deterministic_verdict`; a V3 "supported" that is
        # weaker than the current deterministic "not_found" is still stale.
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            raw = {"claim_id": "c1", "text": "2024年公司营收10亿元",
                   "verdict": "supported", "source_id": "s1"}
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [raw])
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [
                dict(raw, verdict="not_found", notes="snapshot hash mismatch"),
            ])
            llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
            util.write_jsonl(llm_path, [dict(
                raw, verdict="supported", llm_verdict="supported",
                evidence_level="V3",
            )])
            old = time.time() - 120
            os.utime(run_dir / "claims" / "claims.jsonl", (old, old))

            rc, payload, _stderr = invoke_report(run_dir)
            self.assertEqual(rc, 1)
            self.assertTrue(payload["v3_stale"])
            self.assertIn("宽松", payload["v3_stale_reason"])
            text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("**V3 stale**", text)
            for line in text.splitlines():
                if line.startswith("| [c1]"):
                    self.assertIn("not_found", line)


# ---------------------------------------------------------------------------
# repair.py: subject/overlap gate + launder accounting
# ---------------------------------------------------------------------------

class RepairFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        for sub in ("snapshots", "claims", "outputs"):
            (self.run_dir / sub).mkdir(parents=True, exist_ok=True)
        self.sources: list[dict] = []
        self.config = config_mod.load_defaults()

    def add_source(self, source_id: str, text: str) -> None:
        rel = f"snapshots/{source_id}.md"
        data = text.encode("utf-8")
        (self.run_dir / rel).write_bytes(data)
        self.sources.append({
            "source_id": source_id,
            "url": f"https://example.org/{source_id}",
            "final_url": f"https://example.org/{source_id}",
            "fetched_at": util.now_iso(),
            "published_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_bytes(data),
            "snapshot_path": rel,
        })

    def save_run(self, raw_claims: list[dict], verified_claims: list[dict]) -> None:
        util.write_jsonl(self.run_dir / "sources.jsonl", self.sources)
        util.write_jsonl(self.run_dir / "claims" / "claims.jsonl", raw_claims)
        util.write_jsonl(
            self.run_dir / "claims" / "claims.verified.jsonl", verified_claims
        )

    def write_existing_verification(self) -> None:
        util.write_json(
            self.run_dir / "outputs" / "verification.json",
            {"sentinel": "original run verification"},
        )
        (self.run_dir / "outputs" / "verification.md").write_text(
            "# Original verification (sentinel)\n", encoding="utf-8"
        )

    def item(self, plan: dict, claim_id: str) -> dict:
        for item in plan["items"]:
            if item["claim_id"] == claim_id:
                return item
        self.fail(f"claim {claim_id} not in plan items")

    def repaired_rows(self) -> list[dict]:
        return util.read_jsonl(self.run_dir / "claims" / "claims.repaired.jsonl")

    def invoke_apply(self, strategy: str, json_output: bool) -> tuple[int, str]:
        stdout = io.StringIO()
        argv = ["--run", str(self.run_dir), "--apply", strategy]
        if json_output:
            argv.append("--json")
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            rc = repair.main(argv)
        return rc, stdout.getvalue()


class RepairLaunderingTests(RepairFixture):
    def test_same_number_different_subject_quote_is_not_proposed(self) -> None:
        # F9: the snapshot only has B company's 100亿; the claim is about A.
        self.add_source("s1", "2024年B公司营收100亿元。")
        raw = [claim(
            "c1", "2024年A公司营收100亿元", source_id="s1", quote="",
            value=100, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without quote",
        )])
        plan = repair.build_repair_plan(self.run_dir, self.config)
        item = self.item(plan, "c1")
        kinds = [candidate["kind"] for candidate in item["candidates"]]
        self.assertNotIn("replace_quote", kinds)
        self.assertNotIn("fix_source", kinds)
        for candidate in item["candidates"]:
            self.assertNotIn("quote", candidate["claim_patch"])
            self.assertTrue(candidate["regression_risk"], candidate)
        self.assertIn("downgrade_to_inference", kinds)

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["applied"], 1)
        self.assertEqual(summary["before"]["unsafe"], 1)
        # The downgrade is NOT a fix: the risk is still there (F10).
        self.assertEqual(summary["after"]["unsafe"], 0)
        self.assertEqual(summary["laundered"], 1)
        self.assertEqual(summary["repaired_unsafe"], 1)
        row = self.repaired_rows()[0]
        self.assertEqual(row["verdict"], "inference")
        self.assertEqual(row.get("quote"), "")
        self.assertNotIn("B公司", json.dumps(row, ensure_ascii=False))

        rc, printed = self.invoke_apply("safest", json_output=False)
        self.assertEqual(rc, 1)
        self.assertIn("repaired_unsafe: 1", printed)
        self.assertIn("WARNING: laundered=1", printed)

        rc_json, payload = self.invoke_apply("safest", json_output=True)
        self.assertEqual(rc_json, 1)
        parsed = json.loads(payload)
        self.assertEqual(parsed["laundered"], 1)
        self.assertEqual(parsed["repaired_unsafe"], 1)
        self.assertEqual(
            [claim["claim_id"] for claim in parsed["laundered_claims"]], ["c1"]
        )

    def test_chinese_entity_swap_quote_is_not_proposed(self) -> None:
        self.add_source("s1", "2024年乙公司营收100亿元。")
        raw = [claim(
            "c1", "2024年甲公司营收100亿元", source_id="s1", quote="",
            value=100, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without quote",
        )])
        plan = repair.build_repair_plan(self.run_dir, self.config)
        item = self.item(plan, "c1")
        for candidate in item["candidates"]:
            self.assertNotIn("quote", candidate["claim_patch"], candidate)
            self.assertNotIn("source_id", candidate["claim_patch"], candidate)

    def test_clean_same_source_quote_still_proposed_without_risk(self) -> None:
        # The gate must not block a genuinely matching snapshot sentence.
        snapshot = "2024年公司营收达到10亿元。"
        self.add_source("s1", snapshot)
        raw = [claim(
            "c1", "2024年公司营收达到10亿元", source_id="s1", quote="",
            value=10, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without quote",
        )])
        plan = repair.build_repair_plan(self.run_dir, self.config)
        item = self.item(plan, "c1")
        replace = next(c for c in item["candidates"] if c["kind"] == "replace_quote")
        self.assertEqual(replace["claim_patch"]["quote"], snapshot)
        self.assertFalse(replace["regression_risk"])

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["after"]["counts"].get("supported") or
                         summary["after"]["counts"].get("partially_supported"), 1)
        self.assertEqual(summary["laundered"], 0)
        self.assertEqual(summary["repaired_unsafe"], 0)
        rc, _printed = self.invoke_apply("safest", json_output=False)
        self.assertEqual(rc, 0)

    def test_drop_is_counted_as_laundered_and_fails_the_apply_gate(self) -> None:
        self.add_source("s1", "公司经营稳定。")
        raw = [claim(
            "c1", "2020年行业规模为999亿元", source_id="s1",
            quote="这段引文在快照里根本不存在", value=999, unit="亿元",
            period="2020年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low",
            notes="quote not found in snapshot (ratio=0.000)",
        )])
        plan = repair.build_repair_plan(self.run_dir, self.config)
        drop = next(
            c for c in self.item(plan, "c1")["candidates"] if c["kind"] == "drop"
        )
        self.assertTrue(drop["regression_risk"])
        self.assertIn("不产生证据", "".join(drop["regression_risk_reasons"]))

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="aggressive"
        )
        self.assertEqual(summary["applied"], 1)
        self.assertEqual(summary["after"]["unsafe"], 0)  # claim is gone
        self.assertEqual(summary["laundered"], 1)
        self.assertEqual(summary["repaired_unsafe"], 1)
        self.assertEqual(self.repaired_rows(), [])
        verification = json.loads(
            (self.run_dir / "outputs" / "repair-verification.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(verification["laundered"], 1)
        self.assertEqual(verification["repaired_unsafe"], 1)
        markdown = (self.run_dir / "outputs" / "repair-verification.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Laundered", markdown)
        self.assertIn("WARNING", markdown)

        rc, printed = self.invoke_apply("aggressive", json_output=False)
        self.assertEqual(rc, 1)
        self.assertIn("WARNING: laundered=1", printed)

    def test_repaired_ledger_is_a_proposal_with_a_documented_consumer(self) -> None:
        snapshot = "2024年公司营收达到10亿元。"
        self.add_source("s1", snapshot)
        raw = [claim(
            "c1", "2024年公司营收达到10亿元", source_id="s1", quote="",
            value=10, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without quote",
        )])
        summary = repair.apply_repairs(
            self.run_dir, repair.build_repair_plan(self.run_dir, self.config),
            self.config, strategy="safest",
        )
        ledger = summary["repaired_ledger"]
        self.assertEqual(ledger["status"], "proposal")
        self.assertFalse(ledger["auto_applied"])
        self.assertEqual(ledger["consumer"], "verify --claims")
        self.assertIn("verify.py", ledger["next_command"])
        self.assertIn("claims.repaired.jsonl", ledger["next_command"])
        self.assertIn("vr verify", ledger["warning"])

        rc, printed = self.invoke_apply("safest", json_output=False)
        self.assertEqual(rc, 0)
        self.assertIn("next (proposal -> consumer):", printed)

        # New consumer path is the existing `verify --claims` CLI (no new module
        # dependency): running it on the repaired ledger must work.
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verify.py"),
             "--run", str(self.run_dir),
             "--claims", summary["claims_path"]],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["claims"], 1)
        self.assertEqual(payload["unsafe"], 0)


class RepairAtomicityTests(RepairFixture):
    def _fixed_scenario(self) -> dict:
        snapshot = "2024年公司营收达到10亿元。"
        self.add_source("s1", snapshot)
        raw = [claim(
            "c1", "2024年公司营收达到10亿元", source_id="s1", quote="",
            value=10, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without quote",
        )])
        return repair.build_repair_plan(self.run_dir, self.config)

    def _original_bytes(self) -> dict[str, bytes]:
        paths = {
            "claims.jsonl": self.run_dir / "claims" / "claims.jsonl",
            "claims.verified.jsonl": self.run_dir / "claims" / "claims.verified.jsonl",
            "verification.json": self.run_dir / "outputs" / "verification.json",
            "verification.md": self.run_dir / "outputs" / "verification.md",
        }
        return {name: path.read_bytes() for name, path in paths.items()}

    def test_crash_leaves_no_half_written_or_unverified_repaired_ledger(self) -> None:
        import verify as verify_mod

        plan = self._fixed_scenario()
        self.write_existing_verification()
        before = self._original_bytes()
        original = verify_mod.verify_all

        def boom(*_args, **_kwargs):
            raise RuntimeError("simulated interruption after staging")

        verify_mod.verify_all = boom
        try:
            with self.assertRaises(RuntimeError):
                repair.apply_repairs(
                    self.run_dir, plan, self.config, strategy="safest"
                )
        finally:
            verify_mod.verify_all = original

        # No deliverable appeared, and no staged/partial file survived.
        self.assertFalse((self.run_dir / "claims" / "claims.repaired.jsonl").exists())
        leftovers = sorted(
            path.name for path in (self.run_dir / "claims").glob(".claims.repaired*")
        )
        self.assertEqual(leftovers, [])
        for name, data in before.items():
            self.assertEqual(self._original_bytes()[name], data, name)

    def test_crash_keeps_previous_complete_repaired_ledger_byte_for_byte(self) -> None:
        plan = self._fixed_scenario()
        repaired = self.run_dir / "claims" / "claims.repaired.jsonl"
        sentinel = b'{"claim_id": "c1", "verdict": "supported"}\n'
        repaired.write_bytes(sentinel)

        import verify as verify_mod
        original = verify_mod.verify_all

        def boom(*_args, **_kwargs):
            raise RuntimeError("simulated interruption")

        verify_mod.verify_all = boom
        try:
            with self.assertRaises(RuntimeError):
                repair.apply_repairs(
                    self.run_dir, plan, self.config, strategy="safest"
                )
        finally:
            verify_mod.verify_all = original
        self.assertEqual(repaired.read_bytes(), sentinel)

    def test_regression_rollback_restores_run_artifacts_byte_for_byte(self) -> None:
        # F14/rollback: a candidate that makes the verdict worse is rejected and
        # every original run artifact is restored byte-for-byte.
        snapshot = "2024年公司净利润为2亿元。"
        self.add_source("s1", snapshot)
        self.add_source("s2", "2024年公司营收达到10亿元。")
        raw = [claim(
            "c1", "2024年公司净利润为2亿元", source_id="s1", quote=snapshot,
            value=2, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(raw[0], "supported", confidence="high")])
        self.write_existing_verification()
        before = self._original_bytes()
        bad_plan = {"items": [{
            "claim_id": "c1",
            "verdict": "supported",
            "action": "fix_source_id",
            "candidates": [{
                "kind": "fix_source",
                "label": "人为错误候选：改引到不含该数字的来源",
                "claim_patch": {"source_id": "s2"},
                "evidence": ["regression fixture"],
                "confidence": "high",
                "regression_risk": True,
                "regression_risk_reasons": ["test fixture"],
            }],
        }]}
        summary = repair.apply_repairs(
            self.run_dir, bad_plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["rejected_regression"], 1)
        self.assertEqual(summary["applied"], 0)
        self.assertEqual(summary["changes"][0]["status"], "rejected_regression")
        for name, data in before.items():
            self.assertEqual(self._original_bytes()[name], data, name)
        rows = self.repaired_rows()
        self.assertEqual([row["claim_id"] for row in rows], ["c1"])
        self.assertEqual(rows[0]["verdict"], "supported")
        self.assertEqual(rows[0]["source_id"], "s1")
        self.assertEqual(
            list((self.run_dir / "claims").glob(".claims.repaired*")), []
        )


if __name__ == "__main__":
    unittest.main()
