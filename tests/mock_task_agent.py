"""Mock task agent: returns a small Markdown result for the task id in the prompt."""

from __future__ import annotations

import re
import sys


def main() -> int:
    prompt = sys.stdin.read()
    match = re.search(r"task=(\S+)", prompt)
    task_id = match.group(1) if match else "t?"
    print(f"# {task_id}\n\nMock result for `{task_id}`.\n\nSource: https://example.com/{task_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
