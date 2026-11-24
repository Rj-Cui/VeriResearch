from __future__ import annotations

import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import llm_verify  # noqa: E402
import util  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_codebuddy_array(self):
        raw = json.dumps([
            {"type": "system", "subtype": "init"},
            {"type": "result", "result": '{"verdict":"supported","confidence":"high","reason":"ok"}'},
        ])
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["verdict"], "supported")

    def test_raw_json_with_fences(self):
        raw = '```json\n{"verdict":"not_found","confidence":"low","reason":"no quote"}\n```'
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["verdict"], "not_found")

    def test_unescaped_quotes_in_reason(self):
        raw = (
            '{"claim_id":"c7","verdict":"supported","confidence":"high",'
            '"reason":"快照中"段落"包含该引文，数值一致。"}'
        )
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["verdict"], "supported")
        self.assertIn("段落", parsed["reason"])

    def test_invalid(self):
        with self.assertRaises(ValueError):
            llm_verify.parse_model_output("not json")


class ExcerptTests(unittest.TestCase):
    def test_markdown_link_and_table(self):
        snapshot = (
            "Intro\n"
            "* Support for [type defaults in type parameters](https://peps.python.org/pep-0696/).\n"
            "| 3.13 | [**PEP 719**](https://peps.python.org/pep-0719/) | security | 2024-10-07 | *2029-10* |\n"
        )
        quote = "Support for type defaults in type parameters."
        excerpt = llm_verify._excerpt(snapshot, quote, max_chars=200)
        self.assertIn("Support for type defaults in type parameters", excerpt)
        table_quote = "| 3.13 | **PEP 719** | security | 2024-10-07 | *2029-10* |"
        table_excerpt = llm_verify._excerpt(snapshot, table_quote, max_chars=200)
        self.assertIn("3.13", table_excerpt)
        self.assertIn("PEP 719", table_excerpt)


class MergeTests(unittest.TestCase):
    def test_llm_stricter(self):
        det = {"claim_id": "c1", "claim_type": "fact", "verdict": "supported", "confidence": "high"}
        merged = llm_verify.merge_verdict(det, {"verdict": "not_found", "confidence": "high", "reason": "no"}, "llm:test")
        self.assertEqual(merged["verdict"], "not_found")
        self.assertEqual(merged["deterministic_verdict"], "supported")
        self.assertEqual(merged["llm_verdict"], "not_found")

    def test_llm_more_lenient_keeps_deterministic(self):
        det = {"claim_id": "c2", "claim_type": "fact", "verdict": "not_found", "confidence": "low"}
        merged = llm_verify.merge_verdict(det, {"verdict": "supported", "confidence": "high", "reason": "ok"}, "llm:test")
        self.assertEqual(merged["verdict"], "not_found")
        self.assertIn("more lenient", merged["notes"])

    def test_inference(self):
        det = {"claim_id": "c3", "claim_type": "inference", "verdict": "inference"}
        merged = llm_verify.merge_verdict(det, {"verdict": "supported"}, "llm:test")
        self.assertEqual(merged["verdict"], "inference")

    def test_claim_id_mismatch_is_error(self):
        det = {"claim_id": "c1", "claim_type": "fact", "verdict": "supported", "confidence": "high"}
        merged = llm_verify.merge_verdict(
            det, {"claim_id": "c2", "verdict": "supported", "confidence": "high"}, "llm:test"
        )
        self.assertEqual(merged["verdict"], "supported")
        self.assertEqual(merged["llm_verdict"], "error")
        self.assertIn("claim_id mismatch", merged["llm_reason"])

    def test_ambiguous_is_more_severe(self):
        det = {"claim_id": "c1", "claim_type": "fact", "verdict": "supported", "confidence": "high"}
        merged = llm_verify.merge_verdict(
            det, {"claim_id": "c1", "verdict": "ambiguous", "confidence": "medium"}, "llm:test"
        )
        self.assertEqual(merged["verdict"], "ambiguous")


class CommandProviderTests(unittest.TestCase):
    def test_verify_run_with_mock(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "snapshots").mkdir(parents=True)
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            snapshot = "2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%。"
            (run_dir / "snapshots" / "s1.md").write_text(snapshot, encoding="utf-8")
            util.write_jsonl(run_dir / "sources.jsonl", [{
                "source_id": "s1",
                "url": "https://example.com/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_text(snapshot),
                "snapshot_path": "snapshots/s1.md",
            }])
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [{
                "claim_id": "c1",
                "text": "2025 年中国网络文学营收 574.72 亿元",
                "value": 574.72,
                "unit": "亿元",
                "period": "2025",
                "scope": "测试",
                "source_id": "s1",
                "quote": snapshot,
                "claim_type": "fact",
                "verdict": "supported",
                "confidence": "high",
            }])
            mock = ROOT / "tests" / "mock_llm.py"
            command = f'"{sys.executable}" "{mock}"'
            config = {"verification": {"llm": {"max_snapshot_chars": 4000, "timeout_seconds": 30}}}
            summary = llm_verify.verify_run(
                run_dir, config, provider="command", command=command, max_claims=1
            )
            self.assertEqual(summary["claims"], 1)
            self.assertEqual(summary["counts"].get("supported"), 1)
            out = run_dir / "claims" / "claims.llm-verified.jsonl"
            self.assertTrue(out.exists())
            row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(row["llm_verdict"], "supported")
            self.assertEqual(row["verdict"], "supported")

    def test_max_claims_keeps_all_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "snapshots").mkdir(parents=True)
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            snapshot = "2025 年中国网络文学市场营收 574.72 亿元。"
            (run_dir / "snapshots" / "s1.md").write_text(snapshot, encoding="utf-8")
            util.write_jsonl(run_dir / "sources.jsonl", [{
                "source_id": "s1",
                "url": "https://example.com/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_text(snapshot),
                "snapshot_path": "snapshots/s1.md",
            }])
            common = {
                "text": "2025 年中国网络文学营收 574.72 亿元",
                "value": 574.72,
                "unit": "亿元",
                "period": "2025",
                "source_id": "s1",
                "quote": snapshot,
                "claim_type": "fact",
                "verdict": "supported",
                "confidence": "high",
            }
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [
                {"claim_id": "c1", **common},
                {"claim_id": "c2", **common},
            ])
            mock = ROOT / "tests" / "mock_llm.py"
            command = f'"{sys.executable}" "{mock}"'
            config = {"verification": {"llm": {"max_snapshot_chars": 4000, "timeout_seconds": 30}}}
            summary = llm_verify.verify_run(
                run_dir, config, provider="command", command=command, max_claims=1
            )
            self.assertEqual(summary["claims"], 2)
            self.assertFalse(summary["complete"])
            rows = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["llm_verdict"], "skipped")
            self.assertEqual(rows[1]["verdict"], "supported")

    def test_parallel_workers_process_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "snapshots").mkdir(parents=True)
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            snapshot = "2025 年中国网络文学市场营收 574.72 亿元。"
            (run_dir / "snapshots" / "s1.md").write_text(snapshot, encoding="utf-8")
            util.write_jsonl(run_dir / "sources.jsonl", [{
                "source_id": "s1",
                "url": "https://example.com/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_text(snapshot),
                "snapshot_path": "snapshots/s1.md",
            }])
            common = {
                "text": "2025 年中国网络文学营收 574.72 亿元",
                "value": 574.72,
                "unit": "亿元",
                "period": "2025",
                "source_id": "s1",
                "quote": snapshot,
                "claim_type": "fact",
                "verdict": "supported",
                "confidence": "high",
            }
            util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [
                {"claim_id": "c1", **common},
                {"claim_id": "c2", **common},
            ])
            mock = ROOT / "tests" / "mock_llm.py"
            command = f'"{sys.executable}" "{mock}"'
            config = {"verification": {"llm": {"max_snapshot_chars": 4000, "timeout_seconds": 30}}}
            summary = llm_verify.verify_run(
                run_dir, config, provider="command", command=command, workers=2
            )
            self.assertEqual(summary["claims"], 2)
            self.assertEqual(summary["workers"], 2)
            rows = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            self.assertEqual([row["claim_id"] for row in rows], ["c1", "c2"])
            self.assertTrue(all(row["llm_verdict"] == "supported" for row in rows))

    def test_parse_command_string(self):
        self.assertEqual(shlex.split('cmd --tools ""')[-1], "")


if __name__ == "__main__":
    unittest.main()
