"""Deterministic claim verification against source snapshots.

This is the first verifier, not the final judge. It checks:
- source exists and was fetched in this run;
- snapshot exists and is non-empty;
- the quote appears in the snapshot (exact or fuzzy);
- the claim's value and period appear in the quote;
- the claim's direction (增长/下降 ...) does not contradict the quote's;
- the claim and quote wording are not obviously different sentences;
- the source is not older than the freshness window;
- the snapshot hash and the url/fetched_at binding are recorded (missing hash
  or binding caps the evidence level at V1; an edited snapshot is not_found).

An independent LLM verifier can be added later. It must not be the writer.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402
from claims import load_claims, write_claims  # noqa: E402


# Verdicts that are not safe to treat as evidence.  `failed` keeps its old
# (backward-compatible) not_found + contradicted definition; `unsafe` is the
# wider gate the CLI and the audit flow should use.
UNSAFE_VERDICTS = (
    "not_found", "contradicted", "partially_supported", "stale", "ambiguous",
)

# Text-overlap thresholds.  These are deliberately conservative: they only flag
# claims whose wording is *clearly* a different sentence, so ordinary rewrites
# (same subject and numbers, different phrasing) are not downgraded.  Calibrate
# them with a benchmark before making them stricter.
MIN_CLAIM_CONTEXT_CHARS = 8   # claim CJK chars (units counted) before wording is compared
MIN_TEXT_OVERLAP = 0.45       # below this share of claim content chars => suspect sentence
MIN_QUOTE_CONTEXT_CHARS = 6   # quote non-numeric chars (CJK+Latin) needed for a numeric claim


def load_sources(run_dir: Path) -> dict[str, dict[str, Any]]:
    rows = util.read_jsonl(run_dir / "sources.jsonl")
    return {str(row.get("source_id")): row for row in rows}



def resolve_snapshot_path(run_dir: Path, source: dict[str, Any]) -> tuple[Path | None, str | None]:
    """Resolve a snapshot path, but only inside <run>/snapshots.

    This blocks both absolute paths and ../ traversal.  The run directory is
    treated as untrusted input because sources.jsonl can be edited or imported.
    """
    rel = str(source.get("snapshot_path") or "").strip()
    if not rel:
        return None, "source has no snapshot"
    snapshots_root = (run_dir / "snapshots").resolve()
    path = (run_dir / rel).resolve()
    try:
        path.relative_to(snapshots_root)
    except ValueError:
        return None, "snapshot path escapes the snapshots directory"
    if not path.is_file():
        return None, "snapshot file is missing"
    return path, None


def read_snapshot_checked(run_dir: Path, source: dict[str, Any]) -> tuple[str, str | None, bool]:
    """Return (text, error, hash_verified) for a source snapshot.

    The recorded sha256 is re-computed from the file on disk.  A mismatch means
    the evidence was changed after the run and must not be treated as valid.
    Missing hashes are tolerated for older runs but reported as unverified.
    """
    path, error = resolve_snapshot_path(run_dir, source)
    if error or path is None:
        return "", error or "snapshot unavailable", False
    data = path.read_bytes()
    actual_hash = util.sha256_bytes(data)
    expected_hash = str(source.get("content_hash") or "").strip()
    hash_verified = False
    if expected_hash and expected_hash != "sha256:" + ("0" * 64):
        if expected_hash != actual_hash:
            return (
                "",
                f"snapshot hash mismatch (recorded {expected_hash[:20]}..., actual {actual_hash[:20]}...)",
                False,
            )
        hash_verified = True
    return data.decode("utf-8", errors="replace"), None, hash_verified


def read_snapshot(run_dir: Path, source: dict[str, Any]) -> str:
    """Backward-compatible text reader; verification uses read_snapshot_checked."""
    text, _error, _verified = read_snapshot_checked(run_dir, source)
    return text


def _period_present(period: str | None, quote: str) -> bool:
    if not period:
        return True
    period = str(period).strip()
    if not period:
        return True
    if util.value_in_text(period, quote):
        return True
    for suffix in ("年度", "年"):
        if period.endswith(suffix):
            base = period[: -len(suffix)].strip()
            if base and util.value_in_text(base, quote):
                return True
    return False


def _unit_present(unit: str, quote: str) -> bool:
    """Treat 亿元/亿 and 万人/万 as the same unit when the quote omits 元/人."""
    if not unit:
        return True
    if unit in quote:
        return True
    variants = {unit}
    for suffix in ("元", "人", "个", "部", "种", "家", "台", "次"):
        if unit.endswith(suffix) and len(unit) > len(suffix):
            variants.add(unit[: -len(suffix)])
    return any(variant and variant in quote for variant in variants)


def _source_status_code(source: dict[str, Any]) -> int | None:
    """Return the recorded HTTP status as int, or None when it is unknown.

    None, "", "n/a", "null", "-" and any non-numeric value mean "the fetch did
    not record a real status"; that is reported as unknown, not silently
    treated as 200 and not treated as a failure.
    """
    status = source.get("status")
    if status is None or isinstance(status, bool):
        return None
    text = str(status).strip()
    if not text or text.lower() in {"n/a", "na", "none", "null", "unknown", "-"}:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _proof_level(snapshot_hash_verified: bool, source_bound: bool) -> str:
    """Evidence level for a confirmed verdict: V2 only with a verified chain."""
    return "V2" if snapshot_hash_verified and source_bound else "V1"


def _bound_missing(source: dict[str, Any]) -> list[str]:
    """Which of url / fetched_at are missing from the source record."""
    missing: list[str] = []
    if not str(source.get("url") or "").strip():
        missing.append("url")
    if not str(source.get("fetched_at") or "").strip():
        missing.append("fetched_at")
    return missing


def verify_claim(claim: dict[str, Any], sources: dict[str, dict[str, Any]],
                 snapshots: dict[str, str], config: dict[str, Any],
                 snapshot_errors: dict[str, str] | None = None,
                 hash_verified: dict[str, bool] | None = None) -> dict[str, Any]:
    result = dict(claim)
    result["checked_by"] = "deterministic-verifier"
    result["checked_at"] = util.now_iso()
    result["snapshot_hash_verified"] = False
    result["source_bound"] = False
    result["quote_ratio"] = 0.0
    result["quote_match"] = "none"
    result["text_overlap"] = 0.0

    if result.get("claim_type") == "inference":
        result["verdict"] = "inference"
        result["confidence"] = "high"
        result["evidence_level"] = "inference"
        result.setdefault("notes", "inference; no source required")
        return result

    source_id = str(result.get("source_id") or "")
    quote = str(result.get("quote") or "")
    if not source_id:
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = "fact without source_id"
        return result
    source = sources.get(source_id)
    if not source:
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = f"source {source_id} not found in sources.jsonl"
        return result
    if not source.get("snapshot_path"):
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = "source has no snapshot"
        return result
    if snapshot_errors and snapshot_errors.get(source_id):
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = snapshot_errors[source_id]
        return result

    status_code = _source_status_code(source)
    if status_code is not None and status_code >= 400:
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = f"source fetch status {status_code}"
        return result

    snapshot = snapshots.get(source_id, "")
    if not snapshot.strip():
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = "snapshot missing or empty"
        return result
    if not quote.strip():
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = "fact without quote"
        return result

    min_ratio = float(config.get("verification", {}).get("min_quote_ratio", 0.9))
    ratio = util.quote_ratio(quote, snapshot)
    result["quote_ratio"] = round(ratio, 4)
    result["quote_match"] = (
        "exact" if ratio >= 0.995 else "fuzzy" if ratio >= min_ratio else "none"
    )
    if ratio < min_ratio:
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = f"quote not found in snapshot (ratio={ratio:.3f})"
        return result

    result["snapshot_hash_verified"] = bool((hash_verified or {}).get(source_id, False))
    missing_bound = _bound_missing(source)
    result["source_bound"] = not missing_bound

    # Notes that apply to every later outcome are collected first so a
    # contradicted/stale verdict keeps the hash/binding warnings too.
    notes: list[str] = []
    if not result["snapshot_hash_verified"]:
        notes.append("snapshot hash not verified")
    if missing_bound:
        notes.append("source missing " + "/".join(missing_bound))
    if status_code is None:
        notes.append("fetch status unknown")

    claim_text = str(result.get("text") or "")
    claim_chars = util.content_chars(claim_text)
    quote_chars = util.content_chars(quote)
    if claim_chars and quote_chars:
        result["text_overlap"] = round(util.text_overlap(claim_text, quote), 4)
    else:
        # No comparable content characters: either the pair is cross-language
        # (Chinese claim + English quote) or only numbers/units are left.  In
        # both cases character overlap cannot measure "same sentence", so keep
        # the conservative default instead of silently downgrading a rewrite.
        result["text_overlap"] = 1.0
        if (util.cjk_char_count(claim_text) > 0) != (util.cjk_char_count(quote) > 0):
            notes.append("text_overlap skipped: language mismatch")

    # Deterministic semantic conflict: opposite direction words are enough to
    # reject the claim even when every number matches.
    conflict = util.direction_conflict(claim_text, quote)
    if conflict:
        claim_direction, quote_direction = conflict
        result["verdict"] = "contradicted"
        result["confidence"] = "high"
        # An evidence level describes *supporting* evidence; a contradicted
        # claim has evidence against it, so no level is assigned.
        result["evidence_level"] = None
        result["notes"] = "; ".join(
            [f"direction conflict: claim={claim_direction} vs quote={quote_direction}"]
            + notes
        )
        return result

    # A quote with almost no non-numeric text cannot support a numeric claim.
    # CJK and Latin letters both count, so an English quote is never mistaken
    # for a short one.
    if (
        util.numeric_tokens(claim_text)
        and util.meaningful_char_count(quote) < MIN_QUOTE_CONTEXT_CHARS
    ):
        result["verdict"] = "not_found"
        result["confidence"] = "low"
        result["notes"] = "; ".join(["引文过短，无法支撑断言"] + notes)
        return result

    issues: list[str] = []
    if not util.value_in_text(result.get("value"), quote):
        issues.append("value not in quote")
    if not _period_present(result.get("period"), quote):
        issues.append("period not in quote")
    unit = str(result.get("unit") or "").strip()
    # The quote may write the unit in Chinese (百分之三十) or with a symbol (30%).
    if unit and not _unit_present(unit, util.normalize_chinese_numbers(quote)):
        issues.append("unit not in quote")
    missing = util.missing_numbers(result.get("text"), quote)
    if missing:
        issues.append("claim numbers not in quote: " + ", ".join(missing))
    scope = str(result.get("scope") or "").strip()
    if scope and scope not in quote:
        notes.append("scope not explicit in quote")
    # Statistical scope: 规模以上 / 重点平台 / 上市公司 / 样本 … narrow what the
    # number measures.  A claim that omits a narrowing qualifier over-generalises.
    for problem in util.scope_mismatch(str(result.get("text") or ""), quote):
        issues.append(problem)

    # Wording check: only for claims with enough real text, and only below the
    # conservative threshold, so rewrites with the same subject stay supported.
    overlap_note = None
    if (
        util.cjk_char_count(claim_text) >= MIN_CLAIM_CONTEXT_CHARS
        and result["text_overlap"] < MIN_TEXT_OVERLAP
    ):
        overlap_note = "引文与断言用词差异过大，可能不是同一句话"

    # A claim that says «did not grow» is not proven by a quote that says
    # «declined»: the negation is flipped for direction comparison, but the
    # quote does not mirror it, so support cannot be confirmed deterministically.
    negation_note = None
    if util.direction_negation_mismatch(claim_text, quote):
        negation_note = "claim direction is negated but the quote states it plainly"

    published = util.parse_date(source.get("published_at"))
    freshness = int(config.get("freshness_months", 18))
    if published is None:
        notes.append("published_at missing; freshness unchecked")
    elif util.month_diff(published, datetime.now()) > freshness:
        result["verdict"] = "stale"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
        result["notes"] = "; ".join([f"source older than {freshness} months"] + notes)
        return result

    if issues:
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
    elif overlap_note:
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
    elif negation_note:
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
    elif ratio >= 0.995:
        result["verdict"] = "supported"
        result["confidence"] = "high"
        result["evidence_level"] = _proof_level(
            result["snapshot_hash_verified"], result["source_bound"]
        )
    else:
        result["verdict"] = "supported"
        result["confidence"] = "medium"
        result["evidence_level"] = _proof_level(
            result["snapshot_hash_verified"], result["source_bound"]
        )
        notes.append(f"fuzzy quote match (ratio={ratio:.3f})")
    result["notes"] = "; ".join(
        issues
        + ([overlap_note] if overlap_note else [])
        + ([negation_note] if negation_note else [])
        + notes
    ) or None
    return result


def citation_coverage(report_path: Path, claims: list[dict[str, Any]]) -> dict[str, Any]:
    """How many claims are cited in the report *narrative*.

    Generated tables are excluded on purpose: the renderer writes one ``[cN]``
    per row into the evidence table, so scanning the whole file always reports
    100% coverage and proves nothing.
    """
    if not report_path.exists():
        return {"report": None, "cited": [], "missing_claims": [], "uncited_claims": []}
    narrative_lines = []
    for line in report_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            continue  # generated evidence table
        if stripped.startswith("#") and any(
            keyword in stripped
            for keyword in ("事实与证据", "未通过核查", "证据不足", "来源", "边界", "核查摘要")
        ):
            continue
        narrative_lines.append(line)
    text = "\n".join(narrative_lines)
    cited = re.findall(r"\[(c[0-9]+(?:-[0-9]+)?)\]", text)
    cited_unique = sorted(set(cited), key=lambda value: (len(value), value))
    claim_ids = {str(claim["claim_id"]) for claim in claims}
    missing = sorted(set(cited_unique) - claim_ids)
    uncited = sorted(claim_ids - set(cited_unique))
    return {
        "report": str(report_path),
        "cited": cited_unique,
        "missing_claims": missing,
        "uncited_claims": uncited,
        "scope": "narrative-only (generated tables excluded)",
    }


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("|", "\\|").replace("\n", "<br>")


def _markdown_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| ID | Claim | Verdict | Level | Source | Quote |",
        "|---|---|---|---|---|---|",
    ]
    for claim in rows:
        lines.append(
            f"| {_md_cell(claim.get('claim_id'))} | {_md_cell(claim.get('text'))} | "
            f"{_md_cell(claim.get('verdict'))} | {_md_cell(claim.get('evidence_level') or '-')} | "
            f"{_md_cell(claim.get('source_id') or '-')} | "
            f"{_md_cell(str(claim.get('quote') or '')[:180])} |"
        )
    return "\n".join(lines)


def source_independence(sources: list[dict[str, Any]],
                        claims: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize whether the evidence pack relies on one voice.

    This does not prove independence; it surfaces the obvious case where many
    claims point at one domain/publisher or identical snapshots.
    """
    domains: dict[str, list[str]] = {}
    publishers: dict[str, list[str]] = {}
    hashes: dict[str, list[str]] = {}
    for source in sources:
        sid = str(source.get("source_id") or "")
        url = str(source.get("final_url") or source.get("url") or "")
        domain = urllib.parse.urlparse(url).netloc.lower() or "unknown"
        domains.setdefault(domain, []).append(sid)
        publisher = str(source.get("publisher") or domain or "unknown")
        publishers.setdefault(publisher, []).append(sid)
        content_hash = str(source.get("content_hash") or "")
        if content_hash and content_hash != "sha256:" + ("0" * 64):
            hashes.setdefault(content_hash, []).append(sid)
    citations: dict[str, int] = {}
    for claim in claims:
        sid = str(claim.get("source_id") or "")
        if sid:
            citations[sid] = citations.get(sid, 0) + 1
    duplicate_hashes = {
        content_hash: sids for content_hash, sids in hashes.items() if len(sids) > 1
    }
    return {
        "unique_sources": len(sources),
        "unique_domains": len(domains),
        "unique_publishers": len(publishers),
        "duplicate_content_groups": duplicate_hashes,
        "citations_per_source": citations,
        "single_source_warning": len(domains) <= 1 and len(claims) > 1,
    }


def verify_all(run_dir: str | Path, config: dict[str, Any],
               claims_path: str | Path | None = None,
               report_path: str | Path | None = None) -> dict[str, Any]:
    run_dir = Path(run_dir)
    claims_path = Path(claims_path) if claims_path else run_dir / "claims" / "claims.jsonl"
    if not claims_path.exists():
        raise SystemExit(f"claims not found: {claims_path}")
    claims = load_claims(claims_path)
    sources = load_sources(run_dir)
    snapshots: dict[str, str] = {}
    snapshot_errors: dict[str, str] = {}
    hash_verified: dict[str, bool] = {}
    for sid, source in sources.items():
        text, error, verified_hash = read_snapshot_checked(run_dir, source)
        snapshots[sid] = text
        hash_verified[sid] = verified_hash
        if error:
            snapshot_errors[sid] = error

    # Second copy of the hash root: the manifest is written at fetch time, so a
    # ledger edited afterwards shows up as a mismatch here.
    manifest = util.read_json(run_dir / "manifest.json", default={}) or {}
    anchored = manifest.get("snapshot_hashes") or {}
    anchor_status: dict[str, str] = {}
    for sid, source in sources.items():
        recorded = str(source.get("content_hash") or "").strip()
        if not anchored:
            anchor_status[sid] = "run-not-anchored"
        elif sid not in anchored:
            anchor_status[sid] = "source-not-anchored"
        elif str(anchored[sid]) != recorded:
            anchor_status[sid] = "ledger-mismatch"
            snapshot_errors.setdefault(
                sid,
                "sources.jsonl hash differs from the manifest anchor "
                "(ledger edited after fetch)",
            )
        else:
            anchor_status[sid] = "anchored"
    anchor_summary = {
        "anchored": sorted(sid for sid, state in anchor_status.items() if state == "anchored"),
        "unanchored": sorted(
            sid for sid, state in anchor_status.items() if state != "anchored"
        ),
        "mismatched": sorted(
            sid for sid, state in anchor_status.items() if state == "ledger-mismatch"
        ),
    }

    verified = [
        verify_claim(claim, sources, snapshots, config, snapshot_errors, hash_verified)
        for claim in claims
    ]

    # Duplicate content is not independent corroboration: two URLs that serve the
    # same bytes must not let a claim look better supported than it is.
    duplicate_of: dict[str, str] = {}
    first_by_hash: dict[str, str] = {}
    for source in sources.values():
        sid = str(source.get("source_id") or "")
        content_hash = str(source.get("content_hash") or "")
        if not sid or not content_hash or content_hash == "sha256:" + ("0" * 64):
            continue
        if content_hash in first_by_hash:
            duplicate_of[sid] = first_by_hash[content_hash]
        else:
            first_by_hash[content_hash] = sid
    for claim in verified:
        sid = str(claim.get("source_id") or "")
        first = duplicate_of.get(sid)
        if not first:
            continue
        claim["duplicate_of"] = first
        note = f"source content duplicates {first}; not independent corroboration"
        claim["notes"] = f"{claim['notes']}; {note}" if claim.get("notes") else note
        if claim.get("evidence_level") in ("V2", "V3"):
            claim["evidence_level"] = "V1"
    out_claims = run_dir / "claims" / "claims.verified.jsonl"
    write_claims(out_claims, verified)

    counts: dict[str, int] = {}
    for claim in verified:
        counts[claim["verdict"]] = counts.get(claim["verdict"], 0) + 1
    failed = int(counts.get("not_found", 0)) + int(counts.get("contradicted", 0))
    # Backward compatible: `failed` stays not_found + contradicted.  `unsafe` is
    # the wider gate (also counts partially_supported/stale/ambiguous) and is
    # what the CLI and the audit entry point use to decide whether to pass.
    unsafe_counts = {
        verdict: int(counts.get(verdict, 0))
        for verdict in UNSAFE_VERDICTS
        if int(counts.get(verdict, 0))
    }
    unsafe = sum(unsafe_counts.values())
    report = report_path or run_dir / "outputs" / "report.md"
    coverage = citation_coverage(Path(report), verified)
    independence = source_independence(list(sources.values()), verified)

    summary = {
        "run": str(run_dir),
        "claims": len(verified),
        "counts": counts,
        "failed": failed,
        "unsafe": unsafe,
        "coverage": coverage,
        "independence": independence,
        "snapshot_errors": snapshot_errors,
        "manifest_anchors": anchor_summary,
        "duplicate_sources": duplicate_of,
        "claims_path": str(out_claims),
    }
    util.write_json(run_dir / "outputs" / "verification.json", summary)
    (run_dir / "outputs").mkdir(parents=True, exist_ok=True)
    (run_dir / "outputs" / "verification.md").write_text(
        "# Verification\n\n"
        f"- Claims: {len(verified)}\n"
        f"- Counts: {json.dumps(counts, ensure_ascii=False)}\n"
        f"- Failed: {failed}\n"
        f"- Unsafe: {unsafe} (failed + partially_supported + stale + ambiguous)\n"
        f"- Unsafe by verdict: {json.dumps(unsafe_counts, ensure_ascii=False)}\n"
        f"- Citation coverage: {json.dumps(coverage, ensure_ascii=False)}\n"
        f"- Source independence: {json.dumps(independence, ensure_ascii=False)}\n"
        f"- Manifest anchors: anchored={len(anchor_summary['anchored'])}"
        f" unanchored={len(anchor_summary['unanchored'])}"
        f" mismatched={len(anchor_summary['mismatched'])}\n"
        + (f"- Snapshot errors: {json.dumps(snapshot_errors, ensure_ascii=False)}\n"
           if snapshot_errors else "")
        + "\n"
        + _markdown_table(verified)
        + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify claims against snapshots.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--claims", default=None)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    import config as config_mod
    run_dir = workspace.find_run(args.run)
    summary = verify_all(run_dir, config_mod.resolve(), args.claims, args.report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("unsafe", summary.get("failed", 0)) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
