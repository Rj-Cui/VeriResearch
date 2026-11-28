"""Tests for the release gate (`scripts/gate.py` / `vr gate`)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import gate  # noqa: E402
import util  # noqa: E402


def make_claim(text: str, verdict: str = "supported", level: str = "V2",
               claim_id: str = "c1", source: str = "s1") -> dict:
    return {
        "claim_id": claim_id,
        "text": text,
        "verdict": verdict,
        "evidence_level": level,
        "source_id": source,
        "quote": "q",
    }


def make_run(root: Path, claims: list[dict], *, uncited: list[str] | None = None,
             conflicts: int = 0) -> Path:
    run = root / "run"
    (run / "claims").mkdir(parents=True, exist_ok=True)
    (run / "outputs").mkdir(parents=True, exist_ok=True)
    util.write_jsonl(run / "claims" / "claims.verified.jsonl", claims)
    util.write_json(run / "outputs" / "audit.json", {
        "counts": {},
        "uncited_claims": uncited or [],
        "conflicts": conflicts,
    })
    return run


def run_gate(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = gate.main(argv)
    return code, out.getvalue(), err.getvalue()


class AbsoluteGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vr-gate-"))

    def test_clean_report_passes(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")])
        code, out, _ = run_gate(["--run", str(run), "--profile", "research"])
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)

    def test_v1_supported_blocks(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元", level="V1")])
        code, out, _ = run_gate(["--run", str(run)])
        self.assertEqual(code, 1, out)
        self.assertIn("below V2", out)

    def test_conflict_blocks(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")], conflicts=1)
        code, out, _ = run_gate(["--run", str(run)])
        self.assertEqual(code, 1, out)
        self.assertIn("cross-source conflicts", out)

    def test_uncited_blocks(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")], uncited=["c1"])
        code, out, _ = run_gate(["--run", str(run)])
        self.assertEqual(code, 1, out)
        self.assertIn("uncited", out)

    def test_ratio_depends_on_profile(self) -> None:
        claims = [make_claim(f"claim {index}", "not_found" if index < 2 else "supported",
                             claim_id=f"c{index}") for index in range(10)]
        run = make_run(self.tmp, claims)
        code_research, _, _ = run_gate(["--run", str(run), "--profile", "research"])
        code_compliance, out, _ = run_gate(["--run", str(run), "--profile", "compliance"])
        self.assertEqual(code_research, 0, "2/10 unsafe is under research's 30%")
        self.assertEqual(code_compliance, 1, out)
        self.assertIn("unsupported ratio", out)


class IncrementalGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vr-gate-inc-"))

    def _baseline(self, claims: list[dict], name: str = "baseline.json") -> Path:
        # Build the baseline directly: the fixture may contain problems, and
        # `--write-baseline` is deliberately evaluated with the normal gate.
        run = make_run(self.tmp / name.replace(".", "-"), claims)
        path = self.tmp / name
        util.write_json(path, gate.build_baseline(gate.load_run(run), "research"))
        return path

    def test_unchanged_problems_do_not_block(self) -> None:
        claims = [make_claim("营收 10 亿元", "not_found", level=None)]
        baseline = self._baseline(claims)
        run = make_run(self.tmp / "run2", claims)
        code, out, _ = run_gate(["--run", str(run), "--baseline", str(baseline)])
        self.assertEqual(code, 0, out)
        self.assertIn("incremental=True", out)

    def test_new_problem_blocks(self) -> None:
        baseline = self._baseline([make_claim("营收 10 亿元", "not_found", level=None)])
        run = make_run(self.tmp / "run2", [
            make_claim("营收 10 亿元", "not_found", level=None),
            make_claim("净利润 5 亿元", "contradicted", level=None, claim_id="c2"),
        ])
        code, out, _ = run_gate(["--run", str(run), "--baseline", str(baseline)])
        self.assertEqual(code, 1, out)
        self.assertIn("new problem", out)

    def test_regression_blocks(self) -> None:
        baseline = self._baseline([make_claim("营收 10 亿元")])
        run = make_run(self.tmp / "run2", [make_claim("营收 10 亿元", "not_found", level=None)])
        code, out, _ = run_gate(["--run", str(run), "--baseline", str(baseline)])
        self.assertEqual(code, 1, out)
        self.assertIn("regressed", out)

    def test_resolved_is_reported(self) -> None:
        baseline = self._baseline([make_claim("营收 10 亿元", "not_found", level=None)])
        run = make_run(self.tmp / "run2", [make_claim("营收 10 亿元", "supported")])
        code, out, _ = run_gate(["--run", str(run), "--baseline", str(baseline)])
        self.assertEqual(code, 0, out)
        self.assertIn("resolved since baseline: 1", out)

    def test_strict_enforces_absolute_with_baseline(self) -> None:
        claims = [make_claim("营收 10 亿元", "not_found", level=None)]
        baseline = self._baseline(claims)
        run = make_run(self.tmp / "run2", claims)
        code, out, _ = run_gate([
            "--run", str(run), "--baseline", str(baseline),
            "--profile", "compliance", "--strict",
        ])
        self.assertEqual(code, 1, out)
        self.assertIn("unsupported ratio", out)

    def test_missing_or_broken_baseline_is_rc2(self) -> None:
        run = make_run(self.tmp / "run3", [make_claim("营收 10 亿元")])
        code, _, err = run_gate(["--run", str(run), "--baseline", str(self.tmp / "nope.json")])
        self.assertEqual(code, 2, err)
        broken = self.tmp / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        code, _, err = run_gate(["--run", str(run), "--baseline", str(broken)])
        self.assertEqual(code, 2, err)


class OutputModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vr-gate-out-"))

    def test_warn_mode_never_fails(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")], conflicts=1)
        code, out, _ = run_gate(["--run", str(run), "--mode", "warn"])
        self.assertEqual(code, 0, out)
        self.assertIn("WARN", out)

    def test_host_mode_is_one_json_line(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")], conflicts=1)
        code, out, _ = run_gate(["--run", str(run), "--mode", "host"])
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, out)
        payload = json.loads(lines[0])
        self.assertFalse(payload["allow_publish"])
        self.assertEqual(payload["profile"], "research")
        self.assertIn("evidence export", payload["evidence_hint"])

    def test_markdown_and_json_outputs(self) -> None:
        run = make_run(self.tmp, [make_claim("营收 10 亿元")])
        code, out, _ = run_gate(["--run", str(run), "--markdown"])
        self.assertEqual(code, 0)
        self.assertIn("VeriResearch gate", out)
        code, out, _ = run_gate(["--run", str(run), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["schema"], gate.GATE_SCHEMA)
        self.assertTrue(payload["ok"])

    def test_missing_claims_ledger_is_rc2(self) -> None:
        empty = self.tmp / "empty"
        (empty / "claims").mkdir(parents=True)
        code, _, err = run_gate(["--run", str(empty)])
        self.assertEqual(code, 2, err)


class HelperTests(unittest.TestCase):
    def test_severity_and_level_helpers(self) -> None:
        self.assertGreater(gate.severity({"verdict": "contradicted"}),
                           gate.severity({"verdict": "partially_supported"}))
        self.assertEqual(gate.severity({"verdict": "inference"}), 0)
        self.assertGreater(gate.level_rank({"evidence_level": "V2"}),
                           gate.level_rank({"evidence_level": "V1"}))
        self.assertEqual(gate.level_rank({}), 0)

    def test_normalise_text_ignores_citations_and_spaces(self) -> None:
        self.assertEqual(gate.normalise_text("营收 10 亿元[1]。"),
                         gate.normalise_text("营收10亿元。"))


if __name__ == "__main__":
    unittest.main()
