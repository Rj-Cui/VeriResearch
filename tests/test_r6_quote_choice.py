"""Regression test for quote *selection* when one number appears twice.

The real-report benchmark found: chinawriter states 440亿元 twice -- once with
an explicit 重点平台 scope and once without.  Ranking by "shortest quote"
picked the scoped sentence, so a claim that verbatim matched the unscoped
sentence was downgraded to partially_supported (scope mismatch).  The candidate
ranking now prefers the sentence whose wording overlaps the claim.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import audit  # noqa: E402

SNAPSHOT = (
    "2024年网络文学营收规模约440亿元，综合平台与垂类平台共生，"
    "付费阅读与免费阅读同行，行业多元发展格局基本形成。\n"
    "据全国50家重点网络文学平台数据统计，2024年网络文学营收规模约440亿元。\n"
)


class DuplicateNumberQuoteChoiceTests(unittest.TestCase):
    def test_unscoped_claim_prefers_unscoped_sentence(self) -> None:
        claim = "综合平台与垂类平台共生，2024 年网络文学营收规模约 440 亿元"
        found = audit.locate_quote(claim, SNAPSHOT, audit.build_snapshot_index(SNAPSHOT))
        self.assertTrue(found.get("quote"), found)
        self.assertIn("综合平台", found["quote"])
        self.assertNotIn("重点网络文学平台", found["quote"])

    def test_scoped_claim_prefers_scoped_sentence(self) -> None:
        claim = "据全国 50 家重点网络文学平台数据统计，2024 年网络文学营收规模约 440 亿元"
        found = audit.locate_quote(claim, SNAPSHOT, audit.build_snapshot_index(SNAPSHOT))
        self.assertTrue(found.get("quote"), found)
        self.assertIn("重点网络文学平台", found["quote"])


if __name__ == "__main__":
    unittest.main()
