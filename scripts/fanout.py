"""Task-level multi-agent fan-out.

Use this when a run has multiple independent tasks (one per website, platform,
or subquestion). Each task gets its own agent call and output file; tasks run in
parallel up to --workers.

This is different from fetch.py:
- fetch.py: one source URL -> deterministic snapshot (local workers).
- fanout.py: one task/website -> one agent -> one Markdown result.

The control plane still collects outputs, then claim/verify/report runs on top.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402

# A runaway agent can print its whole transcript; 2 MB is already ~10x a long
# research answer, and the cap bounds memory/file size for every task.
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def load_tasks_from_data(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        data = data.get("tasks", [])
    if not isinstance(data, list) or not data:
        raise SystemExit("tasks file must be a non-empty list or {\"tasks\": [...]}")
    return [normalize_task(raw, index) for index, raw in enumerate(data, start=1)]


def load_tasks(path: str | Path) -> list[dict[str, Any]]:
    data = util.read_json(Path(path), default=None)
    if data is None:
        raise SystemExit(f"tasks file not found: {path}")
    return load_tasks_from_data(data)


def normalize_task(raw: dict[str, Any], index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise SystemExit(f"task {index} is not an object")
    task = dict(raw)
    task.setdefault("id", f"t{index}")
    task.setdefault("goal", "")
    task.setdefault("urls", [])
    if isinstance(task["urls"], str):
        task["urls"] = [task["urls"]]
    # The default output path is derived from the task id, so a hostile id like
    # ``../../outside`` must not escape ``outputs/``.  Slug it (the explicit
    # ``output`` field is still checked by _resolve_output).
    task.setdefault("output", f"outputs/{util.slugify(str(task['id']), max_len=64)}.md")
    task.setdefault("acceptance", [])
    task.setdefault("skill", None)
    task.setdefault("agent_command", None)
    if not str(task["goal"]).strip():
        raise SystemExit(f"task {task['id']} has no goal")
    return task


def build_prompt(run_id: str, task: dict[str, Any]) -> str:
    urls = "\n".join(f"- {url}" for url in task.get("urls") or []) or "- (none; use search)"
    acceptance = "\n".join(f"- {item}" for item in task.get("acceptance") or []) or "- Follow the goal and output contract."
    skill = task.get("skill") or "none"
    return (
        f"SUPERAGENT-WORKER v1 run={run_id} task={task['id']}\n\n"
        f"# Task {task['id']}\n\n"
        "## Goal\n"
        f"{task['goal']}\n\n"
        "## Scope / URLs\n"
        f"{urls}\n\n"
        "## Output contract\n"
        "- Return ONLY the requested Markdown.\n"
        "- No preamble, no tool-call transcript, no summary of your process.\n"
        "- Cite every factual statement with its source URL.\n"
        "- If a fact cannot be verified, write \"未证实\".\n"
        "- Do not write outside this task. Do not create sessions. Do not orchestrate.\n\n"
        "## Acceptance\n"
        f"{acceptance}\n\n"
        "## Skill\n"
        f"{skill}\n"
    )


def _strip_extended_prefix(path: Path) -> Path:
    r"""Drop the Windows ``\\?\`` extended-length prefix.

    ``Path.resolve()`` sometimes returns ``\\?\C:\...`` (it depends on how the
    final path was obtained), and ``relative_to`` then fails even though both
    paths point at the same directory.  That made the fan-out containment check
    fail randomly (~1 in 8 runs).
    """
    text = str(path)
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return Path(text)


def _resolve_output(run_dir: Path, output: str) -> Path:
    path = _strip_extended_prefix((run_dir / output).resolve())
    root = _strip_extended_prefix(run_dir.resolve())
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise SystemExit(f"output escapes run dir: {output}") from exc
    return path


def _relative_output(path: Path, run_dir: Path) -> Path:
    """Relative path that survives Windows 8.3 short names (RUNNER~1 vs runneradmin)."""
    try:
        return path.relative_to(run_dir)
    except ValueError:
        canonical = Path(os.path.realpath(str(path)))
        root = Path(os.path.realpath(str(run_dir)))
        return canonical.relative_to(root)


def run_task(task: dict[str, Any], run_dir: Path, default_command: str | None,
             timeout: int = 120, retries: int = 1) -> dict[str, Any]:
    command_text = task.get("agent_command") or default_command
    if not command_text:
        raise SystemExit(
            f"task {task['id']} has no agent_command; pass --agent-command or set task.agent_command"
        )
    command = util.split_command(command_text)
    if not command:
        raise SystemExit(f"task {task['id']} has an empty agent_command")

    prompt = build_prompt(run_dir.name, task)
    output_path = _resolve_output(run_dir, str(task["output"]))
    output_path.parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    attempts = 0
    error = ""
    for attempt in range(1, max(0, int(retries)) + 2):
        attempts = attempt
        try:
            # run_capture kills the whole process tree on timeout: a browser /
            # Node grandchild used to outlive subprocess.run(timeout=...).
            proc = util.run_capture(command, input_text=prompt, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            continue
        stdout_bytes = len((proc.stdout or "").encode("utf-8"))
        if stdout_bytes > MAX_OUTPUT_BYTES:
            error = (
                f"agent stdout is {stdout_bytes} bytes, over the "
                f"{MAX_OUTPUT_BYTES}-byte limit; refusing oversized output"
            )
            break
        text = (proc.stdout or "").strip()
        if proc.returncode == 0 and text:
            text = text + "\n"
            output_path.write_text(text, encoding="utf-8")
            return {
                "task_id": task["id"],
                "status": "completed",
                "output": _relative_output(output_path, run_dir).as_posix(),
                "hash": util.sha256_text(text),
                "attempts": attempts,
                "duration_ms": int((time.time() - started) * 1000),
                "error": None,
            }
        error = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:1000]

    return {
        "task_id": task["id"],
        "status": "failed",
        "output": None,
        "hash": None,
        "attempts": attempts,
        "duration_ms": int((time.time() - started) * 1000),
        "error": error or "agent returned no output",
    }


def run_tasks(run_dir: str | Path, tasks: list[dict[str, Any]],
              agent_command: str | None = None, workers: int = 3,
              timeout: int = 120, retries: int = 1) -> dict[str, Any]:
    run_dir = Path(run_dir)
    fanout_dir = run_dir / "fanout"
    fanout_dir.mkdir(parents=True, exist_ok=True)
    workers = max(1, min(int(workers), len(tasks)))

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(run_task, task, run_dir, agent_command, timeout, retries)
            for task in tasks
        ]
        results = [future.result() for future in futures]

    util.write_jsonl(fanout_dir / "tasks.jsonl", results)
    summary = {
        "run": str(run_dir),
        "tasks": len(results),
        "completed": sum(1 for row in results if row["status"] == "completed"),
        "failed": sum(1 for row in results if row["status"] == "failed"),
        "workers": workers,
        "results": results,
    }
    util.write_json(fanout_dir / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run independent tasks with one agent per task.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--tasks", required=True, help="JSON file: {\"tasks\": [...]} or a list.")
    parser.add_argument("--agent-command", default=None,
                        help="Default agent command; prompt is sent on stdin. Can be overridden per task.")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--retries", type=int, default=1)
    args = parser.parse_args(argv)

    run_dir = workspace.find_run(args.run)
    tasks = load_tasks(args.tasks)
    summary = run_tasks(
        run_dir, tasks,
        agent_command=args.agent_command,
        workers=args.workers,
        timeout=args.timeout,
        retries=args.retries,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
