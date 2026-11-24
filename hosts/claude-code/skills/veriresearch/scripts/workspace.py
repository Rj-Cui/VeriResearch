"""Run workspace: one folder per run, with manifest and fixed subdirectories.

A run may live under any output root (``--root``, the environment variable, the
author checkout's ``runs/``, or a per-user folder).  ``find_run`` therefore
searches every plausible root instead of only ``<PROJECT_ROOT>/runs``.
"""

from __future__ import annotations

import argparse
import os
import random
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUBDIRS = ("snapshots", "claims", "outputs", "self-check", "logs", "sources")
OUTPUT_ROOT_ENV = "VERIRESEARCH_OUTPUT_ROOT"
MAX_CREATE_ATTEMPTS = 8


def _next_run_id(root: Path, slug: str, salt: str | None = None) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"{stamp}-{slug}"
    if salt:
        base = f"{base}-{salt}"
    candidate = base
    index = 2
    while (root / candidate).exists():
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def create_run(root: str | Path, slug: str, config: dict | None = None,
               project: str | None = None, brief: str | None = None,
               output_root: str | Path | None = None) -> Path:
    """Create a run folder, retrying if another writer wins the same run id.

    ``_next_run_id`` is a check-then-create, so two processes starting in the
    same second can pick the same id; ``mkdir(exist_ok=False)`` decides the
    winner atomically and the loser retries with a freshly generated id.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    slug = util.slugify(slug)

    run_dir: Path | None = None
    last_error: Exception | None = None
    for attempt in range(MAX_CREATE_ATTEMPTS):
        salt = None if attempt == 0 else secrets.token_hex(3)
        run_id = _next_run_id(root, slug, salt=salt)
        candidate = root / run_id
        try:
            candidate.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:  # lost the race to a concurrent writer
            last_error = exc
            time.sleep(0.002 + random.random() * 0.02)
            continue
        run_dir = candidate
        break
    if run_dir is None:
        raise RuntimeError(
            f"could not create a unique run folder under {root} after "
            f"{MAX_CREATE_ATTEMPTS} attempts (last error: {last_error})"
        )

    for name in SUBDIRS:
        (run_dir / name).mkdir(parents=True, exist_ok=True)

    manifest_config = {k: v for k, v in (config or {}).items() if not k.startswith("_")}
    # The manifest records where this run and its siblings actually live, not
    # the (possibly stale) configured default an earlier command resolved.
    effective_root = Path(output_root) if output_root is not None else root
    manifest_config["output_root"] = str(effective_root.expanduser().resolve())
    manifest = {
        "schema": "veriresearch.run.v1",
        "run_id": run_dir.name,
        "slug": slug,
        "created_at": util.now_iso(),
        "status": "running",
        "project": project,
        "brief": brief,
        "config": manifest_config,
    }
    util.write_json(run_dir / "manifest.json", manifest)
    return run_dir


def update_manifest(run_dir: str | Path, **updates) -> dict:
    run_dir = Path(run_dir)
    path = run_dir / "manifest.json"
    manifest = util.read_json(path, default={}) or {}
    manifest.update(updates)
    util.write_json(path, manifest)
    return manifest


def _resolve_root(value) -> Path | None:
    try:
        return Path(value).expanduser().resolve()
    except (OSError, TypeError, ValueError):
        return None


def _run_roots(root: str | Path | None = None) -> list[Path]:
    """Ordered, de-duplicated roots to search for a run.

    Order: explicit argument, ``VERIRESEARCH_OUTPUT_ROOT``,
    ``config.resolve()["output_root"]``, ``config/local.json`` ``storage.last_root``,
    then the author checkout's ``<PROJECT_ROOT>/runs``.
    """
    roots: list[Path] = []
    seen: set[str] = set()

    def add(value) -> None:
        if value is None:
            return
        path = _resolve_root(value)
        if path is None:
            return
        key = str(path).casefold() if os.name == "nt" else str(path)
        if key in seen:
            return
        seen.add(key)
        roots.append(path)

    add(root)
    add(os.environ.get(OUTPUT_ROOT_ENV))
    try:
        import config as config_mod  # local import keeps workspace<->config acyclic
        try:
            cfg = config_mod.resolve()
        except Exception:  # noqa: BLE001 - a broken local config must not hide runs
            cfg = {}
        add(cfg.get("output_root"))
        add((cfg.get("_paths") or {}).get("output_root"))
        try:
            local = config_mod.load_local()
        except Exception:  # noqa: BLE001
            local = {}
        add((local.get("storage") or {}).get("last_root"))
    except ImportError:
        pass
    add(Path(PROJECT_ROOT) / "runs")
    return roots


def find_run(run_arg: str, root: str | Path | None = None) -> Path:
    """Find a run by existing path or by exact/unique-prefix run id.

    Searches every plausible output root in a fixed order and raises
    ``SystemExit`` listing all attempted locations when nothing matches.
    """
    arg = str(run_arg)
    direct = Path(arg).expanduser()
    if direct.exists():
        return direct.resolve()

    attempts: list[str] = [str(_resolve_root(direct) or direct)]
    for search_root in _run_roots(root):
        attempts.append(str(search_root))
        if not search_root.is_dir():
            continue
        exact = search_root / arg
        if exact.is_dir():
            return exact.resolve()
        matches = sorted(
            p for p in search_root.iterdir() if p.is_dir() and p.name.startswith(arg)
        )
        if len(matches) == 1:
            return matches[0].resolve()
        if len(matches) > 1:
            names = ", ".join(p.name for p in matches)
            raise SystemExit(
                f"multiple runs match {arg!r} under {search_root}: {names}"
            )

    tried = "\n".join(f"  - {item}" for item in attempts)
    raise SystemExit(f"run not found: {arg}\ntried these locations:\n{tried}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VeriResearch run workspace.")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="Create a new run folder.")
    init.add_argument("--slug", required=True)
    init.add_argument("--root", default=None)
    init.add_argument("--project", default=None)
    init.add_argument("--brief", default=None)

    status = sub.add_parser("status", help="Show a run manifest.")
    status.add_argument("--run", required=True)
    status.add_argument("--root", default=None, help="Output root to search first.")

    args = parser.parse_args(argv)
    if args.command == "init":
        import config as config_mod
        cfg = config_mod.resolve()
        root = args.root or cfg["output_root"]
        run_dir = create_run(root, args.slug, cfg, project=args.project, brief=args.brief)
        print(json_dumps({"run_dir": str(run_dir)}))
        return 0
    if args.command == "status":
        run_dir = find_run(args.run, root=args.root)
        print(json_dumps(util.read_json(run_dir / "manifest.json", default={})))
        return 0
    return 2


def json_dumps(data) -> str:
    import json
    return json.dumps(data, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
