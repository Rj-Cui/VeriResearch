"""Shared fixtures for the test suite (2026-11 round 4 de-duplication).

These helpers were copied into 4–6 test files before; keeping one definition
makes a fixture change a one-line edit instead of a shotgun update.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import util  # noqa: E402


def make_claim(text: str, quote: str | None, **overrides) -> dict:
    """A minimal fact claim with deterministic defaults."""
    row = {
        "claim_id": "c1",
        "text": text,
        "value": overrides.pop("value", None),
        "unit": overrides.pop("unit", None),
        "period": overrides.pop("period", None),
        "source_id": overrides.pop("source_id", "s1"),
        "quote": quote,
        "claim_type": overrides.pop("claim_type", "fact"),
    }
    row.update(overrides)
    return row


def make_run(root: Path, snapshots: dict[str, str], *,
             run_id: str = "test", published_at: str | None = None) -> Path:
    """A minimal run folder: snapshots + sources.jsonl + anchored manifest."""
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    (run_dir / "claims").mkdir(exist_ok=True)
    (run_dir / "outputs").mkdir(exist_ok=True)
    published_at = published_at or util.now_iso()
    rows = []
    for source_id, text in snapshots.items():
        rel = f"snapshots/{source_id}.md"
        (run_dir / rel).write_text(text, encoding="utf-8")
        rows.append({
            "source_id": source_id,
            "url": f"https://example.org/{source_id}",
            "final_url": f"https://example.org/{source_id}",
            "fetched_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_bytes(text.encode("utf-8")),
            "snapshot_path": rel,
            "published_at": published_at,
        })
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": run_id,
            "snapshot_hashes": {
                row["source_id"]: row["content_hash"] for row in rows
            },
        },
    )
    return run_dir


def run_audit(tmp: Path, report_text: str, snapshots: dict[str, str],
              *, run_id: str = "test") -> tuple[list[dict], Path, dict]:
    """Audit a synthetic report offline; returns (verified rows, run dir, summary)."""
    run_dir = make_run(tmp, snapshots, run_id=run_id)
    report = tmp / "report.md"
    report.write_text(report_text, encoding="utf-8")
    summary = audit.audit_report(
        report, run_dir, config_mod.load_defaults(),
        allow_fetch=False, llm_mode="none",
    )
    rows = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
    return rows, run_dir, summary


def write_verdicts(path: Path, rows: list[dict]) -> Path:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path
