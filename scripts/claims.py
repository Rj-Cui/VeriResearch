"""Claim ledger: load, normalize, validate, and write claims."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402

VERDICTS = {
    "pending", "supported", "partially_supported", "contradicted",
    "not_found", "stale", "inference", "ambiguous",
}


def load_claims(path: str | Path) -> list[dict[str, Any]]:
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        return [dict(item) for item in data]
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def normalize_claim(raw: dict[str, Any], index: int) -> dict[str, Any]:
    claim = dict(raw)
    claim.setdefault("claim_id", f"c{index}")
    claim.setdefault("text", "")
    claim.setdefault("value", None)
    claim.setdefault("unit", None)
    claim.setdefault("period", None)
    claim.setdefault("scope", None)
    claim.setdefault("source_id", None)
    claim.setdefault("quote", None)
    claim.setdefault("claim_type", "fact")
    claim.setdefault("verdict", "pending")
    claim.setdefault("confidence", None)
    claim.setdefault("checked_by", None)
    claim.setdefault("checked_at", None)
    claim.setdefault("notes", None)
    if claim["claim_type"] not in ("fact", "inference"):
        claim["claim_type"] = "fact"
    if claim["verdict"] not in VERDICTS:
        claim["verdict"] = "pending"
    return claim


def normalize_claims(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    claims = [normalize_claim(row, index) for index, row in enumerate(rows, start=1)]
    seen: set[str] = set()
    for claim in claims:
        base = str(claim["claim_id"])
        candidate = base
        suffix = 2
        while candidate in seen:
            candidate = f"{base}-{suffix}"
            suffix += 1
        claim["claim_id"] = candidate
        seen.add(candidate)
    return claims


def validate_claims(claims: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for claim in claims:
        cid = claim.get("claim_id")
        if not str(claim.get("text") or "").strip():
            warnings.append(f"{cid}: empty text")
        if claim.get("claim_type") == "fact":
            if not claim.get("source_id"):
                warnings.append(f"{cid}: fact without source_id")
            if not claim.get("quote"):
                warnings.append(f"{cid}: fact without quote")
    return warnings


def write_claims(path: str | Path, claims: list[dict[str, Any]]) -> None:
    util.write_jsonl(Path(path), claims)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load and normalize a claim ledger.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    run_dir = workspace.find_run(args.run)
    rows = load_claims(args.input)
    claims = normalize_claims(rows)
    warnings = validate_claims(claims)
    out = Path(args.out) if args.out else run_dir / "claims" / "claims.jsonl"
    write_claims(out, claims)
    print(json.dumps({
        "run": str(run_dir),
        "claims": len(claims),
        "warnings": warnings,
        "out": str(out),
    }, ensure_ascii=False, indent=2))
    return 1 if any("empty" in warning for warning in warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
