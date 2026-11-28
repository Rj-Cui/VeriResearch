"""Single command-line entry point for VeriResearch.

Installed console scripts (``vr`` and ``veriresearch``) point here.  This module
only dispatches to the existing flat CLI modules — business logic stays in
``run.py``/``audit.py``/... so the classic ``python scripts/run.py ...`` usage
keeps working unchanged.

Subcommands that live in an optional module are imported lazily: a missing
module prints "该子命令尚未安装" and returns 2 instead of taking the whole CLI
down with an ImportError.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import sys
from pathlib import Path

# The CLI modules in this folder use flat imports ("import util"), so the folder
# itself must be importable as a plain sys.path entry even when installed.
sys.path.insert(0, str(Path(__file__).resolve().parent))

# Commands implemented by run.py, dispatched as run.main(["<command>", *rest]).
_RUN_COMMANDS = {
    "init": "Create a run folder.",
    "discover": "Find source URLs.",
    "fetch": "Fetch URLs and save snapshots.",
    "verify": "Verify claims against snapshots.",
    "report": "Render a report skeleton.",
    "status": "Show run status, claim counts, and coverage.",
    "run": "Run discover -> fetch -> verify -> report.",
}

# Standalone CLI modules, imported lazily.
_MODULE_COMMANDS = {
    "audit": ("audit", "Audit an existing report and build an evidence pack."),
    "conflicts": ("conflicts", "Detect cross-source numeric conflicts."),
    "llm-verify": ("llm_verify", "Independent LLM verifier."),
    "repair": ("repair", "Build a repair plan for failed claims."),
    "bench": ("bench", "Run the offline audit benchmark (recall / false-alarm)."),
    "bench-real": ("bench_real", "Score audit output against real-report dev-split labels."),
    "verify-host": ("llm_verify", "Host-agent V3: write a verification pack or merge verdicts."),
    "checks": ("checks", "Deterministic checks for a file."),
    "evidence": ("evidence", "Evidence pack: root / export / verify / anchor."),
    "gate": ("gate", "Release gate: profiles + incremental baseline (CI/host)."),
    "ci-preflight": ("ci_preflight", "Local CI preflight: gate templates + workflow simulation."),
}

def _project_version() -> str:
    """Read the single source of truth: pyproject.toml, then installed metadata.

    A non-editable install has no pyproject.toml next to ``scripts/``; before the
    metadata fallback that made ``vr --version`` print ``0.0.0``.  Python 3.10 has
    no ``tomllib``, so the pyproject fallback uses a small regex instead of
    silently degrading to the placeholder (CI runs py3.10 from a source checkout
    without installing the distribution).
    """
    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    try:
        import tomllib
    except ImportError:  # Python 3.10
        tomllib = None  # type: ignore[assignment]
    if tomllib is not None:
        try:
            return str(tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"])
        except Exception:  # noqa: BLE001 - version display must never break the CLI
            pass
    else:
        try:
            text = path.read_text(encoding="utf-8")
            match = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', text)
            if match:
                return match.group(1)
        except Exception:  # noqa: BLE001
            pass
    try:
        from importlib.metadata import version as _installed_version
        return str(_installed_version("veriresearch"))
    except Exception:  # noqa: BLE001
        return "0.0.0"


VERSION = _project_version()


def _usage() -> str:
    rows = (
        list(_RUN_COMMANDS.items())
        + [(name, desc) for name, (_, desc) in _MODULE_COMMANDS.items()]
        + [("doctor", "检查 Python、路径、可写性、host 与最近 run。")]
    )
    width = max(len(name) for name, _ in rows) + 4
    lines = [
        "VeriResearch — 报告事实逐条核查",
        "",
        "用法: vr <子命令> [参数...]",
        "",
        "子命令:",
    ]
    lines.extend(f"  {name:<{width}}{desc}" for name, desc in rows)
    lines.extend([
        "",
        "示例:",
        "  vr doctor",
        "  vr init --slug my-topic",
        "  vr status --run <run-id>",
        "  vr evidence export --run <run-dir> --out pack.zip",
        "  vr evidence verify pack.zip --expect-root sha256:<hex>",
        "  vr bench-real --cases-dir bench/real/cases --labels gold",
    "  vr gate --run <run-dir> --profile research --baseline gate-baseline.json",
    "  vr ci-preflight --json",
        "",
        "兼容旧用法: python scripts/run.py ...  (宿主副本内同样可用)",
    ])
    return "\n".join(lines)


def _call(func, argv: list[str]) -> int:
    """Call a CLI module's main(argv), normalising SystemExit to an exit code."""
    try:
        result = func(argv)
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, int):
            return code
        if code:
            print(code, file=sys.stderr)
        return 1
    try:
        return int(result)
    except (TypeError, ValueError):
        return 0


def _module_main(module_name: str, argv: list[str]) -> int:
    if importlib.util.find_spec(module_name) is None:
        print(f"[veriresearch] 该子命令尚未安装：找不到模块 {module_name}", file=sys.stderr)
        return 2
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        print(
            f"[veriresearch] 该子命令尚未安装（{module_name} 导入失败：{exc}）",
            file=sys.stderr,
        )
        return 2
    return _call(module.main, argv)


def _nearest_existing(path: Path) -> Path:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def _writable_state(path: Path) -> str:
    try:
        if path.exists():
            return "可写" if os.access(path, os.W_OK) else "不可写"
        parent = _nearest_existing(path)
        if parent.is_dir() and os.access(parent, os.W_OK):
            return f"可写（尚未创建，最近已存在的父目录: {parent}）"
        return f"不可写（父目录不可写: {parent}）"
    except OSError as exc:
        return f"未知（{exc}）"


def _latest_run(root: Path) -> str:
    try:
        if not root.is_dir():
            return "(无 — 输出目录尚不存在)"
        runs = [p for p in root.iterdir() if p.is_dir()]
    except OSError as exc:
        return f"(无法读取: {exc})"
    if not runs:
        return "(无)"
    try:
        latest = max(runs, key=lambda p: p.stat().st_mtime)
    except OSError:
        latest = sorted(runs)[-1]
    return str(latest)


def _scrapling_state(cfg: dict) -> str:
    binary = (cfg.get("_tools") or {}).get("scrapling")
    if binary:
        return binary
    try:
        available = importlib.util.find_spec("scrapling") is not None
    except (ImportError, ValueError):
        available = False
    if available:
        return "python 模块可用（无 CLI）"
    return "不可用（可选依赖，核心功能不需要）"


def doctor(argv: list[str]) -> int:
    """Read-only self-check: resolved paths, Python, writability, host, last run."""
    if argv:
        print(f"[veriresearch] doctor 不接受参数: {' '.join(argv)}", file=sys.stderr)
        return 2
    try:
        import config as config_mod
    except ImportError as exc:
        print(f"[veriresearch] 无法导入 config 模块: {exc}", file=sys.stderr)
        return 2

    cfg = config_mod.resolve()
    paths = cfg.get("_paths") or {}
    output_root = Path(cfg.get("output_root") or ".")
    local_config = Path(paths.get("local_config") or config_mod.LOCAL_PATH)
    env_root = os.environ.get(config_mod.OUTPUT_ROOT_ENV)

    print("VeriResearch doctor")
    print(f"version: {VERSION}")
    print(f"python: {sys.version.split()[0]} ({sys.executable})")
    print(f"platform: {sys.platform}")
    print(f"project_root: {paths.get('project_root', config_mod.PROJECT_ROOT)}")
    print(f"output_root: {output_root}")
    print(f"output_root_source: {paths.get('output_root_source', 'unknown')}")
    print(f"output_root_writable: {_writable_state(output_root)}")
    print(f"env {config_mod.OUTPUT_ROOT_ENV}: {env_root or '(unset)'}")
    print(
        f"local_config: {local_config} "
        f"({'exists' if local_config.exists() else 'missing — 将使用默认输出目录'})"
    )
    try:
        remembered = config_mod.last_root()
    except Exception:  # noqa: BLE001 - doctor must never traceback
        remembered = None
    print(f"last_root: {remembered or '(unset)'}")
    print(f"host: {cfg.get('host')}")
    print(f"scrapling: {_scrapling_state(cfg)}")
    print(f"last_run: {_latest_run(output_root)}")
    return 0


def _gate_audit_level(rest: list[str]) -> list[str]:
    """Force ``--llm none`` when ``verification.level`` is V1.

    ``vr audit`` dispatches straight to ``audit.py`` (whose ``resolve_llm`` is
    owned by another fix round), so the V1 gate is applied by the dispatcher:
    the observable behaviour matches ``run.py audit`` — deterministic-only
    verification.  V2/V3 keep their current behaviour.  An explicit ``--llm``
    is overridden on purpose: ``verification.level=V1`` means "no LLM pass".
    """
    try:
        import config as config_mod
        cfg = config_mod.resolve()
    except Exception:  # noqa: BLE001 - a broken config must not break dispatch
        return rest
    if config_mod.llm_pass_allowed(cfg):
        return rest
    print(
        "[config] verification.level=V1：跳过独立 LLM 复核（仅确定性核查）；"
        "如需 LLM 复核请把 verification.level 设为 V2/V3",
        file=sys.stderr,
    )
    cleaned: list[str] = []
    skip_value = False
    for token in rest:
        if skip_value:
            skip_value = False
            continue
        if token == "--llm":
            skip_value = True
            continue
        if token.startswith("--llm="):
            continue
        cleaned.append(token)
    return [*cleaned, "--llm", "none"]


def main(argv: list[str] | None = None) -> int:
    try:
        import util as util_mod
        util_mod.ensure_utf8_stdio()
    except ImportError:
        pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(_usage())
        return 2
    command, rest = args[0], args[1:]
    if command in ("-h", "--help", "help"):
        print(_usage())
        return 0
    if command in ("-V", "--version", "version"):
        print(f"veriresearch {VERSION}")
        return 0
    if command == "doctor":
        try:
            return int(doctor(rest))
        except Exception as exc:  # noqa: BLE001 - doctor must never traceback
            print(f"[veriresearch] doctor 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    if command in _RUN_COMMANDS:
        return _module_main("run", [command, *rest])
    if command in _MODULE_COMMANDS:
        module_name, _ = _MODULE_COMMANDS[command]
        if module_name == "audit":
            rest = _gate_audit_level(rest)
        return _module_main(module_name, rest)

    print(f"未知子命令: {command}\n", file=sys.stderr)
    print(_usage())
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
