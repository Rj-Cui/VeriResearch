"""Ask where the run folder should live.

Priority (single chain, shared with ``config.resolve_output_root``):
1. explicit CLI --root
2. VERIRESEARCH_OUTPUT_ROOT
3. config/local.json ``output_root``
4. ``<repo>/runs`` when it exists
5. config/local.json ``storage.last_root`` (what the user picked last time)
6. ``~/VeriResearch/runs``
plus an interactive one-question choice (default A) when stdin is a tty.

In a non-interactive environment the final root is always announced on stderr so
scripts/logs never silently write into an unexpected folder.  The last choice is
remembered in config/local.json, but the install directory may be read-only
(system-wide skill installs): failing to remember is a warning, not an error.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as config_mod  # noqa: E402

OUTPUT_ROOT_ENV = "VERIRESEARCH_OUTPUT_ROOT"


def _local() -> dict:
    try:
        return config_mod.load_local()
    except (OSError, ValueError):
        return {}


def _last_root() -> Path | None:
    """The root remembered in ``config/local.json`` (``storage.last_root``)."""
    return config_mod.last_root(_local())


def _remember(root: Path) -> None:
    """Best-effort persist of last_root; never fatal for read-only installs."""
    try:
        config_mod.save_local({"storage": {"last_root": str(root)}})
    except (OSError, ValueError) as exc:
        print(
            f"[storage] 无法写入 config/local.json（{exc}），本次选择不会被记住",
            file=sys.stderr,
        )


def _is_interactive() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def _choose(default: Path, last: Path | None) -> Path:
    """One-question prompt; EOF/Ctrl-C falls back to the default instead of raising."""
    print("产出存到哪个文件夹？")
    print(f"  A. 默认: {default}")
    if last and last != default:
        print(f"  B. 最近使用: {last}")
    print("  C. 自定义路径")
    try:
        choice = input("选择 [A]: ").strip().upper() or "A"
    except (EOFError, KeyboardInterrupt) as exc:
        print(
            f"[storage] 无法读取交互输入（{type(exc).__name__}），使用默认目录: {default}",
            file=sys.stderr,
        )
        return default
    if choice == "B" and last:
        return last
    if choice == "C":
        try:
            raw = input("路径: ").strip()
        except (EOFError, KeyboardInterrupt) as exc:
            print(
                f"[storage] 无法读取自定义路径（{type(exc).__name__}），使用默认目录: {default}",
                file=sys.stderr,
            )
            return default
        return Path(raw).expanduser().resolve() if raw else default
    return default


def resolve_output_root(cli_root: str | Path | None = None,
                        cfg: dict | None = None,
                        ask: bool = True) -> Path:
    if cli_root:
        root = Path(cli_root).expanduser().resolve()
        _remember(root)
        return root

    env_root = os.environ.get(OUTPUT_ROOT_ENV)
    if env_root:
        root = Path(env_root).expanduser().resolve()
        _remember(root)
        return root

    cfg = cfg or config_mod.resolve()
    configured = cfg.get("output_root")
    if not configured:
        configured = config_mod.resolve_output_root()[0]
    default = Path(configured).expanduser().resolve()
    last = _last_root()

    if ask and _is_interactive():
        root = _choose(default, last)
    else:
        root = default
        # Never fall back silently: both humans and host agents read stderr.
        print(f"[storage] 非交互环境，产出目录: {root}", file=sys.stderr)

    _remember(root)
    return root
