"""Regression tests for the 2026-11 P1 fixes in audit.py citation handling.

1. ``[1,2]`` / ``[1-3]`` / ``【1】`` / post-terminator ``。[1]`` citations are
   parsed.  Multi-citation sentences used to only ever check the first source
   (false "wrong source" accusations) and a marker after the full stop was
   attributed to nothing (citation rate collapsed to 0%).
2. Multi-fact sentences kept the citation only in their last chunk, so the
   earlier chunks were reported as "numbers with no citation".
3. ``万亿`` is recognised as a unit (30万亿元 used to be read as 30万).
4. Period precision: 2024年1月 and 2024年2月 are different periods.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

import audit  # noqa: E402
import conflicts as conflicts_mod  # noqa: E402


def make_run(root: Path, snapshots: dict[str, str]) -> Path:
    return helpers.make_run(root, snapshots, run_id="refs")


def run_audit(tmp: Path, report_text: str, snapshots: dict[str, str]) -> list[dict]:
    rows, _run, _summary = helpers.run_audit(tmp, report_text, snapshots, run_id="refs")
    return rows


class MarkerParsingTests(unittest.TestCase):
    def _citations(self, text: str):
        by_marker = {"1": "https://a", "2": "https://b", "3": "https://c"}
        return audit.sentence_citations(text, by_marker, {})

    def test_comma_list_keeps_every_marker(self) -> None:
        markers = [row["marker"] for row in self._citations("营收 10 亿元[1,2]。")]
        self.assertEqual(markers, ["1", "2"])

    def test_range_is_expanded(self) -> None:
        markers = [row["marker"] for row in self._citations("营收 10 亿元[1-3]。")]
        self.assertEqual(markers, ["1", "2", "3"])

    def test_fullwidth_brackets(self) -> None:
        markers = [row["marker"] for row in self._citations("营收 10 亿元【1】。")]
        self.assertEqual(markers, ["1"])

    def test_citation_only_fragment_merges_into_previous_sentence(self) -> None:
        text = "营收 10 亿元。[1]\n\n净利润 3 亿元。[2]"
        sentences = audit.merge_citation_fragments(audit.split_sentences(text), text)
        self.assertEqual(len(sentences), 2)
        for sentence in sentences:
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])
        self.assertIn("[1]", sentences[0]["text"])


class MultiCitationAuditTests(unittest.TestCase):
    REPORT = (
        "# 简报\n\n"
        "2024 年公司营收达 10 亿元[1,2]。\n\n"
        "## 参考来源\n\n"
        "1. 甲公司 https://example.org/s1\n"
        "2. 乙公司 https://example.org/s2\n"
    )

    def test_number_in_second_cited_source_is_not_a_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rows = run_audit(
                Path(tmp), self.REPORT,
                {"s1": "2024年员工总数为500人。", "s2": "2024年公司营收达10亿元。"},
            )
            claim = rows[0]
            self.assertEqual(claim["source_id"], "s2", claim)
            self.assertNotIn("citation_mismatch", claim["audit"], claim["audit"])
            self.assertEqual(claim["verdict"], "supported", claim)

    def test_post_terminator_citation_is_attributed(self) -> None:
        report = (
            "# 简报\n\n2024 年公司营收达 10 亿元。[1]\n\n"
            "## 参考来源\n\n1. 甲公司 https://example.org/s1\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            rows = run_audit(Path(tmp), report, {"s1": "2024年公司营收达10亿元。"})
            claim = rows[0]
            self.assertEqual(claim["audit"]["cited_source_id"], "s1", claim["audit"])
            self.assertFalse(claim["audit"].get("uncited"), claim["audit"])
            self.assertEqual(claim["verdict"], "supported", claim)


class MultiFactChunkCitationTests(unittest.TestCase):
    def test_split_chunks_inherit_the_sentence_citation(self) -> None:
        # The second number is NOT in the snapshot, so the whole sentence cannot
        # be located as one span and the multi-fact split runs.  The citation
        # marker sits at the end of the sentence, i.e. only in the last chunk;
        # the earlier chunk used to be reported as "number with no citation".
        report = (
            "# 简报\n\n"
            "2024 年营收 10 亿元，净利润 99 亿元[1]。\n\n"
            "## 参考来源\n\n1. 年报 https://example.org/s1\n"
        )
        snapshot = "2024年营收10亿元。公司净利润3亿元。"
        with tempfile.TemporaryDirectory() as tmp:
            rows = run_audit(Path(tmp), report, {"s1": snapshot})
            self.assertGreaterEqual(len(rows), 2, rows)
            for claim in rows:
                self.assertFalse(claim["audit"].get("uncited"), claim)
                self.assertEqual(claim["audit"].get("cited_source_ids"), ["s1"], claim)


class UnitAndPeriodTests(unittest.TestCase):
    def test_wanyi_is_a_unit(self) -> None:
        values = audit.extract_values("2024年公司营收30万亿元")
        wanyi = [item for item in values if item["unit"] in ("万亿", "万亿元")]
        self.assertEqual(len(wanyi), 1, values)
        self.assertEqual(wanyi[0]["value"], "3E+1")

    def test_month_periods_are_distinct(self) -> None:
        self.assertEqual(audit.extract_period("2024年1月营收10亿元"), "2024年1月")
        self.assertEqual(audit.extract_period("2024年2月营收10亿元"), "2024年2月")
        self.assertEqual(audit.extract_period("2024年1—6月营收10亿元"), "2024年1-6月")
        self.assertEqual(audit.extract_period("2024H1营收10亿元"), "2024H1")

    def test_different_months_do_not_become_a_conflict(self) -> None:
        claims = [
            {"claim_id": "c1", "text": "2024年1月营收10亿元", "value": 10,
             "unit": "亿元", "period": "2024年1月", "source_id": "s1",
             "verdict": "supported"},
            {"claim_id": "c2", "text": "2024年2月营收10亿元", "value": 10,
             "unit": "亿元", "period": "2024年2月", "source_id": "s2",
             "verdict": "supported"},
        ]
        result = conflicts_mod.detect_conflicts(claims)
        self.assertEqual(result["count"], 0, result)


if __name__ == "__main__":
    unittest.main()
