"""The audit benchmark must stay green and must stay honest."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import bench  # noqa: E402

CASES = Path(__file__).resolve().parents[1] / "bench" / "cases.json"


class BenchCaseFileTests(unittest.TestCase):
    def test_cases_are_well_formed(self) -> None:
        cases = bench.load_cases(CASES)
        self.assertGreaterEqual(len(cases), 10)
        ids = [case["id"] for case in cases]
        self.assertEqual(len(ids), len(set(ids)), "duplicate case id")
        for case in cases:
            self.assertTrue(case.get("sources"), case["id"])
            self.assertTrue(case.get("report"), case["id"])
            for source_id, source in case["sources"].items():
                self.assertTrue(source.get("text"), f"{case['id']}/{source_id}")
                self.assertTrue(source.get("url"), f"{case['id']}/{source_id}")
            self.assertIsInstance(case.get("expect") or [], list)

    def test_core_and_known_limit_cases_both_exist(self) -> None:
        cases = bench.load_cases(CASES)
        core = [case for case in cases if not case.get("informational")]
        known = [case for case in cases if case.get("informational")]
        self.assertGreaterEqual(len(core), 8)
        # Known limits are part of the contract: if this fails, someone silently
        # turned a documented limitation into a supported case.
        self.assertGreaterEqual(len(known), 3)


class BenchScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.meta, cls.cases = bench.load_case_file(CASES)
        cls.result = bench.run_benchmark(cls.cases)

    def test_recall_threshold(self) -> None:
        self.assertGreaterEqual(self.result["recall"], 0.9, self.result)

    def test_false_alarm_threshold(self) -> None:
        self.assertLessEqual(self.result["false_alarm"], 0.1, self.result)

    def test_meta_matches_measured_ledger(self) -> None:
        # The denominators are frozen in cases.json meta.  If a verdict label is
        # edited (e.g. an injected error gets "supported" added) the measured
        # denominator moves and this assertion fails instead of the benchmark
        # silently reporting 100%/0% on a different denominator.
        measured = bench.measure_meta(self.result)
        self.assertEqual(
            bench.meta_differences(self.meta, measured),
            [],
            f"cases.json meta={self.meta!r} measured={measured!r}",
        )
        self.assertEqual(set(self.meta), set(bench.META_KEYS))

    def test_control_passes_only_when_fully_supported(self) -> None:
        # A control passes only when the claim is fully supported.  The
        # cross-language case currently tolerates partially_supported (its check
        # is "ok") but must still count as a false alarm.  No specific verdict is
        # pinned: if the implementation improves, the metric follows the actual
        # verdicts instead of a stale hardcoded number.
        cross = next(
            case for case in self.result["core_cases"] if case["id"] == "cross-language"
        )
        self.assertEqual(cross["control_total"], 1)
        cross_check = next(
            check for check in cross["checks"] if check["kind"] == "control"
        )
        expected_ok = 1 if cross_check["actual"] == "supported" else 0
        self.assertEqual(cross["control_ok"], expected_ok, cross_check)
        unsupported = sum(
            1
            for case in self.result["core_cases"]
            for check in case["checks"]
            if check["kind"] == "control" and check["actual"] != "supported"
        )
        self.assertEqual(
            self.result["control_total"] - self.result["control_ok"], unsupported
        )

    def test_no_core_check_fails(self) -> None:
        failures = [
            (case["id"], check)
            for case in self.result["core_cases"]
            for check in case["failed"]
        ]
        self.assertEqual(failures, [])

    def test_known_limits_are_reported_not_hidden(self) -> None:
        known = self.result["known_limit_cases"]
        self.assertTrue(known)
        unmet = [
            check for case in known for check in case["checks"] if not check["ok"]
        ]
        # At least one documented limitation must still be unmet, otherwise the
        # "known limits" table is just decoration.
        self.assertGreaterEqual(len(unmet), 1, known)

    def test_markdown_mentions_both_sections(self) -> None:
        markdown = bench.render_markdown(self.result)
        self.assertIn("注入错误检出率", markdown)
        self.assertIn("已知能力边界", markdown)
        self.assertIn("不计入", markdown)


if __name__ == "__main__":
    unittest.main()
