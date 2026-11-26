"""Generate thin host packages from the single source of truth.

The root project is the source. ``hosts/claude-code`` and ``hosts/cherry`` are
generated shells; do not edit them by hand.

Reproducibility / drift
-----------------------
``python scripts/build_hosts.py`` writes both packages under ``hosts/``;
``python scripts/build_hosts.py --check`` rebuilds into a temporary directory and
compares every byte with ``hosts/``, exiting 1 on drift.  ``--out DIR`` targets a
different tree (used by the tests so they never pollute the repository).

The build is byte-reproducible across runs and platforms:

* the version is read from ``pyproject.toml`` (no fourth hard-coded copy);
* ``HOST-MANIFEST.json`` records a repo-relative ``source`` (``"."``) — never
  the build machine's absolute path — and has no wall-clock timestamp;
* every generated/copied text file is normalised to LF (the old code wrote
  plugin/command/.version files with the platform newline, so a Windows build
  and a Linux build produced different bytes).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COPY_ITEMS = ("skills", "scripts", "schemas", "templates", "recipes", "docs", "bench")
IGNORED_NAMES = frozenset({"__pycache__", "runs", "library", "build_hosts.py", ".DS_Store"})
IGNORED_SUFFIXES = (".pyc", ".pyo")
TEXT_SUFFIXES = frozenset({
    ".md", ".py", ".json", ".jsonl", ".toml", ".txt", ".yml", ".yaml", ".css",
    ".js", ".html", ".htm", ".csv", ".tsv", ".xml", ".rss", ".atom", ".svg",
})
TEXT_NAMES = frozenset({"LICENSE", ".gitkeep", ".version"})

GENERATED_ROOTS = ("claude-code", "cherry")


def _read_version() -> str:
    """Version comes from pyproject.toml — the single source of truth."""
    try:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0.0"


VERSION = _read_version()


def _is_ignored(name: str) -> bool:
    return name in IGNORED_NAMES or name.endswith(IGNORED_SUFFIXES)


def _normalise_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _copy_file(src: Path, dest: Path) -> None:
    """Copy ``src`` to ``dest``, normalising text files to LF."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    if src.suffix.lower() in TEXT_SUFFIXES or src.name in TEXT_NAMES:
        data = _normalise_lf(data)
    dest.write_bytes(data)


def _write_text_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_normalise_lf(str(text).encode("utf-8")))


def _iter_files(src: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(src).parts
        if any(_is_ignored(part) for part in rel_parts):
            continue
        files.append(path)
    return files


def _copy_skill(dest: Path) -> None:
    """Build a self-contained skill directory at dest."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    _copy_file(ROOT / "SKILL.md", dest / "SKILL.md")
    for item in COPY_ITEMS:
        src = ROOT / item
        if not src.exists():
            continue
        if src.is_dir():
            for path in _iter_files(src):
                _copy_file(path, dest / path.relative_to(src))
        else:
            _copy_file(src, dest / src.name)
    for name in ("requirements.txt", "LICENSE", "pyproject.toml"):
        src = ROOT / name
        if src.exists():
            _copy_file(src, dest / name)
    _copy_file(ROOT / "config" / "default.json", dest / "config" / "default.json")
    _write_text_lf(dest / ".version", VERSION + "\n")


def _write_plugin(dest: Path) -> None:
    plugin = {
        "name": "veriresearch",
        "version": VERSION,
        "description": "Audit an existing report for citation problems: per-claim verdicts, source snapshots, cross-source conflicts, offline-verifiable evidence pack.",
        "author": {"name": "VeriResearch"},
        "license": "MIT",
        "keywords": ["research", "verification", "citations", "claims", "audit"],
        "skills": "./skills/",
        "commands": "./commands/",
    }
    util.write_json(dest / ".claude-plugin" / "plugin.json", plugin)
    command = (
        "---\n"
        "description: Audit a report or article for citation and evidence problems\n"
        "argument-hint: [brief or question]\n"
        "---\n\n"
        "Use the `veriresearch` skill for this request. Build a claim ledger, fetch\n"
        "source snapshots, verify claims independently, and return the evidence pack.\n\n"
        "Request: $ARGUMENTS\n"
    )
    _write_text_lf(dest / "commands" / "veriresearch.md", command)


def _manifest(dest: Path) -> dict:
    files = []
    for path in sorted(dest.rglob("*")):
        if not path.is_file() or path.name == "HOST-MANIFEST.json":
            continue
        data = path.read_bytes()
        files.append({
            "path": path.relative_to(dest).as_posix(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        })
    manifest = {
        "schema": "veriresearch.host-package.v1",
        "version": VERSION,
        # Repo-relative, deliberately not str(ROOT): the manifest ships to users
        # and must not leak the build machine's filesystem layout.
        "source": ".",
        "files": files,
    }
    util.write_json(dest / "HOST-MANIFEST.json", manifest)
    return manifest


def _build_into(out_root: Path) -> dict:
    """Build both generated host packages under ``out_root``."""
    out_root = Path(out_root)
    claude = out_root / "claude-code"
    cherry = out_root / "cherry"
    claude_skill = claude / "skills" / "veriresearch"
    cherry_skill = cherry / "skills" / "veriresearch"
    for generated in (claude, cherry):
        if generated.exists():
            shutil.rmtree(generated)
    _copy_skill(claude_skill)
    _copy_skill(cherry_skill)
    _write_plugin(claude)
    return {
        "claude_plugin": str(claude),
        "claude_skill": str(claude_skill),
        "cherry_skill": str(cherry_skill),
        "claude_files": len(_manifest(claude)["files"]),
        "cherry_files": len(_manifest(cherry_skill)["files"]),
        "version": VERSION,
    }


def build(out_root: str | Path | None = None) -> dict:
    """Build the default ``hosts/`` tree (or ``out_root``)."""
    return _build_into(Path(out_root) if out_root is not None else ROOT / "hosts")


def _tree_files(root: Path) -> dict[str, Path]:
    """Relative path -> file for the generated package roots only.

    ``hosts/README.md`` and anything else outside ``claude-code/``/``cherry/``
    is hand-written documentation, not build output, so it is not compared.
    """
    files: dict[str, Path] = {}
    for sub in GENERATED_ROOTS:
        base = Path(root) / sub
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                files[path.relative_to(root).as_posix()] = path
    return files


def _diff_trees(built: Path, existing: Path) -> tuple[list[str], int]:
    """Compare a fresh build against the existing tree; return (diffs, build count).

    ``built`` is the reference (what the source produces now); ``existing`` is
    the tree under ``hosts/`` (what was generated last time).
    """
    expected = _tree_files(built)
    actual = _tree_files(existing)
    diffs: list[str] = []
    for rel in sorted(set(expected) | set(actual)):
        if rel not in actual:
            diffs.append(f"missing: {rel}")
        elif rel not in expected:
            diffs.append(f"stale: {rel}")
        elif expected[rel].read_bytes() != actual[rel].read_bytes():
            diffs.append(f"changed: {rel}")
    return diffs, len(expected)


def check(out_root: str | Path | None = None) -> int:
    """Re-generate into a temp dir and compare with ``out_root`` (default hosts/)."""
    target = Path(out_root) if out_root is not None else ROOT / "hosts"
    with tempfile.TemporaryDirectory(prefix="vr-host-check-") as tmp:
        _build_into(Path(tmp))
        diffs, build_count = _diff_trees(Path(tmp), target)
    if diffs:
        print(
            f"[build_hosts] 生成物与源码不一致：{target} 有 {len(diffs)} 处差异"
            f"（源码应生成 {build_count} 个文件）",
            file=sys.stderr,
        )
        for line in diffs[:30]:
            print(f"  {line}", file=sys.stderr)
        if len(diffs) > 30:
            print(f"  ...（还有 {len(diffs) - 30} 处）", file=sys.stderr)
        print(
            "先运行 `python scripts/build_hosts.py` 重新生成；"
            "hosts/ 是生成物，不要手改。",
            file=sys.stderr,
        )
        return 1
    print(
        f"[build_hosts] check ok: {target} 与源码一致"
        f"（{build_count} 个文件，版本 {VERSION}）"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Claude Code and Cherry host packages.")
    parser.add_argument(
        "--out", default=None, metavar="DIR",
        help="生成到指定目录（默认 <repo>/hosts；测试/打包用，不影响仓库内生成物）。",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="重新生成到临时目录并与 --out（默认 hosts/）逐字节比对；有差异 exit 1。",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 打印构建结果。")
    args = parser.parse_args(argv)
    if args.check:
        return check(args.out)
    result = build(args.out)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"wrote {result['claude_plugin']} ({result['claude_files']} files)")
        print(f"wrote {result['cherry_skill']} ({result['cherry_files']} files)")
        print(f"version: {result['version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
