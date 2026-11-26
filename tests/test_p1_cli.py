"""Regression tests for the 2026-11 P1 CLI/config fixes.

1. Output-root resolution order must match README (``--root`` -> env ->
   ``config/local.json`` -> repo runs -> home).  It used to put local.json
   before the environment variable.
2. A syntactically valid but wrongly-typed ``config/local.json`` ([1,2,3]) used
   to crash nearly every command with a traceback.
3. ``vr run`` treated a partial source failure as success (rc=0, manifest
   ``completed``), unlike ``vr fetch``.
4. Non-UTF-8 consoles must not crash the CLI (``UnicodeEncodeError``).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import config as config_mod  # noqa: E402
import run as run_mod  # noqa: E402
import util  # noqa: E402


class OutputRootOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.local_path = self.root / "local.json"
        patches = [
            mock.patch.object(config_mod, "LOCAL_PATH", self.local_path),
            mock.patch.object(config_mod, "_project_runs",
                              lambda: self.root / "repo-runs"),
            mock.patch.object(config_mod, "_home_runs",
                              lambda: self.root / "home-runs"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop(config_mod.OUTPUT_ROOT_ENV, None)
        self.addCleanup(lambda: os.environ.pop(config_mod.OUTPUT_ROOT_ENV, None))

    def test_env_wins_over_local_json(self) -> None:
        util.write_json(self.local_path, {"output_root": str(self.root / "from-config")})
        os.environ[config_mod.OUTPUT_ROOT_ENV] = str(self.root / "from-env")
        root, source = config_mod.resolve_output_root()
        self.assertEqual(root, (self.root / "from-env").resolve())
        self.assertTrue(source.startswith("env:"), source)

    def test_local_json_wins_when_env_missing(self) -> None:
        util.write_json(self.local_path, {"output_root": str(self.root / "from-config")})
        root, source = config_mod.resolve_output_root()
        self.assertEqual(root, (self.root / "from-config").resolve())
        self.assertEqual(source, "config/local.json")


class BadLocalConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.local_path = self.root / "local.json"
        for patcher in (
            mock.patch.object(config_mod, "LOCAL_PATH", self.local_path),
            mock.patch.object(config_mod, "_project_runs",
                              lambda: self.root / "repo-runs"),
            mock.patch.object(config_mod, "_home_runs",
                              lambda: self.root / "home-runs"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_list_valued_local_json_is_ignored(self) -> None:
        self.local_path.write_text("[1, 2, 3]", encoding="utf-8")
        config = config_mod.resolve()  # must not raise
        self.assertIsInstance(config, dict)
        self.assertEqual(config["_paths"]["output_root_source"], "home")

    def test_broken_json_is_ignored(self) -> None:
        self.local_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(config_mod.load_local(), {})


class PartialFetchRunTests(unittest.TestCase):
    def test_partial_source_failure_is_not_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "urls.txt").write_text(
                "https://example.org/a\nhttps://example.org/b\n", encoding="utf-8"
            )
            rows = [
                {"source_id": "s1", "url": "https://example.org/a",
                 "snapshot_path": "snapshots/s1.md"},
                {"source_id": "s2", "url": "https://example.org/b",
                 "snapshot_path": ""},
            ]
            # storage._remember() writes config/local.json; never let a test
            # create that file in the repository.
            with mock.patch.object(config_mod, "LOCAL_PATH", root / "local.json"), \
                    mock.patch.object(run_mod.fetch_mod, "fetch_urls", return_value=rows):
                code = run_mod.main([
                    "run", "--slug", "partial-probe", "--urls", str(root / "urls.txt"),
                    "--root", str(root / "out"), "--title", "probe", "--no-ask",
                ])
            self.assertEqual(code, 1, "partial fetch failure must be non-zero")
            manifests = list((root / "out").glob("*/manifest.json"))
            self.assertEqual(len(manifests), 1)
            manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed_with_issues")
            self.assertEqual(manifest["sources_failed"], 1)


class Utf8StdioTests(unittest.TestCase):
    def test_ensure_utf8_stdio_is_safe_and_idempotent(self) -> None:
        util.ensure_utf8_stdio()
        util.ensure_utf8_stdio()
        print("中文输出不会崩")  # would raise UnicodeEncodeError on cp1252


if __name__ == "__main__":
    unittest.main()
