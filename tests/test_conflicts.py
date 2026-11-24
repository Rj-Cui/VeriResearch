"""Tests for cross-source numeric conflict detection (no network)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import conflicts  # noqa: E402


def claim(claim_id: str, text: str, value, unit: str, period: str,
          source_id: str, verdict: str = "supported") -> dict:
    return {
        "claim_id": claim_id,
        "text": text,
        "value": value,
        "unit": unit,
        "period": period,
        "source_id": source_id,
        "quote": "quote",
        "claim_type": "fact",
        "verdict": verdict,
    }


class MetricHeadTests(unittest.TestCase):
    def test_market_words_are_structural(self) -> None:
        left = conflicts.metric_head("2024 年中国网络文学市场营收规模达 495.50 亿元", "495.5")
        right = conflicts.metric_head("据全国 50 家平台统计，2024 年网络文学营收规模约 440 亿元", "440")
        self.assertEqual(left, "网络文学营收")
        self.assertEqual(right, "网络文学营收")
        self.assertEqual(conflicts.head_similarity(left, right), 1.0)

    def test_metric_words_are_kept(self) -> None:
        revenue = conflicts.metric_head("2024 年中国网络文学市场营收规模达 495.50 亿元", "495.5")
        ip = conflicts.metric_head("2024 年中国网络文学 IP 改编市场规模达 2985.6 亿元", "2985.6")
        overseas = conflicts.metric_head("2024 年网络文学出海市场规模超过 50 亿元", "50")
        self.assertLess(conflicts.head_similarity(revenue, ip), 0.7)
        self.assertLess(conflicts.head_similarity(revenue, overseas), 0.7)

    def test_similarity_is_symmetric_and_short_heads_do_not_match_everything(self) -> None:
        self.assertEqual(
            conflicts.head_similarity("网络文学", "网络文学"),
            1.0,
        )
        self.assertLessEqual(
            conflicts.head_similarity("网络文学", "网络文学IP改编"), 0.7
        )

    def test_unit_and_period_normalization(self) -> None:
        self.assertEqual(conflicts.normalize_unit("亿"), conflicts.normalize_unit("亿元"))
        self.assertEqual(conflicts.normalize_period("2024年"), "2024")
        self.assertEqual(conflicts.normalize_period("2024年第1季度"), "2024-Q1")


class DetectTests(unittest.TestCase):
    def test_same_metric_different_sources_is_a_conflict(self) -> None:
        claims = [
            claim("c1", "2024 年中国网络文学市场营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年网络文学营收规模约 440 亿元", 440, "亿元", "2024", "s2"),
        ]
        result = conflicts.detect_conflicts(claims)
        self.assertEqual(result["count"], 1)
        self.assertEqual(len(result["conflicts"][0]["values"]), 2)
        self.assertGreater(result["conflicts"][0]["spread"], 0.1)

    def test_different_metric_is_not_a_high_confidence_conflict(self) -> None:
        claims = [
            claim("c1", "2024 年中国网络文学市场营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年中国网络文学 IP 改编市场规模达 2985.6 亿元", 2985.6, "亿元", "2024", "s3"),
        ]
        result = conflicts.detect_conflicts(claims)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["loose_count"], 1)

    def test_same_source_is_not_a_conflict(self) -> None:
        claims = [
            claim("c1", "2024 年网络文学营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年网络文学营收规模约 440 亿元", 440, "亿元", "2024", "s1"),
        ]
        self.assertEqual(conflicts.detect_conflicts(claims)["count"], 0)

    def test_failed_claims_are_excluded(self) -> None:
        claims = [
            claim("c1", "2024 年网络文学营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年网络文学营收规模约 440 亿元", 440, "亿元", "2024", "s2",
                  verdict="not_found"),
        ]
        self.assertEqual(conflicts.detect_conflicts(claims)["count"], 0)

    def test_rounding_noise_is_ignored(self) -> None:
        claims = [
            claim("c1", "2024 年网络文学营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年网络文学营收规模约 495.49 亿元", 495.49, "亿元", "2024", "s2"),
        ]
        self.assertEqual(conflicts.detect_conflicts(claims)["count"], 0)

    def test_inference_claims_are_ignored(self) -> None:
        claims = [
            claim("c1", "2024 年网络文学营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            {
                "claim_id": "c2",
                "text": "2024 年网络文学营收规模约 440 亿元",
                "value": 440,
                "unit": "亿元",
                "period": "2024",
                "source_id": "s2",
                "claim_type": "inference",
                "verdict": "inference",
            },
        ]
        self.assertEqual(conflicts.detect_conflicts(claims)["count"], 0)

    def test_render_markdown_is_readable(self) -> None:
        claims = [
            claim("c1", "2024 年中国网络文学市场营收规模达 495.50 亿元", 495.5, "亿元", "2024", "s1"),
            claim("c2", "2024 年网络文学营收规模约 440 亿元", 440, "亿元", "2024", "s2"),
        ]
        markdown = conflicts.render_markdown(conflicts.detect_conflicts(claims))
        self.assertIn("高置信冲突", markdown)
        self.assertIn("495.5", markdown)
        self.assertIn("440", markdown)


if __name__ == "__main__":
    unittest.main()
