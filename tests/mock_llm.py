"""A deterministic mock verifier for tests.

It reads the prompt from stdin and returns a strict JSON verdict. It never
pretends to be a real model; it only validates the adapter contract.
"""

from __future__ import annotations

import json
import re
import sys


def main() -> int:
    prompt = sys.stdin.read()
    match = re.search(r'"claim_id"\s*:\s*"([^"]+)"', prompt)
    claim_id = match.group(1) if match else "c1"
    print(json.dumps({
        "claim_id": claim_id,
        "verdict": "supported",
        "confidence": "high",
        "reason": "mock verifier: quote and claim are consistent",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
