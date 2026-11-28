"""Regression test for the Windows extended-length path prefix in fanout.

``Path.resolve()`` may return ``\\?\C:\...``; comparing it with a plain
``C:\...`` root made the containment check fail randomly (~1/8 runs).
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fanout  # noqa: E402


class ExtendedPathPrefixTests(unittest.TestCase):
    def test_relative_output_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "outputs").mkdir(parents=True)
            resolved = fanout._resolve_output(run_dir, "outputs/task-a.md")
            self.assertEqual(resolved.name, "task-a.md")

    def test_prefixed_resolve_does_not_break_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "outputs").mkdir(parents=True)
            real_resolve = Path.resolve

            def fake_resolve(self, *args, **kwargs):
                resolved = real_resolve(self, *args, **kwargs)
                text = str(resolved)
                if not text.startswith("\\\\?\\"):
                    text = "\\\\?\\" + text
                return Path(text)

            with mock.patch.object(Path, "resolve", fake_resolve):
                # The previous code raised SystemExit("output escapes run dir").
                resolved = fanout._resolve_output(run_dir, "outputs/task-b.md")
            self.assertEqual(resolved.name, "task-b.md")
            self.assertFalse(str(resolved).startswith("\\\\?\\"), resolved)

    def test_traversal_still_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            with self.assertRaises(SystemExit):
                fanout._resolve_output(run_dir, "../escape.md")


if __name__ == "__main__":
    unittest.main()
