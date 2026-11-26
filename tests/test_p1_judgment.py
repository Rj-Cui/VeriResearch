"""Regression tests for the 2026-11 P1 fixes in the judgment core.

Covers (all previously reproduced defects):
1. Chinese numerals must be value-preserving (30万亿 was rewritten to 300,
   百分之十二点五 to 12%, 亿万 to 0).
2. Direction vocabulary gaps (涨价/降价, 零增长, 减亏, …).
3. A quote that states both directions used to disable the direction check and
   the claim became supported.
4. Short claims (< 8 CJK) skipped the wording check entirely, so a subject swap
   (营收500亿元 vs 净利润500亿元) passed as supported.
5. Windows command splitting and subprocess timeouts (process tree).
"""

from __future__ import annotations

import subprocess
import sys
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402

CONFIG = config_mod.load_defaults()


def make_claim(text: str, quote: str, **kw) -> dict:
    return helpers.make_claim(text, quote, **kw)


def verify_claim(claim: dict, snapshot: str) -> dict:
    source = {
        "source_id": "s1",
        "url": "https://example.org/a",
        "fetched_at": util.now_iso(),
        "status": 200,
        "content_hash": util.sha256_bytes(snapshot.encode("utf-8")),
        "snapshot_path": "snapshots/s1.md",
        "published_at": util.now_iso(),
    }
    return verify.verify_claim(
        claim, {"s1": source}, {"s1": snapshot}, CONFIG,
        hash_verified={"s1": True}, anchor_states={"s1": "anchored"},
    )


class ChineseNumeralTests(unittest.TestCase):
    def test_multiplier_is_not_rewritten(self) -> None:
        # 30万亿元 used to become "300元" (万亿 was parsed as 0).
        self.assertEqual(util.normalize_chinese_numbers("30万亿元"), "30万亿元")
        self.assertEqual(util.normalize_chinese_numbers("三十万亿元"),
                         "30000000000000元")

    def test_decimal_percent_is_value_preserving(self) -> None:
        self.assertEqual(util.normalize_chinese_numbers("百分之十二点五"), "12.5%")
        self.assertEqual(util.normalize_chinese_numbers("二点五成"), "25%")

    def test_words_are_not_numbers(self) -> None:
        for word in ("亿万用户", "统一增长", "一批企业", "一定规模"):
            self.assertEqual(util.normalize_chinese_numbers(word), word)

    def test_integer_forms_still_convert(self) -> None:
        self.assertEqual(util.normalize_chinese_numbers("百分之三十"), "30%")
        self.assertEqual(util.normalize_chinese_numbers("三成"), "30%")
        self.assertEqual(util.normalize_chinese_numbers("三千五百万"), "35000000")
        self.assertEqual(util.chinese_numeral_to_int("三千万"), 30_000_000)


class DirectionVocabularyTests(unittest.TestCase):
    def test_price_directions(self) -> None:
        self.assertEqual(
            util.direction_conflict("产品涨价", "产品降价"), ("up", "down")
        )

    def test_flat_vs_growth(self) -> None:
        self.assertEqual(
            util.direction_conflict("净利润零增长", "净利润同比增长30%"),
            ("flat", "up"),
        )

    def test_loss_directions(self) -> None:
        # 减亏 = losses shrinking (down), 亏损扩大 = losses growing (up).
        self.assertEqual(
            util.direction_conflict("公司大幅减亏", "公司亏损扩大"), ("down", "up")
        )
        self.assertIsNone(
            util.direction_conflict("公司大幅减亏", "公司净利润同比下降40%")
        )

    def test_existing_pairs_unchanged(self) -> None:
        self.assertEqual(
            util.direction_conflict("营收增长", "营收下降"), ("up", "down")
        )
        self.assertIsNone(util.direction_conflict("营收增长", "营收同比增长"))


class MixedDirectionQuoteTests(unittest.TestCase):
    def test_mixed_quote_downgrades_instead_of_supporting(self) -> None:
        claim = make_claim(
            "2024年净利润10亿元，同比下降10%",
            "2024年营收同比增长30%，净利润10亿元，同比下降10%",
            value=10, unit="亿元", period="2024",
        )
        snapshot = "2024年营收同比增长30%，净利润10亿元，同比下降10%。"
        row = verify_claim(claim, snapshot)
        self.assertNotEqual(row["verdict"], "supported", row)
        self.assertEqual(row["verdict"], "partially_supported", row)
        self.assertIn("方向无法确定性确认", row["notes"])

    def test_mixed_quote_still_catches_opposite_direction_near_the_number(self) -> None:
        claim = make_claim(
            "2024年净利润10亿元，同比增长10%",
            "2024年营收同比增长30%，净利润10亿元，同比下降10%",
            value=10, unit="亿元", period="2024",
        )
        snapshot = "2024年营收同比增长30%，净利润10亿元，同比下降10%。"
        row = verify_claim(claim, snapshot)
        self.assertEqual(row["verdict"], "contradicted", row)

    def test_single_direction_quote_unchanged(self) -> None:
        claim = make_claim(
            "2024年营收增长30%", "2024年营收同比增长30%",
            value=30, unit="%", period="2024",
        )
        row = verify_claim(claim, "2024年营收同比增长30%。")
        self.assertEqual(row["verdict"], "supported", row)


class ShortClaimSubjectTests(unittest.TestCase):
    def test_short_claim_subject_swap_is_not_supported(self) -> None:
        # The quote is cut around the number, so it is verbatim in the snapshot;
        # only the subject differs (营收 vs 净利润).  This used to pass because
        # claims under 8 CJK characters skipped the wording check.
        claim = make_claim("营收500亿元", "公司净利润500亿元", value=500, unit="亿元")
        row = verify_claim(claim, "公司净利润500亿元。")
        self.assertNotEqual(row["verdict"], "supported", row)
        self.assertEqual(row["verdict"], "partially_supported", row)

    def test_short_claim_with_matching_subject_stays_supported(self) -> None:
        claim = make_claim("公司营收500亿元", "公司营收500亿元", value=500, unit="亿元")
        row = verify_claim(claim, "公司营收500亿元。")
        self.assertEqual(row["verdict"], "supported", row)


class CommandHelpersTests(unittest.TestCase):
    def test_windows_style_paths_survive_split(self) -> None:
        command = r'"C:\Python311\python.exe" "D:\agent dir\run.py" --mode ""'
        parts = util.split_command(command)
        self.assertEqual(parts[0], r"C:\Python311\python.exe")
        self.assertEqual(parts[1], r"D:\agent dir\run.py")
        self.assertEqual(parts[-1], "")
        self.assertEqual(util.split_command(["a", "b"]), ["a", "b"])

    def test_timeout_kills_grandchild_instead_of_blocking(self) -> None:
        # The grandchild inherits the pipes; subprocess.run(timeout=) would keep
        # waiting for it.  run_capture must kill the whole tree and return.
        code = (
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "time.sleep(60)\n"
        )
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            util.run_capture([sys.executable, "-c", code], timeout=1.5)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 15, f"run_capture blocked for {elapsed:.1f}s")

    def test_run_capture_returns_output_and_code(self) -> None:
        result = util.run_capture(
            [sys.executable, "-c", "import sys; print('ok'); sys.exit(3)"], timeout=20
        )
        self.assertEqual(result.returncode, 3)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
