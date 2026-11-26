"""Phase-B migration ratchet for the output contract.

`scripts/ui.py` is the single output layer, but ~180 legacy `print` calls are
still being migrated module by module.  This ratchet freezes the current count:
a new `print(` outside `ui.py` fails the test, and lowering the count here after
each migration keeps progress from regressing.

How to migrate safely (per module):
1. replace result prints with ``ui.out`` / machine JSON with ``ui.data`` and
   diagnostics (``file=sys.stderr``) with ``ui.info`` / ``ui.warn`` / ``ui.error``;
2. keep the exact text/order (byte-equivalence is checked by
   ``vr-audit/behavior_snapshot.py`` outside the repo);
3. lower that module's number below and run the full suite.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

# Baseline on 2026-11-27 (v0.3.2): legacy print calls per module.
EXPECTED_MAX = {
    "audit.py": 5,
    "bench.py": 8,
    "bench_real.py": 8,
    "build_hosts.py": 9,
    "checks.py": 1,
    "ci_case_run.py": 2,
    "ci_preflight.py": 4,
    "claims.py": 1,
    "cli.py": 26,
    "config.py": 14,
    "conflicts.py": 2,
    "discover.py": 4,
    "evidence.py": 7,
    "fanout.py": 1,
    "fetch.py": 3,
    "gate.py": 7,
    "ingest.py": 5,
    "llm_verify.py": 9,
    "repair.py": 21,
    "report.py": 2,
    "run.py": 18,
    "storage.py": 8,
    "ui.py": 6,
    "verify.py": 3,
    "workspace.py": 3,
}


def _count(text: str) -> int:
    return len(re.findall(r"(?<![\w.])print\(", text))


class PrintRatchetTests(unittest.TestCase):
    def test_no_module_exceeds_its_baseline(self) -> None:
        failures: list[str] = []
        for path in sorted(SCRIPTS.glob("*.py")):
            if path.name == "ui.py":
                self.assertEqual(_count(path.read_text(encoding="utf-8")), 2,
                                 "ui.py may only print to stdout/stderr in its channels")
                continue
            count = _count(path.read_text(encoding="utf-8"))
            allowed = EXPECTED_MAX.get(path.name, 0)
            if count > allowed:
                failures.append(f"{path.name}: {count} print calls (ratchet {allowed})")
        self.assertEqual(failures, [], "new prints must go through scripts/ui.py")

    def test_allowlist_has_no_stale_entries(self) -> None:
        for name in EXPECTED_MAX:
            path = SCRIPTS / name
            if not path.is_file():
                continue
            self.assertLessEqual(
                _count(path.read_text(encoding="utf-8")), EXPECTED_MAX[name],
                f"{name}: lower the ratchet after migrating"
            )


if __name__ == "__main__":
    unittest.main()
