"""Round-7 regression tests: period/date weaknesses measured by the benchmark.

- date normalisation: 2024年10月7日 / 2024-10-07 / October 7, 2024 / Oct. 7, 2024
- month abbreviations must not end an English sentence (else the month is lost
  from the localized quote)
- Markdown/image link targets must never be used as evidence quotes
- version-table rows: a number that belongs to another branch's row must not
  support a claim about this branch (3.13 bugfix read 3.14's 2030-10)
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402


VERSIONS_TABLE = "\n".join([
    "Supported versions",
    "Branch", "Schedule", "Status", "First release", "End of life",
    "3.15", "PEP 790", "bugfix", "2026-10-09", "2031-10", "Hugo van Kemenade",
    "3.14", "PEP 745", "bugfix", "2025-10-07", "2030-10", "Hugo van Kemenade",
    "3.13", "PEP 719", "security", "2024-10-07", "2029-10", "Thomas Wouters",
    "3.12", "PEP 693", "security", "2023-10-02", "2028-10", "Thomas Wouters",
    "",
])


class DateNormalisationTests(unittest.TestCase):
    def test_extract_dates_all_forms(self) -> None:
        self.assertIn((2024, 10, 7), util.extract_dates("2024年10月7日发布"))
        self.assertIn((2024, 10, 7), util.extract_dates("2024-10-07"))
        self.assertIn((2024, 10, 7), util.extract_dates("October 7, 2024"))
        self.assertIn((2024, 10, 7), util.extract_dates("Oct. 7, 2024"))
        self.assertIn((2024, 10, 7), util.extract_dates("7 Oct 2024"))
        self.assertIn((2024, None, None), util.extract_dates("2024年"))

    def test_date_matches_with_wildcards(self) -> None:
        self.assertTrue(util.date_matches([(2024, None, None)], [(2024, 10, 7)]))
        self.assertTrue(util.date_matches([(2024, 10, 7)], [(2024, 10, None)]))
        self.assertFalse(util.date_matches([(2024, 3, None)], [(2024, 10, 7)]))
        self.assertFalse(util.date_matches([(2023, 10, 7)], [(2024, 10, 7)]))

    def test_month_abbreviation_does_not_end_sentence(self) -> None:
        text = "Release date: Oct. 7, 2024"
        dot = text.index("Oct.") + 3  # the dot after "Oct"
        self.assertFalse(audit._is_english_terminal_dot(text, dot))

    def test_cross_language_date_claim_is_supported(self) -> None:
        source = {
            "source_id": "s1", "url": "https://example.org/r",
            "final_url": "https://example.org/r", "status": 200,
            "content_hash": util.sha256_bytes(b"x"),
            "snapshot_path": "snapshots/s1.txt",
            "fetched_at": util.now_iso(), "published_at": util.now_iso(),
        }
        snapshot = "Release date: Oct. 7, 2024\nThis is the stable release."
        claim = {
            "claim_id": "c1", "text": "Python 3.13 于 2024 年 10 月 7 日发布",
            "value": 2024, "unit": "年", "period": "2024年10月",
            "source_id": "s1", "quote": "Release date: Oct. 7, 2024",
            "claim_type": "fact",
        }
        row = verify.verify_claim(
            claim, {"s1": source}, {"s1": snapshot}, config_mod.load_defaults(),
            hash_verified={"s1": True}, anchor_states={"s1": "anchored"},
        )
        self.assertEqual(row["verdict"], "supported", row.get("notes"))


class MarkupEvidenceTests(unittest.TestCase):
    def test_image_url_is_never_returned_as_quote(self) -> None:
        snapshot = (
            "海外本土生态逐渐形成，新增海外注册用户3000万人，约4万部作品被翻译传播。\n"
            "[](/img/MAIN/2018/04/118229/img/top.jpg)\n"
        )
        found = audit.locate_quote(
            "约 4 万部作品被翻译传播", snapshot, audit.build_snapshot_index(snapshot)
        )
        self.assertTrue(found.get("quote"), found)
        self.assertNotIn(".jpg", found["quote"])
        self.assertNotIn("](/", found["quote"])


class TableRowTests(unittest.TestCase):
    def _quote(self, claim: str) -> dict:
        return audit.locate_quote(
            claim, VERSIONS_TABLE, audit.build_snapshot_index(VERSIONS_TABLE)
        )

    def test_number_from_other_row_is_rejected(self) -> None:
        found = self._quote("Python 3.13 的 bug 修复支持计划到 2030-10")
        self.assertEqual(found.get("quote"), "", found)
        self.assertIn("table row", str(found.get("reason")))

    def test_release_date_from_next_row_is_rejected(self) -> None:
        found = self._quote("Python 3.14 于 2026-10-09 发布")
        self.assertEqual(found.get("quote"), "", found)

    def test_same_row_number_is_accepted(self) -> None:
        found = self._quote("Python 3.13 的安全支持计划到 2029-10")
        self.assertTrue(found.get("quote"), found)
        self.assertIn("2029-10", found["quote"])


if __name__ == "__main__":
    unittest.main()
