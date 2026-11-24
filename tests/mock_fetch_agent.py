"""Mock agent fetch: reads the URL from stdin and returns a tiny Markdown page."""

from __future__ import annotations

import re
import sys


def main() -> int:
    prompt = sys.stdin.read()
    match = re.search(r"URL:\s*(\S+)", prompt)
    url = match.group(1) if match else "unknown"
    print(f"# Mock fetch\n\nContent fetched by the mock agent from {url}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
