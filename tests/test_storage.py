from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import storage  # noqa: E402


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.remember = mock.patch.object(storage, "_remember", lambda root: None)
        self.remember.start()

    def tearDown(self):
        self.remember.stop()

    def test_cli_root_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.resolve_output_root(cli_root=tmp, ask=False)
            self.assertEqual(root, Path(tmp).resolve())

    def test_env_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"VERIRESEARCH_OUTPUT_ROOT": tmp}):
                root = storage.resolve_output_root(cfg={"output_root": "C:/other"}, ask=False)
                self.assertEqual(root, Path(tmp).resolve())

    def test_config_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("VERIRESEARCH_OUTPUT_ROOT", None)
                root = storage.resolve_output_root(cfg={"output_root": tmp}, ask=False)
                self.assertEqual(root, Path(tmp).resolve())

    def test_prompt_default_a(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sys.stdin, "isatty", return_value=True):
                with mock.patch("builtins.input", return_value=""):
                    with contextlib.redirect_stdout(io.StringIO()):
                        root = storage.resolve_output_root(cfg={"output_root": tmp}, ask=True)
                    self.assertEqual(root, Path(tmp).resolve())


if __name__ == "__main__":
    unittest.main()
