"""Configuration: auto-detect host/tools, merge defaults and local overrides.

Portability rules
-----------------
Nothing in this module may point at the author's machine.  The output root is
resolved from, in order:

1. an explicit ``--root`` passed on the command line (``cli_root``);
2. the ``VERIRESEARCH_OUTPUT_ROOT`` environment variable;
3. an explicit ``output_root`` in ``config/local.json`` (anything but ``"auto"``);
4. ``<PROJECT_ROOT>/runs`` when it already exists (the author's checkout);
5. the last explicitly chosen root remembered in ``config/local.json``
   (``storage.last_root``) — only when the repo ``runs/`` folder does not exist
   and nothing more explicit is configured;
6. ``~/VeriResearch/runs`` (host copies, read-only skill installs, any machine).

The resolved values are mirrored under ``config["_paths"]`` (keys starting with
``_`` are filtered out of run manifests) so other tools can print exactly what
was used and why.

Packaging
---------
``DEFAULT_CONFIG`` embeds the shipped defaults so a non-editable install that
lost ``config/default.json`` behaves identically to a source checkout.  When the
file exists it wins (that is how users/CI override defaults); ``pyproject.toml``
ships it under ``share/veriresearch/config`` for non-editable installs.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = PROJECT_ROOT / "config" / "default.json"
LOCAL_PATH = PROJECT_ROOT / "config" / "local.json"

OUTPUT_ROOT_ENV = "VERIRESEARCH_OUTPUT_ROOT"

# ``config["_paths"]["output_root_source"]`` values.  ``doctor`` prints these
# verbatim, so keep them stable and specific.
SOURCE_CLI = "cli:--root"
SOURCE_ENV = f"env:{OUTPUT_ROOT_ENV}"
SOURCE_LOCAL = "config/local.json"
SOURCE_PROJECT_RUNS = "project-runs"
SOURCE_LAST_ROOT = "config/local.json:storage.last_root"
SOURCE_HOME = "home"

VERIFICATION_LEVELS = ("V1", "V2", "V3")

# Where a non-editable install ships ``config/default.json`` (see the
# ``[tool.setuptools.data-files]`` table in pyproject.toml).  Relative to
# ``sys.prefix`` / ``sys.base_prefix``.
_INSTALLED_DEFAULT_REL = Path("share") / "veriresearch" / "config" / "default.json"

# Single source of truth for the defaults when no file can be found.  Kept
# byte-for-value in sync with ``config/default.json`` (tests/test_r3_cli.py
# asserts this, so the two cannot silently drift).
DEFAULT_CONFIG: dict = {
    "host": "auto",
    "output_root": "auto",
    "language": "auto",
    "source_policy": "balanced",
    "freshness_months": 18,
    "max_sources": 30,
    "max_parallel": 4,
    "verification": {
        "level": "V3",
        "independent": True,
        "min_quote_ratio": 0.9,
        "llm": {
            "enabled": False,
            "provider": "command",
            "command": [
                "codebuddy",
                "-p",
                "--output-format",
                "json",
                "--max-turns",
                "1",
                "--tools",
                "",
            ],
            "model": "codebuddy",
            "base_url": "https://api.openai.com/v1",
            "api_key_env": "OPENAI_API_KEY",
            "timeout_seconds": 90,
            "max_snapshot_chars": 4000,
            "max_claims": 50,
            "retries": 1,
            "workers": 1,
        },
    },
    "skills": {
        "mode": "whitelist",
        "allow": [
            "source-policy",
            "citation-style",
        ],
        "threshold": 0.7,
    },
    "fetch": {
        "tool": "auto",
        "mode": "local",
        "timeout_seconds": 45,
        "save_html": True,
        "retries": 1,
        "per_domain": 2,
        "allow_private_networks": False,
        "agent_command": "",
    },
    "budgets": {
        "max_main_calls": 50,
        "max_run_minutes": 10,
    },
    # Keys that are deliberately NOT wired to behaviour yet.  Listing them here
    # (and in config/default.json) keeps "looks configurable but silently does
    # nothing" from being mistaken for a supported setting.  ``verification``
    # keys that ARE wired: level, min_quote_ratio, llm.*; fetch keys that ARE
    # wired: retries, per_domain (run.py reads them as CLI fallbacks).
    "_reserved": [
        "language",
        "source_policy",
        "max_sources",
        "verification.independent",
        "fetch.save_html",
        "skills",
        "budgets",
    ],
    "_reserved_note": (
        "保留未接线：这些键目前不会改变行为（仅占位/默认值归一化）。"
        "接线前请同时更新 config/default.json、本常量和测试。"
    ),
}


def _project_runs() -> Path:
    """The author-checkout default; computed from PROJECT_ROOT so it stays true."""
    return Path(PROJECT_ROOT) / "runs"


def _home_runs() -> Path:
    return Path.home() / "VeriResearch" / "runs"


def deep_merge(base: dict, override: dict) -> dict:
    result = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _default_config_path() -> Path | None:
    """Return the first readable ``default.json`` (source checkout or install)."""
    candidates = [Path(DEFAULT_PATH)]
    for prefix in (getattr(sys, "prefix", None), getattr(sys, "base_prefix", None)):
        if prefix:
            candidates.append(Path(prefix) / _INSTALLED_DEFAULT_REL)
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:  # pragma: no cover - unreadable mount points
            continue
    return None


def load_defaults() -> dict:
    """Load shipped defaults; fall back to the embedded ``DEFAULT_CONFIG``.

    Before this fallback existed, a non-editable install (or a wheel missing
    package data) silently returned ``{}`` — every config-driven feature then
    ran with "no defaults" instead of failing loudly.  A corrupt file also
    falls back (with a warning) rather than crashing every command.
    """
    path = _default_config_path()
    if path is not None:
        try:
            data = util.read_json(path, default=None)
        except (OSError, ValueError) as exc:
            print(
                f"[config] 无法读取 {path}（{exc}），使用内置默认配置",
                file=sys.stderr,
            )
            data = None
        if isinstance(data, dict) and data:
            return data
    return deepcopy(DEFAULT_CONFIG)


def load_local() -> dict:
    """Load local overrides, tolerating an unreadable/corrupt local.json."""
    try:
        data = util.read_json(LOCAL_PATH, default={}) or {}
    except (OSError, ValueError) as exc:
        print(
            f"[config] 无法读取 {LOCAL_PATH}（{exc}），忽略本地覆盖",
            file=sys.stderr,
        )
        return {}
    if not isinstance(data, dict):
        print(
            f"[config] {LOCAL_PATH} 不是 JSON 对象（{type(data).__name__}），忽略本地覆盖",
            file=sys.stderr,
        )
        return {}
    return data


def last_root(local: dict | None = None) -> Path | None:
    """Return the remembered ``storage.last_root`` (where the last run went)."""
    local = load_local() if local is None else local
    storage = (local or {}).get("storage")
    if not isinstance(storage, dict):
        return None
    value = storage.get("last_root")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return Path(value).expanduser()
    except (OSError, ValueError, TypeError):
        return None


def detect_host() -> str:
    env = os.environ
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if env.get("CHERRY_HOME") or env.get("CHERRYSTUDIO_HOME"):
        return "cherry"
    if env.get("CODEX_HOME"):
        return "codex"
    return "cli"


def detect_tools() -> dict:
    scrapling = shutil.which("scrapling")
    curl = shutil.which("curl")
    return {
        "python": sys.executable,
        "scrapling": scrapling,
        "curl": curl,
        "fetch_tool": "scrapling" if scrapling else "urllib",
    }


def _explicit_output_root(local: dict) -> str | None:
    """Return the local.json output_root only when it is a real path choice."""
    value = (local or {}).get("output_root")
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value == "auto":
        return None
    return value


def _resolve_path(value) -> Path:
    return Path(value).expanduser().resolve()


def _resolve_output_root_raw(local: dict | None = None,
                        cli_root: str | Path | None = None) -> tuple[Path, str]:
    """Return ``(output_root, source)`` without ever writing to disk.

    Order matches README.md: ``--root`` → env var → ``config/local.json`` →
    ``<repo>/runs`` → ``storage.last_root`` → ``~/VeriResearch/runs``.
    ``last_root`` used to be written by ``storage`` on every run but never read
    back as a default; it is now honoured only after the repo ``runs/`` check,
    i.e. only when nothing more explicit chose a root.
    """
    if cli_root is not None:
        cli_text = str(cli_root).strip()
        if cli_text:
            return _resolve_path(cli_text), SOURCE_CLI

    local = load_local() if local is None else local

    env_root = (os.environ.get(OUTPUT_ROOT_ENV) or "").strip()
    if env_root:
        return _resolve_path(env_root), SOURCE_ENV

    explicit = _explicit_output_root(local)
    if explicit:
        return _resolve_path(explicit), SOURCE_LOCAL

    project_runs = _project_runs()
    if project_runs.is_dir():
        return project_runs, SOURCE_PROJECT_RUNS

    remembered = last_root(local)
    if remembered is not None:
        return _resolve_path(remembered), SOURCE_LAST_ROOT

    return _home_runs(), SOURCE_HOME


def verification_level(config: dict | None) -> str:
    """Return the normalised ``verification.level`` (V1/V2/V3, default V3)."""
    raw = ((config or {}).get("verification") or {}).get("level")
    level = str(raw or "V3").strip().upper()
    return level if level in VERIFICATION_LEVELS else "V3"


def llm_pass_allowed(config: dict | None) -> bool:
    """V1 is deterministic-only: no independent LLM pass, V2/V3 unchanged."""
    return verification_level(config) != "V1"


def resolve(cli_root: str | Path | None = None) -> dict:
    local = load_local()
    config = deep_merge(load_defaults(), local)
    tools = detect_tools()
    if config.get("host") in (None, "", "auto"):
        config["host"] = detect_host()
    output_root, output_root_source = resolve_output_root(local, cli_root)
    config["output_root"] = str(output_root)
    if config.get("language") in (None, "", "auto"):
        config["language"] = "zh"
    fetch = config.setdefault("fetch", {})
    if fetch.get("tool") in (None, "", "auto"):
        fetch["tool"] = tools["fetch_tool"]
    config["_tools"] = tools
    config["_project_root"] = str(PROJECT_ROOT)
    config["_paths"] = {
        "project_root": str(PROJECT_ROOT),
        "project_runs": str(_project_runs()),
        "output_root": str(output_root),
        "output_root_source": output_root_source,
        "local_config": str(LOCAL_PATH),
    }
    return config


def atomic_write_json(path: Path, data) -> None:
    """Write JSON atomically: same-directory temp file, then ``os.replace``.

    Callers that cannot write (read-only install directory) get the original
    ``OSError``; the previous file, if any, is left untouched.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        util.write_json(tmp, data)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def save_local(updates: dict) -> Path:
    current = load_local()
    merged = deep_merge(current, updates)
    atomic_write_json(LOCAL_PATH, merged)
    return LOCAL_PATH


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect or write VeriResearch config.")
    parser.add_argument("--json", action="store_true", help="Print resolved config as JSON.")
    parser.add_argument("--write", action="append", default=[], metavar="KEY=VALUE",
                        help="Write a local override, e.g. --write max_sources=20. Can repeat.")
    args = parser.parse_args(argv)

    if args.write:
        updates: dict = {}
        for item in args.write:
            if "=" not in item:
                parser.error(f"invalid --write value: {item}")
            key, raw = item.split("=", 1)
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                value = raw
            parts = key.split(".")
            cursor = updates
            for part in parts[:-1]:
                cursor = cursor.setdefault(part, {})
            cursor[parts[-1]] = value
        try:
            path = save_local(updates)
        except OSError as exc:
            print(
                f"[config] 无法写入 {LOCAL_PATH}（{exc}）；安装目录可能是只读的",
                file=sys.stderr,
            )
            return 1
        print(f"wrote {path}")

    config = resolve()
    if args.json:
        print(json.dumps(config, ensure_ascii=False, indent=2))
    else:
        paths = config["_paths"]
        print(f"host: {config['host']}")
        print(f"project_root: {paths['project_root']}")
        print(f"output_root: {config['output_root']} (source: {paths['output_root_source']})")
        print(f"local_config: {paths['local_config']}")
        print(f"last_root: {last_root() or '(unset)'}")
        print(f"verification.level: {verification_level(config)}")
        print(f"fetch_tool: {config['fetch'].get('tool')}")
        print(f"scrapling: {config['_tools'].get('scrapling') or 'not found'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def resolve_output_root(*args, **kwargs) -> tuple[Path, str]:
    """Canonical output root: Windows short (RUNNER~1) paths are expanded."""
    path, source = _resolve_output_root_raw(*args, **kwargs)
    return path.resolve(), source
