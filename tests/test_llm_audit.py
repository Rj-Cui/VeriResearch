"""Independent LLM (V3) wiring for the audit pipeline."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import util  # noqa: E402

MOCK = Path(__file__).resolve().parent / "mock_llm.py"

REPORT = "\n".join(
    [
        "# 简报",
        "",
        "2024 年公司营收达 10 亿元[1]。",
        "",
        "2024 年公司利润达 20 亿元[1]。",
        "",
        "## 参考来源",
        "",
        "1. 年报 https://example.org/a",
    ]
)
SNAPSHOT = "2024年公司营收达10亿元。公司利润为2亿元。"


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
                "title": "年报",
                "published_at": util.now_iso(),
            }
        ],
    )
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "llm-test",
            "status": "running",
            "snapshot_hashes": {
                "s1": util.sha256_bytes(text.encode("utf-8")),
            },
        },
    )
    report = root / "report.md"
    report.write_bytes(REPORT.encode("utf-8"))
    return run_dir, report


def mock_command() -> str:
    return f'"{sys.executable}" "{MOCK}"'


class ResolveLlmTests(unittest.TestCase):
    def test_auto_is_off_when_not_configured(self) -> None:
        cfg = config_mod.load_defaults()
        settings, reason = audit.resolve_llm(cfg, "auto")
        self.assertIsNone(settings)
        self.assertIn("enabled", reason)

    def test_forced_command_runs_even_when_disabled(self) -> None:
        cfg = config_mod.load_defaults()
        settings, reason = audit.resolve_llm(cfg, "command", command=mock_command())
        self.assertIsNotNone(settings, reason)
        self.assertEqual(settings["provider"], "command")
        self.assertIn("mock_llm", settings["command"])

    def test_none_mode_skips(self) -> None:
        settings, reason = audit.resolve_llm(config_mod.load_defaults(), "none")
        self.assertIsNone(settings)
        self.assertIn("none", reason)

    def test_openai_without_key_explains_why(self) -> None:
        cfg = config_mod.load_defaults()
        settings, reason = audit.resolve_llm(cfg, "openai")
        self.assertIsNone(settings)
        self.assertIn("OPENAI_API_KEY", reason)


class AuditWithLlmTests(unittest.TestCase):
    def _audit(self, tmp: Path, **kwargs) -> tuple[Path, dict]:
        run_dir, report = make_run(tmp)
        summary = audit.audit_report(
            report, run_dir, config_mod.load_defaults(), allow_fetch=False, **kwargs
        )
        return run_dir, summary

    def test_llm_pass_runs_and_produces_v3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, summary = self._audit(
                Path(tmp_name), llm_mode="command", llm_command=mock_command()
            )
            self.assertTrue(summary["llm"]["ran"], summary["llm"])
            self.assertEqual(summary["llm"]["provider"], "command")
            self.assertTrue((run_dir / "claims" / "claims.llm-verified.jsonl").exists())
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            levels = {str(claim.get("evidence_level")) for claim in merged}
            self.assertIn("V3", levels, merged)
            self.assertEqual(summary.get("evidence_levels", {}).get("V3"), 1)
            # The stricter deterministic verdict must survive the lenient mock.
            self.assertEqual(summary["failed"], 1, summary["counts"])
            markdown = (run_dir / "outputs" / "audit.md").read_text(encoding="utf-8")
            self.assertIn("独立 LLM 复核（V3）：已运行", markdown)

    def test_llm_skipped_is_reported_not_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            run_dir, summary = self._audit(Path(tmp_name), llm_mode="none")
            self.assertFalse(summary["llm"]["ran"])
            self.assertIn("none", summary["llm"]["reason"])
            markdown = (run_dir / "outputs" / "audit.md").read_text(encoding="utf-8")
            self.assertIn("独立 LLM 复核（V3）：**未运行**", markdown)
            self.assertIn("--llm command", markdown)
            self.assertFalse((run_dir / "claims" / "claims.llm-verified.jsonl").exists())

    def test_broken_verifier_command_does_not_kill_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            _run_dir, summary = self._audit(
                Path(tmp_name), llm_mode="command", llm_command="definitely-not-a-real-binary"
            )
            self.assertFalse(summary["llm"]["ran"])
            self.assertTrue(summary["llm"]["reason"])
            # deterministic results are still produced
            self.assertEqual(summary["claims"], 2)


if __name__ == "__main__":
    unittest.main()
