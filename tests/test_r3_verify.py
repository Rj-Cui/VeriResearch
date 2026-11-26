"""R3 P2 regression tests for the deterministic judgment engine (verify).

Covers every fixed defect with a reproduction, before/after style:

1. ``parse_date`` silently truncated ("2025年7月15日发布" -> 2025-01-01,
   "2024-02-30" -> 2024-02-01, full-width dates -> 2025-01-01).  Only a complete
   NFKC-normalised match parses now; a suffix/invalid date returns None.
2. ``quote_ratio`` was a DoS vector: 1.3 MB snapshot + short quote took 6-15 s
   (measured 13.0 s).  The fuzzy fallback is bounded; exact substring matching is
   still first and exact.
3. Negation window was 6 characters, so "并没有出现明显的增长" missed the
   negation, and a double negation only flipped once.  The window now reaches the
   clause boundary (capped at 24) and counts negation expressions (parity).
4. The ``contradicted`` early return fired before the "is the claim's number in
   the quote?" checks, so an unrelated sentence became contradicted/high.  A
   direction conflict now only applies when the claim's numbers are in the quote
   (or the claim states none).
5. The unit check compared "%" with the full-width "％" literally, downgrading a
   normal citation.  Units are NFKC-normalised before comparison.
6. Ledger validation: empty claim text was supported; a missing ``claim_id``
   crashed ``citation_coverage`` with KeyError; an empty ledger exited 0.
7. Corrupted ``manifest.json`` / ``sources.jsonl`` raised an uncaught
   JSONDecodeError traceback; they now produce a readable error and rc=2.
8. A garbage ``status`` or a non-http(s) ``url`` still counted as bound and could
   reach V2; malformed values now count as missing (V1 cap) with a note.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402

CONFIG = config_mod.load_defaults()
BIG_SNAPSHOT_CHARS = 1_331_200  # 1.3 MB of UTF-8-ish Chinese text (chars)


def make_claim(text: str, quote: str, **overrides) -> dict:
    row = {
        "claim_id": "c1",
        "text": text,
        "value": None,
        "unit": None,
        "period": None,
        "source_id": "s1",
        "quote": quote,
        "claim_type": "fact",
    }
    row.update(overrides)
    return row


def make_source(snapshot: str, **overrides) -> dict:
    source = {
        "source_id": "s1",
        "url": "https://example.org/report",
        "fetched_at": util.now_iso(),
        "status": 200,
        "content_hash": util.sha256_bytes(snapshot.encode("utf-8")),
        "snapshot_path": "snapshots/s1.md",
        "published_at": util.now_iso(),
    }
    source.update(overrides)
    return source


def verify_one(claim: dict, snapshot: str, **source_overrides) -> dict:
    """Direct verify_claim call with a verified hash + manifest anchor."""
    source = make_source(snapshot, **source_overrides)
    return verify.verify_claim(
        claim,
        {"s1": source},
        {"s1": snapshot},
        CONFIG,
        hash_verified={"s1": True},
        anchor_states={"s1": "anchored"},
    )


class RunFixture(unittest.TestCase):
    """A minimal run directory, mirroring what fetch/audit produce."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        (self.run_dir / "snapshots").mkdir(parents=True)
        (self.run_dir / "claims").mkdir(parents=True)
        (self.run_dir / "outputs").mkdir(parents=True)

    def write_run(self, claims, sources, *, manifest=None, manifest_raw=None) -> None:
        util.write_jsonl(self.run_dir / "sources.jsonl", sources)
        util.write_jsonl(self.run_dir / "claims" / "claims.jsonl", claims)
        if manifest_raw is not None:
            (self.run_dir / "manifest.json").write_text(manifest_raw, encoding="utf-8")
            return
        if manifest is None:
            manifest = {
                "snapshot_hashes": {
                    str(row["source_id"]): str(row.get("content_hash"))
                    for row in sources
                    if row.get("source_id")
                }
            }
        util.write_json(self.run_dir / "manifest.json", manifest)

    def verify_run(self):
        summary = verify.verify_all(self.run_dir, CONFIG)
        rows = util.read_jsonl(self.run_dir / "claims" / "claims.verified.jsonl")
        return summary, rows

    def snapshot_source(self, snapshot: str, source_id: str = "s1") -> dict:
        rel = f"snapshots/{source_id}.md"
        (self.run_dir / rel).write_text(snapshot, encoding="utf-8")
        return make_source(snapshot, source_id=source_id, snapshot_path=rel)


# ---------------------------------------------------------------------------
# 1. parse_date: complete match only
# ---------------------------------------------------------------------------


class ParseDateStrictTests(unittest.TestCase):
    def test_complete_date_still_parses(self) -> None:
        parsed = util.parse_date("2025年7月15日")
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2025, 7, 15))

    def test_date_with_suffix_is_rejected(self) -> None:
        # Used to match "%Y年" and silently become 2025-01-01 (wrong month).
        # Returning None only leaves freshness unchecked, which is the safer
        # failure mode; the suffix is not stripped on purpose.
        self.assertIsNone(util.parse_date("2025年7月15日发布"))
        self.assertIsNone(util.parse_date("2025年7月15日 发布"))
        self.assertIsNone(util.parse_date("2025-07-15T"))  # incomplete ISO

    def test_invalid_calendar_date_returns_none(self) -> None:
        # Used to fall through to "%Y-%m" and become 2024-02-01 (wrong month).
        self.assertIsNone(util.parse_date("2024-02-30"))
        self.assertIsNone(util.parse_date("2025-13-01"))
        self.assertIsNone(util.parse_date("2025年2月30日"))

    def test_full_width_dates_parse_as_written(self) -> None:
        parsed = util.parse_date("２０２５年７月１５日")
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2025, 7, 15))
        self.assertIsNone(util.parse_date("２０２５－０２－３０"))

    def test_existing_forms_are_kept(self) -> None:
        self.assertEqual(util.parse_date("2025年7月").month, 7)
        self.assertEqual(util.parse_date("2025-07").month, 7)
        self.assertEqual(util.parse_date("20250718").day, 18)
        self.assertEqual(util.parse_date("2025/07/18").day, 18)
        iso = util.parse_date("2025-07-18T10:00:00+08:00")
        self.assertEqual((iso.year, iso.month, iso.day), (2025, 7, 18))
        self.assertIsNone(util.parse_date(None))
        self.assertIsNone(util.parse_date(""))
        self.assertIsNone(util.parse_date("not a date"))


# ---------------------------------------------------------------------------
# 2. quote_ratio: bounded fuzzy fallback on huge snapshots
# ---------------------------------------------------------------------------


def big_filler(chars: int = BIG_SNAPSHOT_CHARS) -> str:
    return ("行业观察：相关数据持续更新。" * (chars // 14 + 2))[:chars]


class QuoteRatioPerformanceTests(unittest.TestCase):
    """Regression for the 6-15 s single call on a 1.3 MB snapshot."""

    def _target_sentence(self) -> str:
        return "2024年公司净利润达到123.45亿元，同比增长20%。"

    def test_short_quote_on_1_3mb_snapshot_under_1_5s(self) -> None:
        snapshot = big_filler()
        started = time.monotonic()
        ratio = util.quote_ratio("2025年公司营收增长30%", snapshot)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5, f"quote_ratio blocked for {elapsed:.2f}s")
        self.assertLess(ratio, 1.0)

    def test_exact_substring_on_1_3mb_snapshot_is_first_and_exact(self) -> None:
        filler = big_filler()
        target = self._target_sentence()
        snapshot = filler[: len(filler) // 2] + target + filler[len(filler) // 2 :]
        started = time.monotonic()
        ratio = util.quote_ratio(target, snapshot)
        elapsed = time.monotonic() - started
        self.assertEqual(ratio, 1.0)  # exact match must never be degraded
        self.assertLess(elapsed, 1.5, f"exact match blocked for {elapsed:.2f}s")

    def test_near_verbatim_quote_inside_1_3mb_snapshot_scores_high(self) -> None:
        # One edited digit: the quote is not a substring, but the fuzzy fallback
        # must still find the anchor window and score it high.
        filler = big_filler()
        target = self._target_sentence()
        snapshot = filler[:1_000_000] + target + filler[1_000_000:]
        near = target.replace("123.45", "123.46")
        started = time.monotonic()
        ratio = util.quote_ratio(near, snapshot)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(ratio, 0.9)
        self.assertLess(ratio, 1.0)
        self.assertLess(elapsed, 1.5, f"fuzzy fallback blocked for {elapsed:.2f}s")

    def test_verify_claim_on_1_3mb_snapshot_under_1_5s(self) -> None:
        snapshot = big_filler()
        claim = make_claim(
            "2025年公司净利润增长30%",
            "2025年公司净利润增长30%",
            value=30, unit="%", period="2025",
        )
        started = time.monotonic()
        row = verify_one(claim, snapshot)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5, f"verify_claim blocked for {elapsed:.2f}s")
        self.assertEqual(row["verdict"], "not_found")

    def test_small_snapshot_fuzzy_ratio_is_unchanged(self) -> None:
        ratio = util.quote_ratio(
            "2025年中国网络文学市场营收574.72亿",
            "2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%。",
        )
        self.assertGreaterEqual(ratio, 0.9)


# ---------------------------------------------------------------------------
# 3. Negation window: clause boundary / 24 chars, double negation parity
# ---------------------------------------------------------------------------


class NegationWindowTests(unittest.TestCase):
    def test_long_modifier_negation_is_detected(self) -> None:
        # The 6-char window only saw "出现明显的" and missed 没有 (a false "up").
        self.assertEqual(util.direction_of("并没有出现明显的增长"), "down")
        self.assertEqual(util.direction_of("并没有出现任何明显的增长"), "down")
        self.assertEqual(util.direction_of("尚未出现明显的上涨"), "down")

    def test_double_negation_cancels(self) -> None:
        # Two negation expressions flip twice, i.e. back to "up"; the old
        # any-marker check flipped only once and said "down".
        self.assertEqual(util.direction_of("并非没有增长"), "up")
        self.assertEqual(util.direction_of("并不是没有增长"), "up")

    def test_single_negations_are_unchanged(self) -> None:
        self.assertEqual(util.direction_of("净利润未实现增长"), "down")
        self.assertEqual(util.direction_of("营收并未下降"), "up")
        self.assertEqual(util.direction_of("不仅增长而且盈利"), "up")
        self.assertEqual(util.direction_of("预计未来增长10%"), "up")
        self.assertEqual(util.direction_of("未成年人用户增长"), "up")

    def test_negation_does_not_leak_from_a_previous_direction_word(self) -> None:
        # 没有 negates 下滑 only; 增长 after 而 must stay up.
        events = util.direction_events("没有下滑而利润增长")
        self.assertEqual(
            [(event["direction"], event["negated"]) for event in events],
            [("up", True), ("up", False)],
        )

    def test_negation_after_previous_direction_word_is_kept(self) -> None:
        events = util.direction_events("亏损扩大但营收没有增长")
        self.assertEqual(events[1]["direction"], "down")
        self.assertTrue(events[1]["negated"])

    def test_direction_conflict_with_long_modifier(self) -> None:
        self.assertEqual(
            util.direction_conflict("公司营收增长", "公司并没有出现明显的增长"),
            ("up", "down"),
        )

    def test_verify_claim_long_modifier_is_contradicted(self) -> None:
        snapshot = "公司并没有出现明显的增长。"
        row = verify_one(
            make_claim("公司营收增长", "公司并没有出现明显的增长"), snapshot
        )
        self.assertEqual(row["verdict"], "contradicted")
        self.assertIn("quote=down", row["notes"])


# ---------------------------------------------------------------------------
# 4. contradicted only when the claim's numbers are in the quote
# ---------------------------------------------------------------------------


class ContradictedGateTests(unittest.TestCase):
    def test_unrelated_quote_is_not_contradicted(self) -> None:
        # Before: direction up vs down => contradicted/high even though 30% never
        # appears in the quote.  The quote is about a different metric, so the
        # number checks must decide (partially_supported), not the direction word.
        snapshot = "2024年公司净利润同比下降10%，低于市场预期。"
        claim = make_claim(
            "2024年公司营收同比增长30%",
            "2024年公司净利润同比下降10%，低于市场预期。",
            value=30, unit="%", period="2024",
        )
        row = verify_one(claim, snapshot)
        self.assertNotEqual(row["verdict"], "contradicted", row)
        self.assertEqual(row["verdict"], "partially_supported", row)
        self.assertIn("value not in quote", row["notes"])

    def test_contradicted_still_fires_when_numbers_are_in_the_quote(self) -> None:
        snapshot = "2024年公司营收10亿元，同比下降10%。"
        claim = make_claim(
            "2024年公司营收10亿元，同比增长10%",
            snapshot,
            value=10, unit="亿元", period="2024",
        )
        row = verify_one(claim, snapshot)
        self.assertEqual(row["verdict"], "contradicted", row)
        self.assertEqual(row["confidence"], "high")
        self.assertIn("claim=up", row["notes"])
        self.assertIn("quote=down", row["notes"])

    def test_contradicted_fires_when_claim_has_no_numbers(self) -> None:
        snapshot = "2024年公司营收大幅下滑。"
        row = verify_one(
            make_claim("公司营收大幅增长", "2024年公司营收大幅下滑"), snapshot
        )
        self.assertEqual(row["verdict"], "contradicted")
        self.assertIn("claim=up", row["notes"])

    def test_period_year_does_not_block_a_direction_conflict(self) -> None:
        # 2024年 is the period, checked separately; the quote fragment "同比增长
        # 30%" does not repeat it.  That must not downgrade the contradiction.
        snapshot = "2024年公司营收同比增长30%。"
        row = verify_one(
            make_claim("2024年公司营收大幅下滑", "同比增长30%"), snapshot
        )
        self.assertEqual(row["verdict"], "contradicted")


# ---------------------------------------------------------------------------
# 5. Full-width percent unit: NFKC before unit comparison
# ---------------------------------------------------------------------------


class FullWidthUnitTests(unittest.TestCase):
    def test_full_width_percent_in_quote_supports_the_claim(self) -> None:
        snapshot = "2024年公司营收增长30％。"
        claim = make_claim(
            "2024年公司营收增长30%", "2024年公司营收增长30％",
            value=30, unit="%", period="2024",
        )
        row = verify_one(claim, snapshot)
        self.assertEqual(row["verdict"], "supported", row)
        self.assertNotIn("unit not in quote", str(row["notes"]))

    def test_full_width_percent_in_claim_unit_matches_ascii_quote(self) -> None:
        snapshot = "2024年公司营收增长30%。"
        claim = make_claim(
            "2024年公司营收增长30%", "2024年公司营收增长30%",
            value=30, unit="％", period="2024",
        )
        row = verify_one(claim, snapshot)
        self.assertEqual(row["verdict"], "supported", row)

    def test_real_unit_mismatch_is_still_flagged(self) -> None:
        snapshot = "2024年公司营收达到30万元。"
        claim = make_claim(
            "2024年公司营收增长30%", "2024年公司营收达到30万元",
            value=30, unit="%", period="2024",
        )
        row = verify_one(claim, snapshot)
        self.assertEqual(row["verdict"], "partially_supported", row)
        self.assertIn("unit not in quote", row["notes"])


# ---------------------------------------------------------------------------
# 6. Ledger validation: empty text / empty ledger / missing claim_id
# ---------------------------------------------------------------------------


class LedgerValidationTests(RunFixture):
    def test_empty_claim_text_is_not_supported(self) -> None:
        snapshot = "2024年公司营收增长30%。"
        row = verify_one(
            make_claim("", "2024年公司营收增长30%。", period="2024"), snapshot
        )
        self.assertEqual(row["verdict"], "not_found")
        self.assertEqual(row["confidence"], "low")
        self.assertIn("empty claim text", row["notes"])

    def test_whitespace_claim_text_is_not_supported(self) -> None:
        snapshot = "2024年公司营收增长30%。"
        row = verify_one(
            make_claim("   ", "2024年公司营收增长30%。", period="2024"), snapshot
        )
        self.assertEqual(row["verdict"], "not_found")

    def test_empty_ledger_is_cannot_audit(self) -> None:
        self.write_run([], [])
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                verify.verify_all(self.run_dir, CONFIG)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("claim ledger is empty", stderr.getvalue())

    def test_empty_ledger_cli_exit_code_is_2(self) -> None:
        self.write_run([], [])
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            code = verify.main(["--run", str(self.run_dir)])
        self.assertEqual(code, 2)
        self.assertIn("cannot audit", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_missing_claim_id_gets_stable_fallback_and_note(self) -> None:
        snapshot = "2024年公司营收同比增长30%。"
        source = self.snapshot_source(snapshot)
        self.write_run(
            [{
                "text": "2024年公司营收同比增长30%",
                "value": 30, "unit": "%", "period": "2024",
                "source_id": "s1", "quote": "2024年公司营收同比增长30%",
                "claim_type": "fact",
            }],
            [source],
            manifest={"snapshot_hashes": {"s1": source["content_hash"]}},
        )
        (self.run_dir / "outputs" / "report.md").write_text(
            "营收 [c1-2]\n", encoding="utf-8"
        )
        summary, rows = self.verify_run()  # used to crash with KeyError('claim_id')
        self.assertEqual(summary["claims"], 1)
        self.assertEqual(rows[0]["claim_id"], "c-auto-1")
        self.assertIn("claim_id missing; assigned c-auto-1", rows[0]["notes"])
        self.assertEqual(summary["counts"].get("supported"), 1)
        self.assertEqual(summary["coverage"]["uncited_claims"], ["c-auto-1"])

    def test_citation_coverage_tolerates_missing_claim_id(self) -> None:
        report = self.run_dir / "outputs" / "report.md"
        report.write_text("正文 [c1]。\n", encoding="utf-8")
        coverage = verify.citation_coverage(report, [{"text": "x"}])
        self.assertEqual(coverage["uncited_claims"], ["c-auto-1"])


# ---------------------------------------------------------------------------
# 7. Corrupted inputs: readable error + rc=2, no traceback
# ---------------------------------------------------------------------------


class CorruptInputTests(RunFixture):
    def _valid_claim(self) -> dict:
        return {
            "claim_id": "c1", "text": "2024年公司营收增长30%",
            "source_id": "s1", "quote": "2024年公司营收增长30%",
            "claim_type": "fact",
        }

    def test_corrupt_sources_jsonl_is_readable_rc2(self) -> None:
        self.write_run([self._valid_claim()], [])
        (self.run_dir / "sources.jsonl").write_text("{not json", encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                verify.verify_all(self.run_dir, CONFIG)
        self.assertEqual(caught.exception.code, 2)
        message = stderr.getvalue()
        self.assertIn("invalid JSON", message)
        self.assertIn("sources.jsonl", message)
        self.assertNotIn("Traceback", message)

    def test_corrupt_manifest_json_is_readable_rc2(self) -> None:
        self.write_run([self._valid_claim()], [], manifest_raw="{oops")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                verify.verify_all(self.run_dir, CONFIG)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("manifest", stderr.getvalue())
        self.assertIn("invalid JSON", stderr.getvalue())

    def test_corrupt_claim_ledger_is_readable_rc2(self) -> None:
        self.write_run([], [])
        (self.run_dir / "claims" / "claims.jsonl").write_text(
            "{bad", encoding="utf-8"
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                verify.verify_all(self.run_dir, CONFIG)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("claim ledger", stderr.getvalue())

    def test_cli_returns_rc2_without_traceback(self) -> None:
        self.write_run([self._valid_claim()], [])
        (self.run_dir / "sources.jsonl").write_text("[1,", encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = verify.main(["--run", str(self.run_dir)])
        self.assertEqual(code, 2)
        self.assertIn("cannot audit", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")


# ---------------------------------------------------------------------------
# 8. status / url format participates in the source binding
# ---------------------------------------------------------------------------


class SourceFormatBindingTests(unittest.TestCase):
    def _claim(self) -> dict:
        return make_claim(
            "2024年公司营收同比增长30%", "2024年公司营收同比增长30%",
            value=30, unit="%", period="2024",
        )

    def _verify(self, **source_overrides) -> dict:
        snapshot = "2024年公司营收同比增长30%。"
        return verify_one(
            self._claim(), snapshot, **source_overrides
        )

    def test_garbage_status_counts_as_missing_and_caps_at_v1(self) -> None:
        row = self._verify(status="total-garbage")
        self.assertEqual(row["verdict"], "supported")
        self.assertIs(row["source_bound"], False)
        self.assertEqual(row["evidence_level"], "V1")
        self.assertIn("status", row["notes"])
        self.assertIn("malformed", row["notes"])

    def test_non_http_url_counts_as_missing_and_caps_at_v1(self) -> None:
        for url in ("example.org/a", "not a url", "ftp://example.org/a",
                    "javascript:alert(1)", "//example.org/a"):
            with self.subTest(url=url):
                row = self._verify(url=url)
                self.assertEqual(row["verdict"], "supported")
                self.assertIs(row["source_bound"], False)
                self.assertEqual(row["evidence_level"], "V1")
                self.assertIn("url", row["notes"])

    def test_unknown_status_sentinel_stays_unknown_not_malformed(self) -> None:
        for status in (None, "", "n/a", "unknown", "-"):
            with self.subTest(status=status):
                row = self._verify(status=status)
                self.assertEqual(row["verdict"], "supported")
                self.assertIs(row["source_bound"], True)
                self.assertEqual(row["evidence_level"], "V2")
                self.assertIn("fetch status unknown", row["notes"])

    def test_valid_http_url_stays_bound_and_reaches_v2(self) -> None:
        row = self._verify()
        self.assertIs(row["source_bound"], True)
        self.assertEqual(row["evidence_level"], "V2")
        self.assertNotIn("source missing", str(row["notes"]))


if __name__ == "__main__":
    unittest.main()
