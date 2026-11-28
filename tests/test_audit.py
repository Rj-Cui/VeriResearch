"""Tests for the report audit pipeline (no network)."""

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


def make_run(root: Path, snapshots: dict[str, tuple[str, str]]) -> Path:
    """Create a run directory with sources.jsonl and snapshots.

    ``snapshots`` maps source_id -> (url, snapshot_text).
    """
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    rows = []
    for source_id, (url, text) in snapshots.items():
        rel = f"snapshots/{source_id}.md"
        (run_dir / rel).write_text(text, encoding="utf-8")
        rows.append(
            {
                "source_id": source_id,
                "url": url,
                "final_url": url,
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_bytes(text.encode("utf-8")),
                "snapshot_path": rel,
                "title": source_id,
                "publisher": "test",
                "published_at": util.now_iso(),
                "method": "test",
            }
        )
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "test",
            "status": "running",
            "snapshot_hashes": {
                str(row["source_id"]): str(row["content_hash"]) for row in rows
            },
        },
    )
    return run_dir


class SentenceTests(unittest.TestCase):
    def test_chinese_terminators_and_decimals(self) -> None:
        text = "2024年营收495.50亿元，同比增长29.37%。净利5亿元！"
        sentences = audit.split_sentences(text)
        self.assertEqual(len(sentences), 2)
        self.assertIn("495.50", sentences[0]["text"])
        for sentence in sentences:
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])

    def test_offsets_are_exact_substrings(self) -> None:
        text = "  开头。第二句；第三句\n"
        for sentence in audit.split_sentences(text):
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])


class BlockTests(unittest.TestCase):
    def test_code_fence_dropped_and_reference_section_flagged(self) -> None:
        text = "\n".join(
            [
                "# 报告",
                "正文一句。",
                "```",
                "代码里的 999 亿元",
                "```",
                "## 参考资料",
                "1. 某报告 https://example.com/a",
            ]
        )
        blocks = audit.parse_blocks(text)
        kinds = [block["kind"] for block in blocks]
        self.assertNotIn("paragraph", [block["kind"] for block in blocks if "代码" in block["text"]])
        self.assertEqual(kinds.count("heading"), 2)
        ref_blocks = [
            block for block in blocks
            if block.get("in_ref") and block["kind"] != "heading"
        ]
        self.assertEqual(len(ref_blocks), 1)
        self.assertTrue(ref_blocks[0]["text"].startswith("某报告"))

    def test_ordered_reference_list_maps_markers(self) -> None:
        text = "\n".join(
            [
                "# 报告",
                "结论见正文[1]。",
                "## 参考来源",
                "1. 来源甲 https://example.com/a",
                "2. 来源乙 https://example.com/b",
            ]
        )
        references = audit.extract_references(audit.parse_blocks(text))
        self.assertEqual(references["by_marker"].get("1"), "https://example.com/a")
        self.assertEqual(references["by_marker"].get("2"), "https://example.com/b")

    def test_strip_citations(self) -> None:
        self.assertEqual(
            audit.strip_citations("营收达 5 亿元[1]。"), "营收达 5 亿元"
        )
        self.assertEqual(
            audit.strip_citations("营收达 5 亿元（来源见 https://a.com/x）"),
            "营收达 5 亿元",
        )


class ValueTests(unittest.TestCase):
    def test_primary_value_prefers_amount_over_year(self) -> None:
        values = audit.extract_values("2024年营收495.50亿元，同比增长29.37%")
        primary = audit._primary_value(values)
        self.assertIsNotNone(primary)
        self.assertEqual(primary["value"], "495.5")
        self.assertEqual(primary["unit"], "亿元")
        self.assertEqual(audit.extract_period("2024年营收495.50亿元"), "2024年")

    def test_numeric_anchors_split_year_and_amount(self) -> None:
        anchors = audit.numeric_anchors("2024年营收495.50亿元")
        self.assertIn("495.5", anchors["strong"])
        self.assertIn("2024", anchors["weak"])


class LocateQuoteTests(unittest.TestCase):
    SNAPSHOT = (
        "导语段落没有任何数字。\n\n"
        "2024年中国网络文学市场营收规模达495.50亿元，同比增长29.37%。\n\n"
        "其他无关内容。"
    )

    def test_quote_is_verbatim_substring(self) -> None:
        index = audit.build_snapshot_index(self.SNAPSHOT)
        result = audit.locate_quote(
            "2024 年中国网络文学市场营收规模达 495.50 亿元，同比增长 29.37%",
            self.SNAPSHOT,
            index,
        )
        self.assertTrue(result["quote"])
        self.assertIn(result["quote"], self.SNAPSHOT)
        self.assertEqual(result["coverage"], 1.0)

    def test_missing_number_yields_no_quote(self) -> None:
        index = audit.build_snapshot_index(self.SNAPSHOT)
        result = audit.locate_quote("2024 年营收 512.8 亿元", self.SNAPSHOT, index)
        self.assertEqual(result["quote"], "")
        self.assertEqual(result["reason"], "numeric anchor not found in snapshot")

    def test_span_covers_split_sentences(self) -> None:
        snapshot = "根据报告，截至2024年底，作品规模达4210万部。中国用户规模达6.38亿人。"
        index = audit.build_snapshot_index(snapshot)
        result = audit.locate_quote(
            "截至 2024 年底，中国用户规模达 6.38 亿人", snapshot, index
        )
        self.assertTrue(result["quote"])
        self.assertIn("2024", result["quote"])
        self.assertIn("6.38", result["quote"])
        self.assertIn(result["quote"], snapshot)


class AuditPipelineTests(unittest.TestCase):
    URL_A = "https://example.com/a"
    URL_B = "https://example.com/b"

    def _run(self, tmp: Path, report_text: str) -> tuple[Path, dict]:
        cfg = config_mod.load_defaults()
        run_dir = make_run(
            tmp,
            {
                "s1": (
                    self.URL_A,
                    "2024年中国网络文学市场营收规模达495.50亿元，同比增长29.37%。"
                    "截至2024年底，用户规模达6.38亿人。IP改编量为83250部。",
                ),
                "s2": (
                    self.URL_B,
                    "据全国50家重点网络文学平台数据统计，2024年网络文学营收规模约440亿元。",
                ),
            },
        )
        report = tmp / "report.md"
        report.write_text(report_text, encoding="utf-8")
        summary = audit.audit_report(
            report, run_dir, cfg, allow_fetch=False, title="t"
        )
        return run_dir, summary

    def test_pipeline_finds_supported_fabricated_mismatch_and_conflict(self) -> None:
        report_text = "\n".join(
            [
                "# 测试报告",
                "",
                "2024 年中国网络文学市场营收规模达 495.50 亿元，同比增长 29.37%[1]。",
                "",
                "据全国 50 家重点平台统计，2024 年网络文学营收规模约 440 亿元[2]。",
                "",
                "2024 年中国网络文学市场营收规模为 512.8 亿元[2]。",
                "",
                "截至 2024 年底，用户规模达 6.38 亿人。",
                "",
                "2024 年 IP 改编量为 83250 部[2]。",
                "",
                "## 参考来源",
                "",
                f"1. 来源甲 {self.URL_A}",
                f"2. 来源乙 {self.URL_B}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir, summary = self._run(tmp, report_text)
            self.assertEqual(summary["claims"], 5)
            self.assertEqual(summary["references_resolved"], 2)
            verdicts = {
                claim["text"][:12]: claim["verdict"]
                for claim in util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
            }
            # fabricated number is not found
            self.assertEqual(summary["counts"].get("not_found"), 2)
            # uncited but found -> auto matched
            self.assertEqual(len(summary["auto_matched_claims"]), 1)
            # mis-citation: 83250 lives in s1 but the report cites s2
            self.assertEqual(len(summary["citation_mismatches"]), 1)
            self.assertEqual(summary["citation_mismatches"][0]["suggested"], "s1")
            # 495.50 vs 440 is a same-metric conflict
            self.assertEqual(summary["conflicts"], 1)
            audit_md = (run_dir / "outputs" / "audit.md").read_text(encoding="utf-8")
            self.assertIn("报告核查", audit_md)
            self.assertIn("引用张冠李戴", audit_md)
            self.assertTrue(verdicts)

    def test_bom_prefixed_report_is_parsed(self) -> None:
        report_text = "\ufeff# 带 BOM 的报告\n\n2024 年营收达 495.50 亿元[1]。\n\n## 参考来源\n\n1. 来源甲 " + self.URL_A
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir, summary = self._run(tmp, report_text)
            self.assertEqual(summary["claims"], 1)
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            self.assertNotIn("\ufeff", claims[0]["text"])

    def test_reference_list_is_not_audited_as_content(self) -> None:
        report_text = "\n".join(
            [
                "# 报告",
                "",
                "2024 年营收达 495.50 亿元[1]。",
                "",
                "## 参考来源",
                "",
                f"1. 来源甲 {self.URL_A}",
                "2. 某报告 2024 年市场规模 8888 亿元 " + self.URL_B,
            ]
        )
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir, summary = self._run(tmp, report_text)
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            self.assertEqual(len(claims), 1)

    def test_no_sources_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir = tmp / "run"
            run_dir.mkdir()
            (run_dir / "snapshots").mkdir()
            util.write_jsonl(run_dir / "sources.jsonl", [])
            report = tmp / "report.md"
            report.write_text("# 空\n\n没有数字的句子。", encoding="utf-8")
            with self.assertRaises(audit.CannotAudit):
                audit.audit_report(report, run_dir, config_mod.load_defaults(), allow_fetch=False)

    def test_opinion_sentences_are_skipped(self) -> None:
        report_text = "\n".join(
            [
                "# 报告",
                "",
                "我们认为未来三年行业格局会显著变化。",
                "",
                "2024 年营收达 495.50 亿元[1]。",
                "",
                "## 参考来源",
                "",
                f"1. 来源甲 {self.URL_A}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            _, summary = self._run(tmp, report_text)
            self.assertEqual(summary["claims"], 1)


if __name__ == "__main__":
    unittest.main()
