"""Generate thin host packages from the single source of truth.

The root project is the source. `hosts/claude-code` and `hosts/cherry` are
generated shells; do not edit them by hand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.1"
COPY_ITEMS = ("skills", "scripts", "schemas", "templates", "recipes", "docs", "bench")
IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".DS_Store", "runs", "library", "build_hosts.py"
)


def _copy_skill(dest: Path) -> None:
    """Build a self-contained skill directory at dest."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "SKILL.md", dest / "SKILL.md")
    for item in COPY_ITEMS:
        src = ROOT / item
        if not src.exists():
            continue
        target = dest / item
        if src.is_dir():
            shutil.copytree(src, target, ignore=IGNORE)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    for name in ("requirements.txt", "LICENSE", "pyproject.toml"):
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, dest / name)
    config_dir = dest / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "config" / "default.json", config_dir / "default.json")
    (dest / ".version").write_text(VERSION, encoding="utf-8")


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
    command_path = dest / "commands" / "veriresearch.md"
    command_path.parent.mkdir(parents=True, exist_ok=True)
    command_path.write_text(command, encoding="utf-8")


def _manifest(dest: Path) -> dict:
    files = []
    for path in sorted(dest.rglob("*")):
        if path.is_file() and path.name != "HOST-MANIFEST.json":
            data = path.read_bytes()
            files.append({
                "path": path.relative_to(dest).as_posix(),
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            })
    manifest = {
        "schema": "veriresearch.host-package.v1",
        "generated_at": util.now_iso(),
        "source": str(ROOT),
        "files": files,
    }
    util.write_json(dest / "HOST-MANIFEST.json", manifest)
    return manifest


def build() -> dict:
    claude = ROOT / "hosts" / "claude-code"
    cherry = ROOT / "hosts" / "cherry"
    claude_skill = claude / "skills" / "veriresearch"
    cherry_skill = cherry / "skills" / "veriresearch"
    _copy_skill(claude_skill)
    _copy_skill(cherry_skill)
    _write_plugin(claude)
    return {
        "claude_plugin": str(claude),
        "claude_skill": str(claude_skill),
        "cherry_skill": str(cherry_skill),
        "claude_files": len(_manifest(claude)["files"]),
        "cherry_files": len(_manifest(cherry_skill)["files"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Claude Code and Cherry host packages.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = build()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
