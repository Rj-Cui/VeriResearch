"""Round-3 regression tests: CLI ``--root`` / output-root chain / ``find_run``
validation / dead config keys / packaged defaults / ``build_hosts`` drift.

Each class maps to one defect from the 2026-11 audit's CLI-config findings:

* ``--root`` existed only on init/audit/run, so ``vr status --run ... --root``
  was argparse rc=2 (F3);
* ``config/local.json`` ``storage.last_root`` was written but never used as a
  default, and the documented order (``--root`` → env → local → repo runs →
  last_root → home) was not what the code did (F3);
* ``find_run`` accepted any file/folder and silently picked the first root with
  a prefix match (F10);
* ``fetch.retries`` / ``fetch.per_domain`` / top-level ``max_parallel`` were
  never read (CLI defaults silently won) and ``verification.level`` was never
  honoured (F14 in findings-fetch-net / P3-5);
* a non-editable install lost ``config/default.json``, so ``load_defaults()``
  returned ``{}`` (and ``vr --version`` printed ``0.0.0``) (F6/F13);
* ``build_hosts`` had no drift check, and its output carried the build
  machine's absolute path + platform newlines (F7).

No network, no LLM, no writes outside temp dirs: every test patches
``config.LOCAL_PATH`` / ``_project_runs`` / ``_home_runs`` and builds host
packages in a throw-away copy of the repository.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_hosts  # noqa: E402
import cli  # noqa: E402
import config as config_mod  # noqa: E402
import run as run_mod  # noqa: E402
import util  # noqa: E402
import workspace  # noqa: E402


def read_json(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def make_manifest_run(parent: Path, run_id: str) -> Path:
    """Create a run directory with a manifest (the normal shape)."""
    run_dir = parent / run_id
    for sub in ("snapshots", "claims", "outputs"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    util.write_json(run_dir / "manifest.json", {"run_id": run_id})
    return run_dir


def make_audit_run(run_dir: Path, snapshot: str) -> Path:
    """Create an offline run with one hash-anchored snapshot (for audit)."""
    for sub in ("snapshots", "claims", "outputs"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    data = snapshot.encode("utf-8")
    (run_dir / "snapshots" / "s1.md").write_bytes(data)
    rows = [{
        "source_id": "s1",
        "url": "https://example.test/a",
        "final_url": "https://example.test/a",
        "fetched_at": util.now_iso(),
        "status": 200,
        "status_source": "http",
        "content_hash": util.sha256_bytes(data),
        "snapshot_path": "snapshots/s1.md",
        "title": "测试来源",
        "publisher": "r3",
        "published_at": util.now_iso(),
        "method": "r3",
    }]
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": run_dir.name,
            "status": "running",
            "snapshot_hashes": {"s1": rows[0]["content_hash"]},
        },
    )
    return run_dir


class _TempConfigTest(unittest.TestCase):
    """Temp workspace with an isolated config/local.json (never the repo one)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vr-r3-cli-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.local_path = self.root / "local.json"
        for patcher in (
            mock.patch.object(config_mod, "LOCAL_PATH", self.local_path),
            mock.patch.object(config_mod, "_project_runs", lambda: self.root / "repo-runs"),
            mock.patch.object(config_mod, "_home_runs", lambda: self.root / "home-runs"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop(config_mod.OUTPUT_ROOT_ENV, None)
        self.addCleanup(lambda: os.environ.pop(config_mod.OUTPUT_ROOT_ENV, None))

    def write_local(self, data: dict) -> None:
        util.write_json(self.local_path, data)


# ---------------------------------------------------------------------------
# 1. --root is shared by every run subcommand (argparse parent parser)
# ---------------------------------------------------------------------------

class RootOptionTests(_TempConfigTest):
    REQUIRED_ARGS = {
        "init": ["--slug", "s"],
        "discover": ["--run", "r", "--manual", "u"],
        "fetch": ["--run", "r", "--url", "https://example.org/"],
        "verify": ["--run", "r"],
        "report": ["--run", "r", "--title", "t"],
        "status": ["--run", "r"],
        "audit": ["--report", "r.md"],
        "run": ["--urls", "u.txt"],
    }

    def _parse(self, *argv):
        return run_mod.build_parser().parse_args(list(argv))

    def test_root_is_accepted_by_every_run_subcommand(self) -> None:
        for command, required in self.REQUIRED_ARGS.items():
            with self.subTest(command=command):
                args = self._parse(command, *required, "--root", str(self.root / "x"))
                self.assertEqual(args.root, str(self.root / "x"))

    def test_root_option_has_help_text(self) -> None:
        parser = run_mod.build_parser()
        subparsers = next(
            action for action in parser._actions if action.__class__.__name__ == "_SubParsersAction"
        )
        for command, sub in subparsers.choices.items():
            with self.subTest(command=command):
                root_action = [a for a in sub._actions if "--root" in a.option_strings]
                self.assertEqual(len(root_action), 1, f"{command} 没有 --root")
                self.assertTrue(root_action[0].help, f"{command} 的 --root 没有 help")

    def test_old_usage_without_root_still_parses(self) -> None:
        args = self._parse("init", "--slug", "s", "--project", "p", "--brief", "b", "--no-ask")
        self.assertIsNone(args.root)

    def test_status_finds_run_under_root(self) -> None:
        out_root = self.root / "output"
        run_dir = workspace.create_run(out_root, "root-probe", {"host": "cli"})
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = run_mod.main(
                ["status", "--run", run_dir.name, "--root", str(out_root)]
            )
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(Path(payload["run"]), run_dir.resolve())

    def test_fetch_uses_root_to_find_run(self) -> None:
        out_root = self.root / "output"
        run_dir = workspace.create_run(out_root, "fetch-probe", {"host": "cli"})
        rows = [{
            "source_id": "s1", "url": "https://example.org/a",
            "snapshot_path": "snapshots/s1.md",
        }]
        with mock.patch.object(run_mod.fetch_mod, "fetch_urls", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            code = run_mod.main([
                "fetch", "--run", run_dir.name, "--url", "https://example.org/a",
                "--root", str(out_root),
            ])
        self.assertEqual(code, 0)
        self.assertTrue((run_dir / "snapshots").is_dir())

    def test_discover_uses_root_to_find_run(self) -> None:
        out_root = self.root / "output"
        run_dir = workspace.create_run(out_root, "discover-probe", {"host": "cli"})
        rows = [{"title": "", "url": "https://example.org/a"}]
        with mock.patch.object(run_mod.discover_mod, "manual_urls", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            code = run_mod.main([
                "discover", "--run", run_dir.name, "--manual", "https://example.org/a",
                "--root", str(out_root),
            ])
        self.assertEqual(code, 0)
        self.assertTrue((run_dir / "urls.json").is_file())

    def test_verify_and_report_use_root_to_find_run(self) -> None:
        out_root = self.root / "output"
        run_dir = workspace.create_run(out_root, "verify-probe", {"host": "cli"})
        summary = {"counts": {"supported": 0}, "failed": 0, "unsafe": 0, "coverage": {}}

        def fake_render(run_path, title, narrative):
            out = Path(run_path) / "outputs" / "report.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("# report\n", encoding="utf-8")
            return out

        with mock.patch.object(run_mod.verify_mod, "verify_all", return_value=summary), \
                mock.patch.object(run_mod.report_mod, "render", side_effect=fake_render), \
                contextlib.redirect_stdout(io.StringIO()):
            verify_code = run_mod.main(["verify", "--run", run_dir.name, "--root", str(out_root)])
            report_code = run_mod.main([
                "report", "--run", run_dir.name, "--title", "t", "--root", str(out_root),
            ])
        self.assertEqual(verify_code, 0)
        self.assertEqual(report_code, 0)

    def test_init_and_run_write_under_root(self) -> None:
        out_root = self.root / "written"
        with contextlib.redirect_stdout(io.StringIO()):
            init_code = run_mod.main(
                ["init", "--slug", "init-probe", "--root", str(out_root), "--no-ask"]
            )
        self.assertEqual(init_code, 0)
        self.assertEqual(len(list(out_root.glob("*/manifest.json"))), 1)

        urls = self.root / "urls.txt"
        urls.write_text("https://example.org/a\n", encoding="utf-8")
        rows = [{
            "source_id": "s1", "url": "https://example.org/a",
            "snapshot_path": "snapshots/s1.md",
        }]

        def fake_render(run_path, title, narrative):
            out = Path(run_path) / "outputs" / "report.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("# report\n", encoding="utf-8")
            return out

        with mock.patch.object(run_mod.fetch_mod, "fetch_urls", return_value=rows), \
                mock.patch.object(run_mod.report_mod, "render", side_effect=fake_render), \
                contextlib.redirect_stdout(io.StringIO()):
            run_code = run_mod.main([
                "run", "--slug", "run-probe", "--urls", str(urls),
                "--root", str(out_root), "--no-ask", "--title", "t",
            ])
        self.assertEqual(run_code, 0)
        self.assertEqual(len(list(out_root.glob("*run-probe*/manifest.json"))), 1)


# ---------------------------------------------------------------------------
# 2. Output-root chain: --root -> env -> local -> repo runs -> last_root -> home
# ---------------------------------------------------------------------------

class OutputRootChainTests(_TempConfigTest):
    def test_cli_root_wins_over_everything(self) -> None:
        (self.root / "repo-runs").mkdir()
        self.write_local({"output_root": str(self.root / "from-local")})
        os.environ[config_mod.OUTPUT_ROOT_ENV] = str(self.root / "from-env")
        out, source = config_mod.resolve_output_root(cli_root=self.root / "from-cli")
        self.assertEqual(out, (self.root / "from-cli").resolve())
        self.assertEqual(source, config_mod.SOURCE_CLI)

    def test_env_wins_over_local_config(self) -> None:
        self.write_local({"output_root": str(self.root / "from-local")})
        os.environ[config_mod.OUTPUT_ROOT_ENV] = str(self.root / "from-env")
        out, source = config_mod.resolve_output_root()
        self.assertEqual(out, (self.root / "from-env").resolve())
        self.assertEqual(source, config_mod.SOURCE_ENV)

    def test_local_config_wins_over_repo_runs(self) -> None:
        (self.root / "repo-runs").mkdir()
        self.write_local({"output_root": str(self.root / "from-local")})
        out, source = config_mod.resolve_output_root()
        self.assertEqual(out, (self.root / "from-local").resolve())
        self.assertEqual(source, config_mod.SOURCE_LOCAL)

    def test_repo_runs_wins_over_last_root(self) -> None:
        (self.root / "repo-runs").mkdir()
        self.write_local({"storage": {"last_root": str(self.root / "remembered")}})
        out, source = config_mod.resolve_output_root()
        self.assertEqual(out, (self.root / "repo-runs").resolve())
        self.assertEqual(source, config_mod.SOURCE_PROJECT_RUNS)

    def test_last_root_is_used_when_repo_runs_missing(self) -> None:
        # The reported defect: last_root was written but never read as a default.
        self.write_local({"storage": {"last_root": str(self.root / "remembered")}})
        out, source = config_mod.resolve_output_root()
        self.assertEqual(out, (self.root / "remembered").resolve())
        self.assertEqual(source, config_mod.SOURCE_LAST_ROOT)
        resolved = config_mod.resolve()
        self.assertEqual(Path(resolved["output_root"]), (self.root / "remembered").resolve())
        self.assertEqual(resolved["_paths"]["output_root_source"], config_mod.SOURCE_LAST_ROOT)

    def test_home_is_the_final_fallback(self) -> None:
        self.write_local({"storage": {"last_root": ""}})
        out, source = config_mod.resolve_output_root()
        self.assertEqual(out, (self.root / "home-runs").resolve())
        self.assertEqual(source, config_mod.SOURCE_HOME)

    def test_doctor_prints_effective_source_and_last_root(self) -> None:
        remembered = self.root / "remembered"
        remembered.mkdir()
        self.write_local({"storage": {"last_root": str(remembered)}})
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["doctor"])
        self.assertEqual(code, 0, stderr.getvalue())
        text = stdout.getvalue()
        self.assertIn(f"output_root_source: {config_mod.SOURCE_LAST_ROOT}", text)
        self.assertIn(f"last_root: {remembered}", text)

    def test_init_remembered_root_is_found_by_status_without_root(self) -> None:
        # The real user flow: `vr init --root X` remembers X, then `vr status
        # --run <id>` (no --root, repo runs/ missing) must find it via last_root.
        out_root = self.root / "chosen"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                run_mod.main(["init", "--slug", "remembered", "--root", str(out_root), "--no-ask"]),
                0,
            )
        run_dir = next(out_root.glob("*/manifest.json")).parent
        self.assertEqual(read_json(self.local_path)["storage"]["last_root"], str(out_root.resolve()))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = run_mod.main(["status", "--run", run_dir.name])
        self.assertEqual(code, 0)
        self.assertEqual(Path(json.loads(stdout.getvalue())["run"]), run_dir.resolve())


# ---------------------------------------------------------------------------
# 3. find_run validates what it returns
# ---------------------------------------------------------------------------

class FindRunValidationTests(_TempConfigTest):
    def _assert_lookup_exit(self, code: int, fn) -> str:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code, stderr.getvalue())
        return stderr.getvalue()

    def test_file_path_is_rejected_with_exit_2(self) -> None:
        note = self.root / "not-a-run.txt"
        note.write_text("hello", encoding="utf-8")
        message = self._assert_lookup_exit(2, lambda: workspace.find_run(str(note)))
        self.assertIn("not a run directory", message)
        self.assertIn("文件", message)

    def test_plain_directory_is_rejected_with_exit_2(self) -> None:
        plain = self.root / "plain-dir"
        plain.mkdir()
        (plain / "notes.txt").write_text("hi", encoding="utf-8")
        message = self._assert_lookup_exit(2, lambda: workspace.find_run(str(plain)))
        self.assertIn("not a run directory", message)
        self.assertIn("manifest.json", message)

    def test_claims_only_run_is_accepted(self) -> None:
        run_dir = self.root / "claims-only"
        (run_dir / "claims").mkdir(parents=True)
        self.assertEqual(workspace.find_run(str(run_dir)), run_dir.resolve())

    def test_created_run_is_accepted_by_id_and_prefix(self) -> None:
        out_root = self.root / "out"
        run_dir = workspace.create_run(out_root, "accepted", {"host": "cli"})
        self.assertEqual(workspace.find_run(str(run_dir)), run_dir.resolve())
        self.assertEqual(workspace.find_run(run_dir.name, root=out_root), run_dir.resolve())
        self.assertEqual(workspace.find_run(run_dir.name[:12], root=out_root), run_dir.resolve())

    def test_ambiguous_prefix_across_roots_is_an_error(self) -> None:
        root_a = self.root / "root-a"
        root_b = self.root / "root-b"
        make_manifest_run(root_a, "dup-run-aaa")
        make_manifest_run(root_b, "dup-run-bbb")
        os.environ[config_mod.OUTPUT_ROOT_ENV] = str(root_b)
        message = self._assert_lookup_exit(
            2, lambda: workspace.find_run("dup-run", root=root_a)
        )
        self.assertIn("multiple runs match", message)
        self.assertIn(str(root_a.resolve()), message)
        self.assertIn(str(root_b.resolve()), message)

    def test_unique_prefix_across_roots_still_resolves(self) -> None:
        root_a = self.root / "root-a"
        root_b = self.root / "root-b"
        target = make_manifest_run(root_a, "unique-run")
        os.environ[config_mod.OUTPUT_ROOT_ENV] = str(root_b)
        self.assertEqual(workspace.find_run("unique-run", root=root_a), target.resolve())

    def test_unknown_run_id_keeps_readable_not_found(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
            workspace.find_run("definitely-no-such-run", root=self.root / "empty")
        # Not-found keeps the historical one-message SystemExit (exit code 1).
        self.assertIsInstance(ctx.exception.code, str)
        self.assertIn("run not found", str(ctx.exception))
        self.assertIn("tried these locations", str(ctx.exception))

    def test_vr_fetch_with_bad_run_returns_2(self) -> None:
        note = self.root / "report.md"
        note.write_text("# hi\n", encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["fetch", "--run", str(note), "--url", "https://example.org/"])
        self.assertEqual(code, 2)
        self.assertIn("not a run directory", stderr.getvalue())


# ---------------------------------------------------------------------------
# 4. Config keys are wired or declared reserved
# ---------------------------------------------------------------------------

def _v1_config() -> dict:
    return config_mod.deep_merge(
        config_mod.DEFAULT_CONFIG, {"verification": {"level": "V1"}}
    )


class ConfigWiringTests(_TempConfigTest):
    def test_fetch_knobs_default_from_config(self) -> None:
        args = run_mod.build_parser().parse_args(["fetch", "--run", "r", "--url", "u"])
        options = run_mod._fetch_options(
            args, {"max_parallel": 7, "fetch": {"per_domain": 3, "retries": 2}}
        )
        self.assertEqual(options, {"max_parallel": 7, "per_domain": 3, "retries": 2})

    def test_cli_flags_override_config(self) -> None:
        args = run_mod.build_parser().parse_args([
            "fetch", "--run", "r", "--url", "u",
            "--max-parallel", "9", "--per-domain", "4", "--retries", "0",
        ])
        options = run_mod._fetch_options(
            args, {"max_parallel": 7, "fetch": {"per_domain": 3, "retries": 2}}
        )
        self.assertEqual(options, {"max_parallel": 9, "per_domain": 4, "retries": 0})

    def test_bad_or_missing_config_values_fall_back(self) -> None:
        args = run_mod.build_parser().parse_args(["fetch", "--run", "r", "--url", "u"])
        options = run_mod._fetch_options(
            args, {"max_parallel": "nope", "fetch": {"per_domain": None, "retries": "x"}}
        )
        self.assertEqual(options, {"max_parallel": 4, "per_domain": 2, "retries": 1})
        defaults = config_mod.load_defaults()
        self.assertEqual(
            run_mod._fetch_options(args, defaults),
            {"max_parallel": 4, "per_domain": 2, "retries": 1},
        )

    def test_run_subcommand_reads_the_same_config_defaults(self) -> None:
        args = run_mod.build_parser().parse_args(["run", "--urls", "u.txt"])
        options = run_mod._fetch_options(
            args, {"max_parallel": 6, "fetch": {"per_domain": 5, "retries": 3}}
        )
        self.assertEqual(options, {"max_parallel": 6, "per_domain": 5, "retries": 3})

    def test_cmd_fetch_passes_config_defaults_to_fetch_urls(self) -> None:
        out_root = self.root / "out"
        run_dir = workspace.create_run(out_root, "cfg-probe", {"host": "cli"})
        cfg = {"max_parallel": 7, "fetch": {"per_domain": 3, "retries": 2}}
        captured: dict = {}

        def fake_fetch(run_path, rows, config, **kwargs):
            captured.update(kwargs)
            return [{"source_id": "s1", "url": rows[0]["url"], "snapshot_path": "snapshots/s1.md"}]

        with mock.patch.object(config_mod, "resolve", lambda *a, **k: cfg), \
                mock.patch.object(run_mod.fetch_mod, "fetch_urls", fake_fetch), \
                contextlib.redirect_stdout(io.StringIO()):
            code = run_mod.main(["fetch", "--run", str(run_dir), "--url", "https://example.org/a"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["max_parallel"], 7)
        self.assertEqual(captured["per_domain"], 3)
        self.assertEqual(captured["retries"], 2)

    def test_verification_level_normalisation(self) -> None:
        self.assertEqual(config_mod.verification_level({"verification": {"level": "v1"}}), "V1")
        self.assertEqual(config_mod.verification_level({"verification": {"level": "V2"}}), "V2")
        self.assertEqual(config_mod.verification_level({}), "V3")
        self.assertEqual(config_mod.verification_level({"verification": {"level": "bogus"}}), "V3")
        self.assertTrue(config_mod.llm_pass_allowed({"verification": {"level": "V2"}}))
        self.assertFalse(config_mod.llm_pass_allowed({"verification": {"level": "V1"}}))

    def test_v1_forces_llm_none_in_run_py_audit(self) -> None:
        import audit as audit_mod

        captured: dict = {}

        def fake_audit(args):
            captured["llm_mode"] = getattr(args, "llm_mode", None)
            captured["root"] = getattr(args, "root", None)
            return 0

        stderr = io.StringIO()
        with mock.patch.object(config_mod, "resolve", lambda *a, **k: _v1_config()), \
                mock.patch.object(audit_mod, "run_audit_command", fake_audit), \
                contextlib.redirect_stderr(stderr):
            code = run_mod.main(["audit", "--report", "x.md", "--llm", "command", "--root", "R"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["llm_mode"], "none")
        self.assertEqual(captured["root"], "R")
        self.assertIn("V1", stderr.getvalue())

    def test_v2_v3_keep_auto_in_run_py_audit(self) -> None:
        import audit as audit_mod

        captured: dict = {}

        def fake_audit(args):
            captured["llm_mode"] = getattr(args, "llm_mode", None)
            return 0

        cfg = config_mod.deep_merge(config_mod.DEFAULT_CONFIG, {})
        with mock.patch.object(config_mod, "resolve", lambda *a, **k: cfg), \
                mock.patch.object(audit_mod, "run_audit_command", fake_audit), \
                contextlib.redirect_stderr(io.StringIO()):
            code = run_mod.main(["audit", "--report", "x.md"])
        self.assertEqual(code, 0)
        self.assertEqual(config_mod.verification_level(cfg), "V3")
        self.assertEqual(captured["llm_mode"], "auto")

    def test_vr_audit_dispatch_applies_the_v1_gate(self) -> None:
        captured: dict = {}

        def fake_module_main(module_name, argv):
            captured["module"] = module_name
            captured["argv"] = list(argv)
            return 0

        stderr = io.StringIO()
        with mock.patch.object(config_mod, "resolve", lambda *a, **k: _v1_config()), \
                mock.patch.object(cli, "_module_main", fake_module_main), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(["audit", "--report", "r.md", "--llm", "command"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["module"], "audit")
        self.assertEqual(captured["argv"], ["--report", "r.md", "--llm", "none"])
        self.assertIn("V1", stderr.getvalue())

    def test_vr_audit_keeps_explicit_llm_on_v3(self) -> None:
        captured: dict = {}

        def fake_module_main(module_name, argv):
            captured["argv"] = list(argv)
            return 0

        with mock.patch.object(config_mod, "resolve", lambda *a, **k: config_mod.DEFAULT_CONFIG), \
                mock.patch.object(cli, "_module_main", fake_module_main), \
                contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["audit", "--report", "r.md", "--llm", "command"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["argv"], ["--report", "r.md", "--llm", "command"])

    def test_reserved_keys_are_declared_and_honest(self) -> None:
        defaults = config_mod.load_defaults()
        reserved = defaults.get("_reserved")
        self.assertIsInstance(reserved, list)
        self.assertTrue(defaults.get("_reserved_note"))
        required = {
            "language", "source_policy", "max_sources",
            "verification.independent", "fetch.save_html", "skills", "budgets",
        }
        self.assertEqual(required - set(reserved), set())
        wired = {"fetch.retries", "fetch.per_domain", "max_parallel", "verification.level"}
        self.assertEqual(wired & set(reserved), set(), "已接线的键不能列进 _reserved")
        for dotted in reserved:
            node = defaults
            for part in dotted.split("."):
                self.assertIn(part, node, f"_reserved 键 {dotted} 在默认配置里不存在")
                node = node[part]


# ---------------------------------------------------------------------------
# 4b. verification.level=V1 really skips the LLM pass (behaviour, not just argv)
# ---------------------------------------------------------------------------

class VerificationLevelBehaviourTests(_TempConfigTest):
    SNAPSHOT = "2024年公司实现营业收入12.35亿元，同比增长8.2%。"
    REPORT = "# 简报\n\n2024年公司营业收入12.35亿元。\n"

    def _audit(self, cfg: dict) -> tuple[int, Path]:
        self._counter = getattr(self, "_counter", 0) + 1
        run_dir = make_audit_run(self.root / f"audit-run-{self._counter}", self.SNAPSHOT)
        report = self.root / f"report-{self._counter}.md"
        report.write_text(self.REPORT, encoding="utf-8")
        with mock.patch.object(config_mod, "resolve", lambda *a, **k: cfg), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = run_mod.main([
                "audit", "--report", str(report),
                "--run", str(run_dir), "--no-fetch",
            ])
        return code, run_dir

    def test_v1_skips_the_host_verification_pack(self) -> None:
        cfg = config_mod.deep_merge(config_mod.DEFAULT_CONFIG, {"verification": {"level": "V1"}})
        code, run_dir = self._audit(cfg)
        self.assertEqual(code, 0)
        self.assertFalse(
            (run_dir / "llm-verification" / "host" / "pack.md").exists(),
            "V1 仍然生成了宿主复核包（LLM 复核未被跳过）",
        )
        audit = read_json(run_dir / "outputs" / "audit.json")
        self.assertFalse((audit.get("llm") or {}).get("ran"), audit.get("llm"))

    def test_v3_still_prepares_the_host_pack(self) -> None:
        cfg = config_mod.deep_merge(config_mod.DEFAULT_CONFIG, {})
        code, run_dir = self._audit(cfg)
        self.assertEqual(code, 0)
        self.assertTrue(
            (run_dir / "llm-verification" / "host" / "pack.md").exists(),
            "V3 应保持现状（生成宿主复核包）",
        )


# ---------------------------------------------------------------------------
# 5. Non-editable install keeps defaults / version
# ---------------------------------------------------------------------------

class PackagedDefaultsTests(_TempConfigTest):
    def test_embedded_default_config_matches_shipped_json(self) -> None:
        file_data = util.read_json(config_mod.DEFAULT_PATH, default={})
        self.assertTrue(file_data, "config/default.json 读取失败")
        self.assertEqual(file_data, config_mod.DEFAULT_CONFIG)

    def test_load_defaults_falls_back_to_embedded_constant(self) -> None:
        with mock.patch.object(config_mod, "DEFAULT_PATH", self.root / "missing.json"), \
                mock.patch.object(sys, "prefix", str(self.root / "prefix")), \
                mock.patch.object(sys, "base_prefix", str(self.root / "base-prefix")):
            data = config_mod.load_defaults()
        self.assertEqual(data, config_mod.DEFAULT_CONFIG)
        self.assertIsNot(data, config_mod.DEFAULT_CONFIG, "fallback 必须是副本")
        data["verification"]["level"] = "V1"
        self.assertEqual(config_mod.verification_level(config_mod.DEFAULT_CONFIG), "V3")

    def test_corrupt_default_file_falls_back(self) -> None:
        broken = self.root / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with mock.patch.object(config_mod, "DEFAULT_PATH", broken), \
                mock.patch.object(sys, "prefix", str(self.root / "prefix")), \
                mock.patch.object(sys, "base_prefix", str(self.root / "base-prefix")), \
                contextlib.redirect_stderr(io.StringIO()):
            data = config_mod.load_defaults()
        self.assertEqual(data, config_mod.DEFAULT_CONFIG)

    def test_installed_data_file_is_found_without_the_source_checkout(self) -> None:
        prefix = self.root / "venv"
        target = prefix / "share" / "veriresearch" / "config" / "default.json"
        target.parent.mkdir(parents=True)
        util.write_json(target, {"verification": {"level": "V2"}})
        with mock.patch.object(config_mod, "DEFAULT_PATH", self.root / "missing.json"), \
                mock.patch.object(sys, "prefix", str(prefix)), \
                mock.patch.object(sys, "base_prefix", str(self.root / "base-prefix")):
            self.assertEqual(config_mod._default_config_path(), target)
            self.assertEqual(config_mod.verification_level(config_mod.load_defaults()), "V2")

    def test_pyproject_ships_config_and_schemas_as_data(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        try:
            try:
                import tomllib
            except ImportError:  # pragma: no cover - py3.10
                self.skipTest("tomllib requires Python 3.11+")
            data = tomllib.loads(text)
            data_files = data["tool"]["setuptools"]["data-files"]
        except ImportError:  # Python 3.10
            self.assertIn('"share/veriresearch/config"', text)
            self.assertIn('"share/veriresearch/schemas"', text)
            return
        self.assertIn("share/veriresearch/config", data_files)
        self.assertIn("share/veriresearch/schemas", data_files)
        for patterns in data_files.values():
            for pattern in patterns:
                self.assertTrue(list(ROOT.glob(pattern)), f"data-files 指向不存在的文件: {pattern}")

    def test_setuptools_expands_data_files(self) -> None:
        try:
            from setuptools import Distribution
            from setuptools.config.pyprojecttoml import apply_configuration
        except ImportError:  # pragma: no cover - setuptools is not a runtime dep
            self.skipTest("setuptools 不可用")
        import warnings

        dist = Distribution()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            apply_configuration(dist, str(ROOT / "pyproject.toml"))
        flat = [str(path).replace("\\", "/") for _target, paths in dist.data_files for path in paths]
        self.assertTrue(any(item.endswith("config/default.json") for item in flat), flat)
        self.assertTrue(any("schemas/" in item and item.endswith(".json") for item in flat), flat)

    def test_versions_are_consistent(self) -> None:
        pyproject_version = re.search(
            r'(?m)^\s*version\s*=\s*"([^"]+)"',
            (ROOT / "pyproject.toml").read_text(encoding="utf-8"),
        ).group(1)
        skill_version = re.search(
            r"(?m)^version:\s*([0-9]+\.[0-9]+\.[0-9]+)",
            (ROOT / "SKILL.md").read_text(encoding="utf-8"),
        ).group(1)
        # Single source of truth: pyproject must win everywhere and keep moving
        # forward.  Assert consistency + a version floor instead of freezing the
        # exact patch number in a test (bumping the release broke this before).
        self.assertEqual(skill_version, pyproject_version)
        self.assertEqual(build_hosts.VERSION, pyproject_version)
        self.assertEqual(cli.VERSION, pyproject_version)
        parts = [int(part) for part in pyproject_version.split(".")]
        self.assertGreaterEqual(tuple(parts), (0, 2, 5), pyproject_version)

    def test_cli_version_falls_back_to_installed_metadata(self) -> None:
        fake_cli = self.root / "site-packages" / "scripts" / "cli.py"
        with mock.patch.object(cli, "__file__", str(fake_cli)), \
                mock.patch("importlib.metadata.version", return_value="9.9.9"):
            self.assertEqual(cli._project_version(), "9.9.9")

    def test_cli_version_placeholder_when_nothing_is_installed(self) -> None:
        fake_cli = self.root / "site-packages" / "scripts" / "cli.py"
        with mock.patch.object(cli, "__file__", str(fake_cli)), \
                mock.patch("importlib.metadata.version", side_effect=Exception("missing")):
            self.assertEqual(cli._project_version(), "0.0.0")


# ---------------------------------------------------------------------------
# 6. build_hosts: deterministic LF output, relative manifest, --check drift
# ---------------------------------------------------------------------------

class BuildHostsTests(unittest.TestCase):
    """Every build runs against a throw-away copy of the repository."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._repo_tmp = tempfile.TemporaryDirectory(prefix="vr-host-repo-")
        cls.repo = Path(cls._repo_tmp.name) / "repo"
        shutil.copytree(
            ROOT, cls.repo,
            ignore=shutil.ignore_patterns(
                "hosts", "runs", "__pycache__", "*.pyc", ".git", "build", "dist",
            ),
        )
        (cls.repo / "hosts").mkdir()
        (cls.repo / "hosts" / "README.md").write_text(
            "manual doc, not build output\n", encoding="utf-8"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._repo_tmp.cleanup()

    def setUp(self) -> None:
        patcher = mock.patch.object(build_hosts, "ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = self.repo / "hosts"

    def _tree(self, root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(Path(root).rglob("*")) if path.is_file()
        }

    def test_build_is_reproducible_and_lf_only(self) -> None:
        first = build_hosts.build(self.repo / "first-build")
        self.assertGreater(first["claude_files"], 20)
        first_tree = self._tree(self.repo / "first-build")
        second = build_hosts.build(self.repo / "second-build")
        second_tree = self._tree(self.repo / "second-build")
        self.assertEqual(first_tree, second_tree, "两次 build 字节不一致")
        for rel, data in first_tree.items():
            path = Path(rel)
            if path.suffix.lower() in build_hosts.TEXT_SUFFIXES or path.name in build_hosts.TEXT_NAMES:
                self.assertNotIn(b"\r\n", data, f"{rel} 含 CRLF")
                self.assertNotIn(b"\r", data.replace(b"\r\n", b""), f"{rel} 含孤立 CR")

    def test_manifest_is_repo_relative_and_not_stamped(self) -> None:
        build_hosts.build(self.out)
        manifest = read_json(self.out / "claude-code" / "HOST-MANIFEST.json")
        self.assertEqual(manifest["source"], ".")
        self.assertNotIn("generated_at", manifest)
        self.assertEqual(manifest["version"], build_hosts.VERSION)
        raw = (self.out / "claude-code" / "HOST-MANIFEST.json").read_text(encoding="utf-8")
        normalised = raw.replace("\\\\", "/")
        self.assertNotIn(str(self.repo).replace("\\\\", "/"), normalised)
        self.assertNotIn(str(ROOT).replace("\\\\", "/"), normalised)
        version_file = (self.out / "cherry" / "skills" / "veriresearch" / ".version").read_text(
            encoding="utf-8"
        )
        self.assertEqual(version_file, build_hosts.VERSION + "\n")

    def test_manifest_covers_every_generated_file(self) -> None:
        build_hosts.build(self.out)
        for package in (
            self.out / "claude-code",
            self.out / "cherry" / "skills" / "veriresearch",
        ):
            manifest_path = package / "HOST-MANIFEST.json"
            self.assertTrue(manifest_path.is_file(), package)
            manifest = read_json(manifest_path)
            declared = {row["path"]: row for row in manifest["files"]}
            actual = {
                path.relative_to(package).as_posix(): path.read_bytes()
                for path in sorted(package.rglob("*"))
                if path.is_file() and path.name != "HOST-MANIFEST.json"
            }
            self.assertEqual(set(declared), set(actual), package)
            for rel, data in actual.items():
                self.assertEqual(declared[rel]["sha256"], hashlib.sha256(data).hexdigest(), rel)
                self.assertEqual(declared[rel]["bytes"], len(data), rel)

    def test_check_ok_then_detects_drift(self) -> None:
        build_hosts.build(self.out)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_hosts.check(self.out), 0)
        command = self.out / "claude-code" / "commands" / "veriresearch.md"
        command.write_bytes(command.read_bytes() + b"<!-- drift -->\n")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(build_hosts.check(self.out), 1)
        self.assertIn("changed:", stderr.getvalue())

    def test_check_flags_missing_tree(self) -> None:
        empty = self.repo / "never-built"
        empty.mkdir()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(build_hosts.check(empty), 1)
        self.assertIn("missing:", stderr.getvalue())

    def test_check_ignores_manual_hosts_readme(self) -> None:
        build_hosts.build(self.out)
        (self.out / "README.md").write_text("changed manual doc\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_hosts.check(self.out), 0)

    def test_cli_build_and_check_with_out(self) -> None:
        target = self.repo / "cli-out"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = build_hosts.main(["--out", str(target), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["version"], build_hosts.VERSION)
        self.assertTrue((target / "claude-code" / "HOST-MANIFEST.json").is_file())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_hosts.main(["--check", "--out", str(target)]), 0)


if __name__ == "__main__":
    unittest.main()
