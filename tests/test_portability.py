"""Portability and packaging regression tests.

Everything that writes goes through ``tempfile.TemporaryDirectory`` and every
environment variable touched is restored via ``addCleanup`` so the real user
profile / install directory is never modified.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # tomllib is 3.11+; pyproject declares >=3.10 so stay importable there.
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10
    tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import config as config_mod  # noqa: E402
import storage  # noqa: E402
import util  # noqa: E402
import workspace  # noqa: E402
from scripts import cli  # noqa: E402


class _EnvMixin(unittest.TestCase):
    def set_env(self, key: str, value: str) -> None:
        old = os.environ.get(key)
        if old is None:
            self.addCleanup(os.environ.pop, key, None)
        else:
            self.addCleanup(os.environ.__setitem__, key, old)
        os.environ[key] = value


class FindRunTests(_EnvMixin):
    def test_find_run_by_path_root_prefix_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "output-root"
            run_dir = workspace.create_run(root, "portable", {"host": "cli"})
            run_id = run_dir.name

            # 1. run_arg as an existing path.
            self.assertEqual(workspace.find_run(str(run_dir)), run_dir.resolve())
            # 2. explicit root argument (the original defect: only PROJECT_ROOT/runs
            #    was searched, so this always raised SystemExit).
            self.assertEqual(workspace.find_run(run_id, root=root), run_dir.resolve())
            # run-id prefix matching.
            self.assertEqual(workspace.find_run(run_id[:15], root=root), run_dir.resolve())
            # 3. VERIRESEARCH_OUTPUT_ROOT.
            self.set_env("VERIRESEARCH_OUTPUT_ROOT", str(root))
            self.assertEqual(workspace.find_run(run_id), run_dir.resolve())

    def test_find_run_missing_lists_attempted_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty-root"
            with self.assertRaises(SystemExit) as ctx:
                workspace.find_run("portability-no-such-run", root=root)
            message = str(ctx.exception)
            self.assertIn("run not found", message)
            self.assertIn(str(root.resolve()), message)
            # PROJECT_ROOT/runs is the final fallback and must be reported too.
            self.assertIn(str(ROOT / "runs"), message)


class CreateRunTests(_EnvMixin):
    def test_create_run_concurrent_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                dirs = list(pool.map(
                    lambda _: workspace.create_run(root, "race", {"host": "cli"}),
                    range(8),
                ))
            run_ids = [d.name for d in dirs]
            self.assertEqual(len(run_ids), 8)
            self.assertEqual(len(set(run_ids)), 8, f"duplicate run ids: {run_ids}")
            self.assertEqual(len([p for p in root.iterdir() if p.is_dir()]), 8)
            for run_dir in dirs:
                self.assertTrue((run_dir / "manifest.json").is_file())

    def test_create_run_manifest_records_actual_output_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "actual-root"
            stale = str(Path(tmp) / "stale-configured-root")
            run_dir = workspace.create_run(root, "manifest", {"host": "cli", "output_root": stale})
            manifest = json.loads(
                (run_dir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["config"]["output_root"], str(root.resolve()))
            self.assertNotEqual(manifest["config"]["output_root"], stale)


class StorageTests(_EnvMixin):
    def test_readonly_local_config_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen = Path(tmp) / "chosen-root"
            captured = io.StringIO()
            with mock.patch.object(
                config_mod,
                "atomic_write_json",
                side_effect=PermissionError("read-only install"),
            ), contextlib.redirect_stderr(captured):
                root = storage.resolve_output_root(cli_root=chosen, ask=False)
            self.assertEqual(root, chosen.resolve())
            stderr = captured.getvalue()
            self.assertIn("[storage]", stderr)
            self.assertIn("config/local.json", stderr)

    def test_non_tty_always_announces_output_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            default = Path(tmp) / "default-root"
            captured = io.StringIO()
            with mock.patch.object(storage, "_is_interactive", return_value=False), \
                    mock.patch.object(storage, "_remember", lambda root: None), \
                    contextlib.redirect_stderr(captured):
                root = storage.resolve_output_root(cfg={"output_root": str(default)}, ask=True)
            self.assertEqual(root, default.resolve())
            self.assertIn(str(default.resolve()), captured.getvalue())

    def test_tty_eof_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            default = Path(tmp) / "default-root"
            captured = io.StringIO()
            with mock.patch.object(storage, "_is_interactive", return_value=True), \
                    mock.patch.object(storage, "_remember", lambda root: None), \
                    mock.patch("builtins.input", side_effect=EOFError), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(captured):
                root = storage.resolve_output_root(cfg={"output_root": str(default)}, ask=True)
            self.assertEqual(root, default.resolve())
            self.assertIn("EOFError", captured.getvalue())
            self.assertIn(str(default.resolve()), captured.getvalue())

    def test_tty_custom_path_eof_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            default = Path(tmp) / "default-root"
            with mock.patch.object(storage, "_is_interactive", return_value=True), \
                    mock.patch.object(storage, "_remember", lambda root: None), \
                    mock.patch("builtins.input", side_effect=["C", EOFError]), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                root = storage.resolve_output_root(cfg={"output_root": str(default)}, ask=True)
            self.assertEqual(root, default.resolve())


class ConfigResolveTests(_EnvMixin):
    def test_output_root_is_never_hardcoded_to_author_machine(self):
        real_default = config_mod.DEFAULT_PATH
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "project"
            (project / "config").mkdir(parents=True)
            shutil.copy2(real_default, project / "config" / "default.json")
            home = base / "home"
            home.mkdir()
            project_config = project / "config" / "default.json"
            project_local = project / "config" / "local.json"

            with mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(config_mod, "PROJECT_ROOT", project), \
                    mock.patch.object(config_mod, "DEFAULT_PATH", project_config), \
                    mock.patch.object(config_mod, "LOCAL_PATH", project_local), \
                    mock.patch.object(Path, "home", return_value=home):
                os.environ.pop("VERIRESEARCH_OUTPUT_ROOT", None)
                cfg = config_mod.resolve()
                self.assertEqual(Path(cfg["output_root"]).resolve(),
                                 (home / "VeriResearch" / "runs").resolve())
                self.assertNotIn("D:/VeriResearch", str(cfg["output_root"]))
                self.assertNotIn("D:\\VeriResearch", str(cfg["output_root"]))
                self.assertEqual(cfg["_paths"]["output_root"], str(cfg["output_root"]))
                self.assertEqual(cfg["_paths"]["output_root_source"], "home")
                self.assertEqual(cfg["_paths"]["local_config"], str(project_local))

                env_root = base / "from-env"
                os.environ["VERIRESEARCH_OUTPUT_ROOT"] = str(env_root)
                cfg_env = config_mod.resolve()
                self.assertEqual(Path(cfg_env["output_root"]), env_root.resolve())

    def test_atomic_write_keeps_previous_file_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "local.json"
            target.write_text('{"old": true}', encoding="utf-8")
            with mock.patch.object(
                util, "write_json", side_effect=PermissionError("denied")
            ):
                with self.assertRaises(PermissionError):
                    config_mod.atomic_write_json(target, {"new": True})
            self.assertEqual(target.read_text(encoding="utf-8"), '{"old": true}')
            self.assertEqual([p.name for p in Path(tmp).iterdir()], [target.name])


class PackagingTests(unittest.TestCase):
    @unittest.skipIf(tomllib is None, "tomllib requires Python 3.11+")
    def test_pyproject_declares_console_scripts(self):
        pyproject = ROOT / "pyproject.toml"
        self.assertTrue(pyproject.is_file())
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["name"], "veriresearch")
        # Version must not drift: the CLI reads pyproject, and SKILL.md must match.
        root = Path(__file__).resolve().parents[1]
        import cli  # noqa: E402
        self.assertEqual(cli.VERSION, project["version"])
        skill = (root / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"version: {project['version']}", skill)
        self.assertEqual(project["requires-python"], ">=3.10")
        self.assertEqual(project["dependencies"], [])
        self.assertIn("vr", project["scripts"])
        self.assertIn("stealth", project["optional-dependencies"])
        self.assertIn("scrapling>=0.2", project["optional-dependencies"]["stealth"])
        self.assertEqual(data["tool"]["setuptools"]["packages"], ["scripts"])


class CliTests(unittest.TestCase):
    def test_doctor_returns_zero_and_prints_output_root(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["doctor"])
        self.assertEqual(code, 0, f"doctor failed: {stderr.getvalue()}")
        text = stdout.getvalue()
        self.assertIn("output_root", text)
        self.assertIn("project_root", text)
        self.assertIn("host:", text)
        self.assertIn("output_root_writable", text)

    def test_unknown_subcommand_returns_two(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["definitely-not-a-command"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
