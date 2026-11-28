"""Regression tests for the two false-alarm bugs the real-report benchmark found.

1. An *inherited* period (report-level "2024年" assumed for a claim that never
   states it) must not be demanded inside the quote.
2. A date-like value+unit ("2029" + "年") is a date, not a measurement unit;
   an English table writing "2029-10" must not fail the unit check.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402


def make_claim(text: str, quote: str, *, value=None, unit=None, period=None,
               audit: dict | None = None) -> dict:
    claim = {
        "claim_id": "c1",
        "text": text,
        "value": value,
        "unit": unit,
        "period": period,
        "source_id": "s1",
        "quote": quote,
        "claim_type": "fact",
    }
    if audit is not None:
        claim["audit"] = audit
    return claim


class InheritedPeriodTests(unittest.TestCase):
    def _verify(self, claim: dict) -> dict:
        source = {
            "source_id": "s1",
            "url": "https://example.org/a",
            "final_url": "https://example.org/a",
            "status": 200,
            "content_hash": util.sha256_bytes(b"snapshot"),
            "snapshot_path": "snapshots/s1.txt",
            "fetched_at": util.now_iso(),
            "published_at": util.now_iso(),
        }
        snapshot = "中国网络文学用户规模达6.38亿人，同比增长16%。"
        return verify.verify_claim(
            claim, {"s1": source}, {"s1": snapshot}, config_mod.load_defaults(),
            hash_verified={"s1": True}, anchor_states={"s1": "anchored"},
        )

    def test_inherited_period_is_not_required_in_quote(self) -> None:
        # The claim never says 2024; the period came from the report context.
        row = self._verify(make_claim(
            "中国网络文学用户规模达 6.38 亿人", "中国网络文学用户规模达6.38亿人，同比增长16%。",
            value=6.38, unit="亿人", period="2024年",
            audit={"period_inherited": "2024年"},
        ))
        self.assertEqual(row["verdict"], "supported", row.get("notes"))
        self.assertNotIn("period not in quote", str(row.get("notes")))

    def test_explicit_period_is_still_checked(self) -> None:
        row = self._verify(make_claim(
            "2023 年中国网络文学用户规模达 6.38 亿人",
            "中国网络文学用户规模达6.38亿人，同比增长16%。",
            value=6.38, unit="亿人", period="2023年",
        ))
        self.assertEqual(row["verdict"], "partially_supported", row.get("notes"))
        self.assertIn("period not in quote", str(row.get("notes")))


class DateLikeUnitTests(unittest.TestCase):
    def _verify(self, claim: dict, snapshot: str) -> dict:
        source = {
            "source_id": "s1",
            "url": "https://example.org/v",
            "final_url": "https://example.org/v",
            "status": 200,
            "content_hash": util.sha256_bytes(b"snapshot"),
            "snapshot_path": "snapshots/s1.txt",
            "fetched_at": util.now_iso(),
            "published_at": util.now_iso(),
        }
        return verify.verify_claim(
            claim, {"s1": source}, {"s1": snapshot}, config_mod.load_defaults(),
            hash_verified={"s1": True}, anchor_states={"s1": "anchored"},
        )

    def test_date_like_unit_not_required_in_quote(self) -> None:
        snapshot = "3.13 PEP 719 security 2024-10-07 2029-10"
        row = self._verify(make_claim(
            "Python 3.13 的安全支持计划到 2029-10",
            "3.13 PEP 719 security 2024-10-07 2029-10",
            value=2029, unit="年", period="2029-10",
        ), snapshot)
        self.assertEqual(row["verdict"], "supported", row.get("notes"))

    def test_real_measurement_unit_is_still_checked(self) -> None:
        snapshot = "网络文学作品累计规模达440万部。"
        row = self._verify(make_claim(
            "网络文学营收规模约 440 亿元", "网络文学作品累计规模达440万部。",
            value=440, unit="亿元", period=None,
        ), snapshot)
        self.assertEqual(row["verdict"], "partially_supported", row.get("notes"))
        self.assertIn("unit not in quote", str(row.get("notes")))


if __name__ == "__main__":
    unittest.main()
