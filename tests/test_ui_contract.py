"""Guard tests for the output contract (scripts/ui.py)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ui  # noqa: E402
import util  # noqa: E402


class ChannelTests(unittest.TestCase):
    def test_out_data_go_to_stdout(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ui.out("hello")
            ui.data({"ok": True})
        self.assertEqual(out.getvalue().splitlines(), ["hello", '{"ok": true}'])
        self.assertEqual(err.getvalue(), "")

    def test_diagnostics_go_to_stderr(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ui.info("progress")
            ui.warn("careful")
            ui.error("broken")
        self.assertEqual(out.getvalue(), "")
        self.assertIn("progress", err.getvalue())
        self.assertIn("careful", err.getvalue())
        self.assertIn("broken", err.getvalue())

    def test_verbose_and_quiet_flags(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {"VR_VERBOSE": "1"}):
            ui.debug("details")
        self.assertIn("details", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {"VR_QUIET": "1"}):
            ui.info("hidden")
            ui.warn("kept")
        self.assertNotIn("hidden", err.getvalue())
        self.assertIn("kept", err.getvalue())

    def test_log_event_is_best_effort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ui.log_event(tmp, "gate", ok=False)
            line = (Path(tmp) / "logs" / "ui.ndjson").read_text(encoding="utf-8").strip()
            payload = json.loads(line)
            self.assertEqual(payload["event"], "gate")
            self.assertFalse(payload["ok"])
            ui.log_event(Path(tmp) / "readonly\x00bad", "x")  # must not raise


class MachineJsonPurityTests(unittest.TestCase):
    """Each machine-readable command must emit exactly one JSON document on stdout."""

    def _run(self, args: list[str]) -> tuple[int, str, str]:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env)
        return proc.returncode, proc.stdout, proc.stderr

    def _assert_single_json(self, stdout: str, label: str) -> None:
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"{label}: stdout is not pure JSON: {exc}; head={stdout[:120]!r}")
        self.assertIsInstance(parsed, dict, label)

    def test_simple_commands(self) -> None:
        code, out, _ = self._run(["scripts/bench.py", "--json"])
        self._assert_single_json(out, "bench --json")
        code, out, _ = self._run(["scripts/ci_preflight.py", "--json", "--skip-simulation"])
        self._assert_single_json(out, "ci-preflight --json")

    def test_gate_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            (run / "claims").mkdir(parents=True)
            (run / "outputs").mkdir(parents=True)
            util.write_jsonl(run / "claims" / "claims.verified.jsonl", [
                {"claim_id": "c1", "text": "营收 10 亿元", "verdict": "supported",
                 "evidence_level": "V2", "source_id": "s1", "quote": "q"},
            ])
            util.write_json(run / "outputs" / "audit.json",
                            {"counts": {}, "uncited_claims": [], "conflicts": 0})
            code, out, _ = self._run(["scripts/gate.py", "--run", str(run), "--json"])
            self.assertEqual(code, 0)
            self._assert_single_json(out, "gate --json")


if __name__ == "__main__":
    unittest.main()
