from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_hosts  # noqa: E402
import checks  # noqa: E402
import claims  # noqa: E402
import config  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402
import workspace  # noqa: E402


class UtilTests(unittest.TestCase):
    def test_quote_ratio_exact(self):
        self.assertEqual(util.quote_ratio("营收 574.72 亿元", "2025 年营收 574.72 亿元，同比 +15.99%"), 1.0)

    def test_quote_ratio_fuzzy(self):
        ratio = util.quote_ratio(
            "2025年中国网络文学市场营收574.72亿",
            "2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%。",
        )
        self.assertGreaterEqual(ratio, 0.9)

    def test_value_in_text(self):
        self.assertTrue(util.value_in_text(574.72, "营收 574.72 亿元"))
        self.assertTrue(util.value_in_text("1,234", "用户 1234 万"))
        self.assertFalse(util.value_in_text(574.72, "营收 500 亿元"))

    def test_value_number_boundaries(self):
        self.assertFalse(util.value_in_text(5, "1500万元"))
        self.assertFalse(util.value_in_text(2024, "12024年"))
        self.assertTrue(util.value_in_text(5, "5亿元"))
        self.assertTrue(util.value_in_text(5, "5.0亿元"))
        self.assertTrue(util.value_in_text("5亿元", "营收5亿元"))
        self.assertFalse(util.value_in_text("5亿元", "营收1500万元"))
        self.assertEqual(
            util.missing_numbers("2024年公司亏损5亿元", "2024年销售额1500万元"),
            ["5"],
        )

    def test_compact_markdown(self):
        text = "An [*experimental* mode](https://example.com) with `typing.TypeIs`."
        self.assertIn("Anexperimentalmode", util.compact_text(text))
        self.assertIn("typing.TypeIs", util.compact_text(text))

    def test_slugify(self):
        self.assertEqual(util.slugify("中国 网络文学 市场"), "中国-网络文学-市场")
        self.assertTrue(util.slugify("   ").startswith("run"))


class ClaimsTests(unittest.TestCase):
    def test_normalize_and_unique_ids(self):
        rows = [
            {"claim_id": "c1", "text": "a", "claim_type": "fact"},
            {"claim_id": "c1", "text": "b", "claim_type": "inference"},
        ]
        normalized = claims.normalize_claims(rows)
        self.assertEqual(normalized[0]["claim_id"], "c1")
        self.assertEqual(normalized[1]["claim_id"], "c1-2")
        self.assertEqual(normalized[1]["claim_type"], "inference")

    def test_validate_fact_without_quote(self):
        rows = claims.normalize_claims([{"text": "a", "claim_type": "fact"}])
        warnings = claims.validate_claims(rows)
        self.assertTrue(any("without source_id" in warning for warning in warnings))
        self.assertTrue(any("without quote" in warning for warning in warnings))


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "run"
        (self.run_dir / "snapshots").mkdir(parents=True)
        (self.run_dir / "claims").mkdir(parents=True)
        (self.run_dir / "outputs").mkdir(parents=True)
        self.snapshot = self.run_dir / "snapshots" / "s1.md"
        self.snapshot.write_text(
            "# 报告\n\n2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%。\n",
            encoding="utf-8",
        )
        self.source = {
            "source_id": "s1",
            "url": "https://example.com/report",
            "fetched_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_text(self.snapshot.read_text(encoding="utf-8")),
            "snapshot_path": "snapshots/s1.md",
            "published_at": None,
        }
        util.write_jsonl(self.run_dir / "sources.jsonl", [self.source])

    def tearDown(self):
        self.tmp.cleanup()

    def test_supported(self):
        claim = {
            "claim_id": "c1",
            "text": "2025 年中国网络文学营收 574.72 亿元",
            "value": 574.72,
            "period": "2025",
            "source_id": "s1",
            "quote": "2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%",
            "claim_type": "fact",
        }
        result = verify.verify_claim(claim, {"s1": self.source}, {"s1": self.snapshot.read_text(encoding="utf-8")}, {"verification": {}})
        self.assertEqual(result["verdict"], "supported")
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(result["quote_match"], "exact")
        self.assertEqual(result["quote_ratio"], 1.0)

    def test_not_found(self):
        claim = {
            "claim_id": "c2",
            "text": "不存在的数字",
            "source_id": "s1",
            "quote": "这句话不在快照里",
            "claim_type": "fact",
        }
        result = verify.verify_claim(claim, {"s1": self.source}, {"s1": self.snapshot.read_text(encoding="utf-8")}, {"verification": {}})
        self.assertEqual(result["verdict"], "not_found")

    def test_inference(self):
        claim = {"claim_id": "c3", "text": "判断", "claim_type": "inference"}
        result = verify.verify_claim(claim, {"s1": self.source}, {"s1": self.snapshot.read_text(encoding="utf-8")}, {"verification": {}})
        self.assertEqual(result["verdict"], "inference")


class VerifySecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        (self.run_dir / "snapshots").mkdir(parents=True)
        (self.run_dir / "claims").mkdir(parents=True)
        (self.run_dir / "outputs").mkdir(parents=True)
        self.snapshot = self.run_dir / "snapshots" / "s1.md"
        self.snapshot.write_text("2024年销售额1500万元。", encoding="utf-8")
        self.quote = "2024年销售额1500万元"

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, source, claim):
        util.write_jsonl(self.run_dir / "sources.jsonl", [source])
        util.write_jsonl(self.run_dir / "claims" / "claims.jsonl", [claim])

    def _source(self, **overrides):
        source = {
            "source_id": "s1",
            "url": "https://example.com/a",
            "fetched_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_text(self.snapshot.read_text(encoding="utf-8")),
            "snapshot_path": "snapshots/s1.md",
            "published_at": None,
        }
        source.update(overrides)
        return source

    def _claim(self, **overrides):
        claim = {
            "claim_id": "c1",
            "text": "2024年销售额1500万元",
            "value": 1500,
            "period": "2024",
            "source_id": "s1",
            "quote": self.quote,
            "claim_type": "fact",
        }
        claim.update(overrides)
        return claim

    def test_path_traversal_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_text(self.quote, encoding="utf-8")
        self._write(
            self._source(snapshot_path="../outside.txt", content_hash=util.sha256_text(self.quote)),
            self._claim(),
        )
        summary = verify.verify_all(self.run_dir, {"verification": {}})
        self.assertEqual(summary["counts"].get("not_found"), 1)
        self.assertIn("escapes", summary["snapshot_errors"]["s1"])

    def test_hash_mismatch_rejected(self):
        self._write(
            self._source(content_hash="sha256:" + ("f" * 64)),
            self._claim(),
        )
        summary = verify.verify_all(self.run_dir, {"verification": {}})
        self.assertEqual(summary["counts"].get("not_found"), 1)
        self.assertIn("hash mismatch", summary["snapshot_errors"]["s1"])

    def test_claim_number_mismatch_partial(self):
        self._write(
            self._source(),
            self._claim(text="2024年公司亏损5亿元", value=5),
        )
        summary = verify.verify_all(self.run_dir, {"verification": {}})
        self.assertEqual(summary["counts"].get("partially_supported"), 1)
        row = util.read_jsonl(self.run_dir / "claims" / "claims.verified.jsonl")[0]
        self.assertIn("claim numbers not in quote", row["notes"])

    def test_http_error_source_rejected(self):
        self._write(
            self._source(status=404),
            self._claim(),
        )
        summary = verify.verify_all(self.run_dir, {"verification": {}})
        self.assertEqual(summary["counts"].get("not_found"), 1)

    def test_stale_source(self):
        self._write(
            self._source(published_at="2020-01-01"),
            self._claim(),
        )
        summary = verify.verify_all(self.run_dir, {"verification": {}})
        self.assertEqual(summary["counts"].get("stale"), 1)

    def test_citation_coverage_brackets(self):
        report = self.run_dir / "outputs" / "report.md"
        report.write_text("Fact [c1].\n", encoding="utf-8")
        coverage = verify.citation_coverage(
            report,
            [
                {"claim_id": "c1", "text": "a"},
                {"claim_id": "c2", "text": "b"},
            ],
        )
        self.assertEqual(coverage["cited"], ["c1"])
        self.assertEqual(coverage["uncited_claims"], ["c2"])


class IndependenceTests(unittest.TestCase):
    def test_source_independence(self):
        sources = [
            {"source_id": "s1", "url": "https://a.com/x", "publisher": "A",
             "content_hash": "sha256:" + "a" * 64},
            {"source_id": "s2", "url": "https://a.com/y", "publisher": "A",
             "content_hash": "sha256:" + "a" * 64},
            {"source_id": "s3", "url": "https://b.com/z", "publisher": "B",
             "content_hash": "sha256:" + "b" * 64},
        ]
        claims = [{"source_id": "s1"}, {"source_id": "s1"}, {"source_id": "s2"}]
        result = verify.source_independence(sources, claims)
        self.assertEqual(result["unique_sources"], 3)
        self.assertEqual(result["unique_domains"], 2)
        self.assertEqual(result["unique_publishers"], 2)
        self.assertEqual(len(result["duplicate_content_groups"]), 1)
        self.assertFalse(result["single_source_warning"])

    def test_single_source_warning(self):
        sources = [{"source_id": "s1", "url": "https://a.com/x", "publisher": "A"}]
        claims = [{"source_id": "s1"}, {"source_id": "s1"}]
        result = verify.source_independence(sources, claims)
        self.assertTrue(result["single_source_warning"])


class WorkspaceTests(unittest.TestCase):
    def test_create_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = workspace.create_run(tmp, "test", {"host": "cli"})
            self.assertTrue((run_dir / "manifest.json").exists())
            for name in ("snapshots", "claims", "outputs", "self-check", "logs", "sources"):
                self.assertTrue((run_dir / name).is_dir())
            manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema"], "veriresearch.run.v1")
            self.assertEqual(manifest["status"], "running")


class CheckTests(unittest.TestCase):
    def test_length_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.md"
            path.write_text("# Title\n\nbody text", encoding="utf-8")
            result = checks.check_file(path, {"format": "markdown", "heading_level": 1, "min_chars": 5, "max_chars": 100})
            self.assertEqual(result["verdict"], "pass")

    def test_length_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.md"
            path.write_text("# Title\n\nbody", encoding="utf-8")
            result = checks.check_file(path, {"format": "markdown", "min_chars": 100})
            self.assertEqual(result["verdict"], "fail")


class BuildHostsTests(unittest.TestCase):
    def test_manifest_excludes_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "a.txt").write_text("hello", encoding="utf-8")
            (dest / "HOST-MANIFEST.json").write_text("{}", encoding="utf-8")
            manifest = build_hosts._manifest(dest)
            paths = [row["path"] for row in manifest["files"]]
            self.assertEqual(paths, ["a.txt"])


class ConfigTests(unittest.TestCase):
    def test_resolve_has_defaults(self):
        cfg = config.resolve()
        self.assertIn("host", cfg)
        self.assertIn("output_root", cfg)
        self.assertIn("fetch", cfg)
        self.assertIn("verification", cfg)


if __name__ == "__main__":
    unittest.main()
