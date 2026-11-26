"""P1 regression tests: the benchmark must not rot, and must not self-certify.

Two failure modes are pinned here:

1. **time bomb** — the benchmark used to stamp sources with a fixed
   ``published_at=2026-01-01``.  With an 18-month freshness window that turns
   every control into ``stale`` (recall 8/11, false alarm 16/16) after 2027-08,
   with no code change.  The benchmark is now measured against a clock moved two
   years ahead: the score must not move.
2. **self-reported labels** — adding ``supported`` to one injected-error
   expectation used to move the denominator from 11/16 to 10/17 while the
   benchmark still printed 100%/0%.  ``cases.json`` now carries a frozen
   ``meta`` ledger and the measured denominators must match it; relabeling or
   deleting a case is detected.
"""

from __future__ import annotations

import copy
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import bench  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402

CASES = Path(__file__).resolve().parents[1] / "bench" / "cases.json"


class FakeDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: D401 - datetime protocol
        return cls(2028, 1, 1, tzinfo=tz)


class FakeClock:
    """Move every clock the verifier/benchmark consult to 2028-01-01."""

    def __enter__(self) -> "FakeClock":
        self._util_datetime = util.datetime
        self._verify_datetime = verify.datetime
        util.datetime = FakeDatetime  # type: ignore[assignment]
        verify.datetime = FakeDatetime  # type: ignore[assignment]
        return self

    def __exit__(self, *exc_info: object) -> None:
        util.datetime = self._util_datetime  # type: ignore[assignment]
        verify.datetime = self._verify_datetime  # type: ignore[assignment]


class TimeBombTests(unittest.TestCase):
    def test_bench_sources_get_dates_relative_to_the_run(self) -> None:
        cases = bench.load_cases(CASES)
        with FakeClock(), tempfile.TemporaryDirectory(prefix="vr-bench-clock-") as tmp:
            run_dir, _ = bench.build_run(Path(tmp), cases[0])
            rows = util.read_jsonl(run_dir / "sources.jsonl")
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNotNone(row.get("published_at"))
            published = util.parse_date(row["published_at"])
            self.assertLessEqual(
                util.month_diff(published, FakeDatetime.now()), 18,
                f"synthetic source went stale: {row['published_at']}",
            )

    def test_case_file_has_no_frozen_freshness_dates(self) -> None:
        # A fixed published_at that is still "fresh" today is a time bomb: once
        # the 18-month window passes, every control on that source goes stale.
        # Benchmark sources must derive their date from the run (or opt out with
        # an explicit null), never freeze a calendar date.
        digest = json.loads(CASES.read_text(encoding="utf-8"))
        freshness = int(
            json.loads(
                (Path(__file__).resolve().parents[1] / "config" / "default.json")
                .read_text(encoding="utf-8")
            ).get("freshness_months", 18)
        )
        now = datetime.datetime.now()
        for case in digest["cases"]:
            for source_id, source in case["sources"].items():
                published = source.get("published_at")
                if published is None:
                    continue
                parsed = util.parse_date(published)
                self.assertIsNotNone(
                    parsed, f"{case['id']}/{source_id}: unparsable date {published!r}"
                )
                self.assertGreaterEqual(
                    util.month_diff(parsed, now),
                    freshness,
                    f"{case['id']}/{source_id}: fixed published_at={published!r} is "
                    "still fresh, so it will turn stale with the calendar; omit it "
                    "or use an explicitly stale date",
                )

    def test_benchmark_score_is_identical_two_years_later(self) -> None:
        meta, cases = bench.load_case_file(CASES)
        baseline = bench.run_benchmark(cases)
        with FakeClock():
            later = bench.run_benchmark(cases)
        for key in (
            "recall",
            "false_alarm",
            "detection_total",
            "detection_ok",
            "control_total",
            "control_ok",
            "checks",
            "failed_checks",
        ):
            self.assertEqual(later[key], baseline[key], f"{key} moved when the clock moved")
        self.assertEqual(bench.measure_meta(later), meta)


class MetaGateTests(unittest.TestCase):
    def test_meta_lists_every_required_denominator(self) -> None:
        meta, _cases = bench.load_case_file(CASES)
        for key in bench.META_KEYS:
            self.assertIn(key, meta)
            self.assertIsInstance(meta[key], int, key)

    def test_relabeling_an_injected_error_moves_the_denominator(self) -> None:
        meta, cases = bench.load_case_file(CASES)
        tampered = copy.deepcopy(cases)
        market = next(case for case in tampered if case["id"] == "market-three-scopes")
        injection = next(entry for entry in market["expect"] if "512.8" in entry["contains"])
        # The cheat that used to pass: accept "supported" for a fabricated number.
        injection["verdict"] = ["not_found", "supported"]
        result = bench.run_benchmark(tampered)
        measured = bench.measure_meta(result)
        # The score itself is still 100%/0% -- only the frozen ledger can catch it.
        self.assertEqual(result["recall"], 1.0)
        self.assertNotEqual(
            measured["recall_denominator"], meta["recall_denominator"]
        )
        differences = bench.meta_differences(meta, measured)
        self.assertTrue(
            any("recall_denominator" in item for item in differences), differences
        )

    def test_deleting_a_core_case_is_detected(self) -> None:
        meta, cases = bench.load_case_file(CASES)
        without_market = [
            case for case in copy.deepcopy(cases) if case["id"] != "market-three-scopes"
        ]
        measured = bench.measure_meta(bench.run_benchmark(without_market))
        differences = bench.meta_differences(meta, measured)
        keys = {item.split(":", 1)[0] for item in differences}
        self.assertIn("core_cases", keys)
        self.assertIn("checks", keys)
        self.assertIn("false_alarm_denominator", keys)


if __name__ == "__main__":
    unittest.main()
