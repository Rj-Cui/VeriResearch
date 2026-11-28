"""Regression tests for subject-aware quote localization (2026-11 round 3).

The bug: numbers and CJK words are identical, only the Latin entity differs
(``A公司`` vs ``C公司``).  Character overlap cannot see it, so a claim about C
company could be "supported" by a sentence about A company.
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


def make_run(root: Path, snapshots: dict[str, str]) -> Path:
    return helpers.make_run(root, snapshots, run_id="subject")


def run_audit(tmp: Path, report_text: str, snapshots: dict[str, str]) -> tuple[list[dict], Path]:
    rows, run_dir, _summary = helpers.run_audit(tmp, report_text, snapshots, run_id="subject")
    return rows, run_dir


REPORT_A = (
    "# 简报\n\n2024 年 A 公司营收达 10 亿元[1]。\n\n"
    "## 参考来源\n\n1. 财报甲 https://example.org/s1\n"
)


class SubjectTests(unittest.TestCase):
    def test_entity_conflict_is_flagged(self) -> None:
        report = (
            "# 简报\n\n2024 年 C 公司营收达 10 亿元[1]。\n\n"
            "## 参考来源\n\n1. 财报甲 https://example.org/s1\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            rows, _run = run_audit(Path(tmp), report, {"s1": "2024年A公司营收达10亿元。"})
            claim = rows[0]
            self.assertTrue(
                claim["audit"].get("quote_subject_mismatch"),
                claim["audit"],
            )
            # The numbers match but the entity does not: must not be supported.
            self.assertEqual(claim["verdict"], "partially_supported", claim)

    def test_matching_entity_is_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rows, _run = run_audit(Path(tmp), REPORT_A, {"s1": "2024年A公司营收达10亿元。"})
            claim = rows[0]
            self.assertFalse(claim["audit"].get("quote_subject_mismatch"), claim["audit"])
            self.assertEqual(claim["verdict"], "supported", claim)

    def test_auto_match_prefers_the_entity_that_matches(self) -> None:
        # No citation markers: the same number is in two sources, only s2 is
        # about C company.  Auto-match used to take the first source it saw.
        report = "# 简报\n\n2024 年 C 公司营收达 10 亿元。\n"
        snapshots = {
            "s1": "2024年A公司营收达10亿元。",
            "s2": "2024年C公司营收达10亿元。",
        }
        with tempfile.TemporaryDirectory() as tmp:
            rows, _run = run_audit(Path(tmp), report, snapshots)
            claim = rows[0]
            self.assertEqual(claim["source_id"], "s2", claim)
            self.assertFalse(claim["audit"].get("quote_subject_mismatch"), claim["audit"])

    def test_citation_mismatch_suggestion_skips_wrong_entity(self) -> None:
        # The cited source does not contain the number at all; the only other
        # source contains it but for a different company -> do not "fix" the
        # citation to that source.
        report = (
            "# 简报\n\n2024 年 C 公司营收达 10 亿元[1]。\n\n"
            "## 参考来源\n\n1. 财报甲 https://example.org/s1\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            rows, _run = run_audit(
                Path(tmp), report,
                {"s1": "2024年员工500人。", "s2": "2024年A公司营收达10亿元。"},
            )
            claim = rows[0]
            suggestion = claim["audit"].get("citation_mismatch") or {}
            self.assertNotEqual(suggestion.get("suggested"), "s2", claim["audit"])


class LocateQuoteUnitTests(unittest.TestCase):
    SNAPSHOT = "2024年A公司营收达10亿元。2024年C公司营收达10亿元。"

    def test_locate_prefers_matching_entity(self) -> None:
        index = audit.build_snapshot_index(self.SNAPSHOT)
        info = audit.locate_quote("2024年C公司营收达10亿元", self.SNAPSHOT, index)
        self.assertIn("C公司", info["quote"], info)
        self.assertFalse(info["subject_mismatch"], info)

    def test_locate_flags_missing_entity(self) -> None:
        snapshot = "2024年A公司营收达10亿元。"
        index = audit.build_snapshot_index(snapshot)
        info = audit.locate_quote("2024年C公司营收达10亿元", snapshot, index)
        self.assertTrue(info["subject_mismatch"], info)
        self.assertLess(info["subject_score"], 0.5, info)

    def test_locate_without_latin_tokens_has_no_conflict(self) -> None:
        snapshot = "2024年公司营收达10亿元。"
        index = audit.build_snapshot_index(snapshot)
        info = audit.locate_quote("2024年公司营收达10亿元", snapshot, index)
        self.assertFalse(info["subject_mismatch"], info)


if __name__ == "__main__":
    unittest.main()
