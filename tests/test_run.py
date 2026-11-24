from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import report  # noqa: E402
import run as run_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402


class RunPipelineTests(unittest.TestCase):
    def test_run_computes_coverage_after_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            urls = Path(tmp) / "urls.txt"
            urls.write_text("https://example.com/a\n", encoding="utf-8")
            claims = Path(tmp) / "claims.jsonl"
            claims.write_text(json.dumps({
                "claim_id": "c1",
                "text": "2024年销售额1500万元",
                "value": 1500,
                "period": "2024",
                "source_id": "s1",
                "quote": "2024年销售额1500万元",
                "claim_type": "fact",
            }, ensure_ascii=False) + "\n", encoding="utf-8")

            def fake_fetch(run_dir, rows, config, **kwargs):
                snapshots = Path(run_dir) / "snapshots"
                snapshots.mkdir(parents=True, exist_ok=True)
                text = "2024年销售额1500万元。"
                path = snapshots / "s1.md"
                path.write_text(text, encoding="utf-8")
                source = {
                    "source_id": "s1",
                    "url": "https://example.com/a",
                    "final_url": "https://example.com/a",
                    "fetched_at": util.now_iso(),
                    "status": 200,
                    "content_hash": util.sha256_text(text),
                    "snapshot_path": "snapshots/s1.md",
                    "title": "Example",
                    "published_at": None,
                }
                util.write_jsonl(Path(run_dir) / "sources.jsonl", [source])
                return [source]

            with mock.patch.object(run_mod.fetch_mod, "fetch_urls", side_effect=fake_fetch), \
                    mock.patch.object(run_mod.storage, "_remember"):
                code = run_mod.main([
                    "run", "--slug", "t", "--root", str(root),
                    "--urls", str(urls), "--claims", str(claims),
                    "--title", "T", "--no-ask",
                ])
            self.assertEqual(code, 0)
            run_dir = next(p for p in root.iterdir() if p.is_dir())
            report_text = (run_dir / "outputs" / "report.md").read_text(encoding="utf-8")
            self.assertIn("[c1]", report_text)
            verification = json.loads(
                (run_dir / "outputs" / "verification.json").read_text(encoding="utf-8")
            )
            # Coverage counts the narrative only: a generated evidence table that
            # prints one [cN] per row must not count as a citation.
            self.assertEqual(verification["coverage"]["cited"], [])
            self.assertEqual(verification["coverage"]["uncited_claims"], ["c1"])
            self.assertEqual(verification["coverage"]["scope"], "narrative-only (generated tables excluded)")
            self.assertEqual(verification["failed"], 0)
            manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed")

    def test_coverage_counts_narrative_citations(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "outputs").mkdir(parents=True)
            (run_dir / "claims").mkdir(parents=True)
            claims = [
                {"claim_id": "c1", "text": "a", "claim_type": "fact", "verdict": "supported"},
                {"claim_id": "c2", "text": "b", "claim_type": "fact", "verdict": "supported"},
            ]
            report = (
                "# T\n\n根据报告，营收 5 亿元[c1]。\n\n"
                "## 事实与证据\n\n| ID | Claim |\n|---|---|\n| [c1] | a |\n| [c2] | b |\n"
            )
            (run_dir / "outputs" / "report.md").write_text(report, encoding="utf-8")
            coverage = verify.citation_coverage(run_dir / "outputs" / "report.md", claims)
            self.assertEqual(coverage["cited"], ["c1"])
            self.assertEqual(coverage["uncited_claims"], ["c2"])

    def test_report_separates_failed_claims(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "snapshots").mkdir(parents=True)
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            snapshot = "2024年销售额1500万元。"
            (run_dir / "snapshots" / "s1.md").write_text(snapshot, encoding="utf-8")
            util.write_jsonl(run_dir / "sources.jsonl", [{
                "source_id": "s1",
                "url": "https://example.com/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_text(snapshot),
                "snapshot_path": "snapshots/s1.md",
            }])
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [
                {
                    "claim_id": "c1",
                    "text": "2024年销售额1500万元",
                    "source_id": "s1",
                    "quote": snapshot,
                    "claim_type": "fact",
                    "verdict": "supported",
                },
                {
                    "claim_id": "c2",
                    "text": "2024年公司亏损5亿元",
                    "source_id": "s1",
                    "quote": "这句话不在快照里",
                    "claim_type": "fact",
                    "verdict": "not_found",
                    "notes": "quote not found",
                },
            ])
            out = report.render(run_dir, "T")
            text = out.read_text(encoding="utf-8")
            self.assertIn("[c1]", text)
            rejected = text.split("## 未通过核查", 1)[1].split("## 来源独立性", 1)[0]
            self.assertIn("[c2]", rejected)
            self.assertIn("c2", rejected)
            self.assertIn("## 来源独立性", text)
            self.assertIn("Unique domains", text)


class StatusTests(unittest.TestCase):
    def test_status_reports_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            util.write_json(run_dir / "manifest.json", {"status": "completed"})
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", [
                {"claim_id": "c1", "text": "a"},
            ])
            util.write_jsonl(run_dir / "sources.jsonl", [{"source_id": "s1"}])
            util.write_json(run_dir / "outputs" / "verification.json", {
                "counts": {"supported": 1},
                "coverage": {"cited": ["c1"], "uncited_claims": []},
            })
            self.assertEqual(run_mod.cmd_status(type("A", (), {"run": str(run_dir)})()), 0)


if __name__ == "__main__":
    unittest.main()
