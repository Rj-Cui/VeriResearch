"""Configuration: auto-detect host/tools, merge defaults and local overrides.

Portability rules
-----------------
Nothing in this module may point at the author's machine.  The output root is
resolved from, in order:

1. an explicit ``output_root`` in ``config/local.json`` (anything but ``"auto"``);
2. the ``VERIRESEARCH_OUTPUT_ROOT`` environment variable;
3. ``<PROJECT_ROOT>/runs`` when it already exists (the author's checkout);
4. ``~/VeriResearch/runs`` (host copies, read-only skill installs, any machine).

The resolved values are mirrored under ``config["_paths"]`` (keys starting with
``_`` are filtered out of run manifests) so other tools can print exactly what
was used and why.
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


def load_defaults() -> dict:
    return util.read_json(DEFAULT_PATH, default={}) or {}


def load_local() -> dict:
    """Load local overrides, tolerating an unreadable/corrupt local.json."""
    try:
        return util.read_json(LOCAL_PATH, default={}) or {}
    except (OSError, ValueError) as exc:
        print(
            f"[config] 无法读取 {LOCAL_PATH}（{exc}），忽略本地覆盖",
            file=sys.stderr,
        )
        return {}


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


def resolve_output_root(local: dict | None = None) -> tuple[Path, str]:
    """Return ``(output_root, source)`` without ever writing to disk."""
    local = load_local() if local is None else local

    explicit = _explicit_output_root(local)
    if explicit:
        return Path(explicit).expanduser().resolve(), "config/local.json"

    env_root = (os.environ.get(OUTPUT_ROOT_ENV) or "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve(), f"env:{OUTPUT_ROOT_ENV}"

    project_runs = _project_runs()
    if project_runs.is_dir():
        return project_runs, "project-runs"

    return _home_runs(), "home"


def resolve() -> dict:
    local = load_local()
    config = deep_merge(load_defaults(), local)
    tools = detect_tools()
    if config.get("host") in (None, "", "auto"):
        config["host"] = detect_host()
    output_root, output_root_source = resolve_output_root(local)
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
        print(f"fetch_tool: {config['fetch'].get('tool')}")
        print(f"scrapling: {config['_tools'].get('scrapling') or 'not found'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
