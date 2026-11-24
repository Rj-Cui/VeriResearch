"""Deterministic self-check for node outputs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402


def check_file(path: str | Path, contract: dict | None = None,
               within: str | Path | None = None) -> dict:
    path = Path(path)
    contract = contract or {}
    checks: list[dict] = []

    def add(check_id: str, status: str, expected=None, actual=None, evidence=None):
        checks.append({
            "id": check_id,
            "type": "deterministic",
            "status": status,
            "expected": expected,
            "actual": actual,
            "evidence": evidence,
        })

    add("file.exists", "pass" if path.exists() else "fail",
        expected=str(path), actual=path.exists(), evidence=str(path))
    if not path.exists():
        return {"file": str(path), "verdict": "fail", "checks": checks}

    add("file.non_empty", "pass" if path.stat().st_size > 0 else "fail",
        expected="> 0 bytes", actual=path.stat().st_size, evidence=str(path))

    if within is not None:
        within_path = Path(within).resolve()
        try:
            path.resolve().relative_to(within_path)
            contained = True
        except ValueError:
            contained = False
        add("path.contained", "pass" if contained else "fail",
            expected=str(within_path), actual=str(path.resolve()))

    try:
        text = path.read_text(encoding="utf-8")
        add("file.encoding", "pass", expected="utf-8", actual="utf-8")
    except UnicodeDecodeError as exc:
        add("file.encoding", "fail", expected="utf-8", actual=str(exc))
        text = path.read_text(encoding="utf-8", errors="replace")

    fmt = contract.get("format")
    if fmt == "json":
        try:
            json.loads(text)
            add("format.json", "pass", expected="valid JSON", actual="valid")
        except json.JSONDecodeError as exc:
            add("format.json", "fail", expected="valid JSON", actual=str(exc))
    elif fmt == "markdown":
        heading_level = int(contract.get("heading_level", 1))
        prefix = "#" * heading_level + " "
        has_heading = any(line.startswith(prefix) for line in text.splitlines())
        add("format.markdown", "pass" if has_heading else "fail",
            expected=f"heading level {heading_level}", actual=has_heading)

    min_chars = contract.get("min_chars")
    max_chars = contract.get("max_chars")
    if min_chars is not None or max_chars is not None:
        length = len(text)
        ok = True
        if min_chars is not None and length < int(min_chars):
            ok = False
        if max_chars is not None and length > int(max_chars):
            ok = False
        add("length.range", "pass" if ok else "fail",
            expected=f"{min_chars or 0}..{max_chars or 'inf'} chars", actual=length)

    verdict = "pass" if all(check["status"] == "pass" for check in checks) else "fail"
    return {"file": str(path), "verdict": verdict, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic checks for a file.")
    parser.add_argument("--file", required=True)
    parser.add_argument("--contract", default="{}",
                        help="JSON object or path to a JSON file.")
    parser.add_argument("--within", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    raw = args.contract
    if Path(raw).exists():
        contract = util.read_json(Path(raw), default={})
    else:
        contract = json.loads(raw)
    result = check_file(args.file, contract, args.within)
    if args.out:
        util.write_json(Path(args.out), result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
