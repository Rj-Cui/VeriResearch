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
import unicodedata
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import glossary  # noqa: E402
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
SHORT_CLAIM_MIN_OVERLAP = 0.8  # short claims are compared strictly: no free pass
MIN_QUOTE_CONTEXT_CHARS = 6   # quote non-numeric chars (CJK+Latin) needed for a numeric claim

# Year/month/day tokens are dates, not measurement units (see _date_like_claim).
_DATE_UNITS = frozenset({"年", "月", "日", "号"})

# Cross-language statements (Chinese claim + English quote) have no number to
# anchor on, so the only deterministic semantic check left is polarity: a claim
# that asserts X must not be "supported" by a sentence that denies X.
_CN_NEGATION_RE = re.compile(r"(?:不|未|没|无|非|禁止|停止|无法|没有)")
_EN_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|never|no longer|without|cannot|can't|isn't|aren't|wasn't|"
    r"weren't|doesn't|don't|didn't|fails? to|unable to)\b"
)


def _cannot_audit(message: str) -> None:
    """Report an un-auditable run and exit with the CLI's "cannot audit" rc=2.

    Mirrors ``audit.CannotAudit``: a readable one-line error on stderr instead of
    a JSONDecodeError traceback, and one exit code for both entry points
    (``python scripts/verify.py`` and ``vr verify``).  Raising SystemExit keeps
    ``verify_all``'s dict return contract for every *auditable* run; run.py
    already treats a SystemExit from verify_all as "nothing to verify".
    """
    print(f"[verify] cannot audit: {message}", file=sys.stderr)
    raise SystemExit(2)


def load_sources(run_dir: Path) -> dict[str, dict[str, Any]]:
    path = run_dir / "sources.jsonl"
    try:
        rows = util.read_jsonl(path)
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        _cannot_audit(f"invalid JSON in {path}: {exc}")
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
    """Treat 亿元/亿 and 万人/万 as the same unit when the quote omits 元/人.

    Both sides are NFKC-normalised first, so the ASCII percent sign and the
    full-width ％ compare equal: a normal citation written with ％ used to be
    downgraded by a bogus "unit not in quote" issue.
    """
    unit = unicodedata.normalize("NFKC", str(unit or "")).strip()
    quote = unicodedata.normalize("NFKC", str(quote or ""))
    if not unit:
        return True
    if unit in quote:
        return True
    variants = {unit}
    for suffix in ("元", "人", "个", "部", "种", "家", "台", "次"):
        if unit.endswith(suffix) and len(unit) > len(suffix):
            variants.add(unit[: -len(suffix)])
    return any(variant and variant in quote for variant in variants)


_UNKNOWN_STATUS_VALUES = {"n/a", "na", "none", "null", "unknown", "-"}


def _parse_status(source: dict[str, Any]) -> tuple[int | None, bool]:
    """Return (recorded HTTP status or None, malformed?).

    None, "", "n/a", "null", "-" and any non-numeric value mean "the fetch did
    not record a real status".  The distinction matters for the source binding:
    an explicit unknown ("n/a") is a fetch that recorded no status, while a
    garbage value ("OK 200") is a malformed ledger field and caps evidence at V1.
    """
    status = source.get("status")
    if status is None or isinstance(status, bool):
        return None, False
    text = str(status).strip()
    if not text or text.lower() in _UNKNOWN_STATUS_VALUES:
        return None, False
    try:
        return int(float(text)), False
    except (TypeError, ValueError):
        return None, True


def _source_status_code(source: dict[str, Any]) -> int | None:
    """Return the recorded HTTP status as int, or None when it is unknown."""
    return _parse_status(source)[0]


def _is_http_url(url: Any) -> bool:
    """True only for a real http(s) URL with a host."""
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _proof_level(snapshot_hash_verified: bool, source_bound: bool,
                 anchor_state: str = "anchored") -> str:
    """Evidence level for a confirmed verdict: V2 only with a verified chain.

    The chain is: snapshot hash matches, url/fetched_at binding recorded, AND
    the ledger hash is still equal to the manifest anchor written at fetch
    time.  ``run-not-anchored`` (no manifest / no ``snapshot_hashes``) is the
    common tamper case and caps the level at V1.
    """
    if snapshot_hash_verified and source_bound and anchor_state == "anchored":
        return "V2"
    return "V1"


def _bound_missing(source: dict[str, Any], status_malformed: bool = False) -> list[str]:
    """Which url / fetched_at / status fields are missing or malformed.

    A binding only counts when the recorded values have the right shape: an url
    that is not an http(s) URL (e.g. "example.org/a", "javascript:...") or a
    garbage status ("OK 200") used to pass as a bound evidence chain and could
    reach V2.  It is treated as missing instead, which caps the level at V1.
    """
    missing: list[str] = []
    if not _is_http_url(source.get("url")):
        missing.append("url")
    if not str(source.get("fetched_at") or "").strip():
        missing.append("fetched_at")
    if status_malformed:
        missing.append("status")
    return missing


# A date such as 2024年 / 2024年7月 / 2024年7月15日 states the claim's period,
# not a quantity the claim asserts about the quote; the period is checked
# separately by ``_period_present``.
_PERIOD_TOKEN_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*年(?:\s*\d{1,2}\s*月)?(?:\s*\d{1,2}\s*日)?"
)


def _date_like_claim(claim: dict[str, Any]) -> bool:
    """True when value+unit is a year/month token ("2029" + "年"), not a quantity."""
    unit = str(claim.get("unit") or "").strip()
    if unit not in ("年", "月", "日", "号"):
        return False
    try:
        number = float(claim.get("value"))
    except (TypeError, ValueError):
        return False
    return 1000 <= number <= 2100


def _claim_numbers_in_quote(claim: dict[str, Any], quote: str) -> bool:
    """True when the claim states no number, or every number is in the quote.

    The contradicted early return must only fire on evidence *against this
    claim*.  A quote about a different metric can contain the opposite direction
    word while missing the claim's number ("claim: 营收增长30%" vs "quote:
    净利润下降10%") and used to be reported contradicted/high; that is an
    unrelated sentence, so it must fall through to the number checks
    (partially_supported) instead.
    """
    text = _PERIOD_TOKEN_RE.sub(
        " ", unicodedata.normalize("NFKC", str(claim.get("text") or ""))
    )
    numbers = {
        number
        for number in (
            util.canonical_number(token) for token in util.numeric_tokens(text)
        )
        if number is not None
    }
    value = claim.get("value")
    if value is not None and str(value).strip():
        number = util.canonical_number(str(value).strip())
        if number is not None:
            numbers.add(number)
    if not numbers:
        return True
    quote_numbers = {
        number
        for number in (
            util.canonical_number(token) for token in util.numeric_tokens(quote)
        )
        if number is not None
    }
    return numbers <= quote_numbers


def verify_claim(claim: dict[str, Any], sources: dict[str, dict[str, Any]],
                 snapshots: dict[str, str], config: dict[str, Any],
                 snapshot_errors: dict[str, str] | None = None,
                 hash_verified: dict[str, bool] | None = None,
                 anchor_states: dict[str, str] | None = None,
                 auto_claim_id: str | None = None) -> dict[str, Any]:
    """Public entry point: run the deterministic checks for one claim.

    A ledger row without ``claim_id`` cannot be cited or rendered: it used to
    crash ``citation_coverage`` with KeyError.  Callers pass a ledger-position
    based ``auto_claim_id`` (``c-auto-N``) and the row keeps it plus a note, so
    the fallback is stable across runs and the verdict is never dropped.
    """
    result = _verify_claim_impl(
        claim, sources, snapshots, config, snapshot_errors, hash_verified,
        anchor_states,
    )
    if not str((claim or {}).get("claim_id") or "").strip():
        fallback = str(auto_claim_id or "c-auto-?")
        result["claim_id"] = fallback
        note = f"claim_id missing; assigned {fallback}"
        result["notes"] = f"{result['notes']}; {note}" if result.get("notes") else note
    return result


def _terminal_not_found(result: dict[str, Any], note: str) -> dict[str, Any]:
    result["verdict"] = "not_found"
    result["confidence"] = "low"
    result["notes"] = note
    return result


def _stage_claim_shape(result: dict[str, Any]) -> dict[str, Any] | None:
    """Inference and empty-claim early exits (terminal result or None)."""
    if result.get("claim_type") == "inference":
        result["verdict"] = "inference"
        result["confidence"] = "high"
        result["evidence_level"] = "inference"
        result.setdefault("notes", "inference; no source required")
        return result
    # An empty claim used to pass every check (it has no number/unit/period to
    # contradict and text_overlap returns 1.0 for "no content") and came out as
    # supported/high.  There is nothing to support: report not_found + note.
    if not str(result.get("text") or "").strip():
        return _terminal_not_found(result, "empty claim text (nothing to verify)")
    return None


def _stage_source(result: dict[str, Any], sources: dict[str, dict[str, Any]],
                  snapshots: dict[str, str],
                  snapshot_errors: dict[str, str] | None) -> tuple[
                      dict[str, Any] | None, dict[str, Any] | None, str,
                      tuple[int | None, bool]]:
    """Resolve source/snapshot/quote presence and the recorded HTTP status.

    Returns ``(terminal_result, source, snapshot, (status_code, malformed))``.
    """
    source_id = str(result.get("source_id") or "")
    if not source_id:
        return _terminal_not_found(result, "fact without source_id"), None, "", (None, False)
    source = sources.get(source_id)
    if not source:
        return _terminal_not_found(
            result, f"source {source_id} not found in sources.jsonl"
        ), None, "", (None, False)
    if not source.get("snapshot_path"):
        return _terminal_not_found(result, "source has no snapshot"), None, "", (None, False)
    if snapshot_errors and snapshot_errors.get(source_id):
        return _terminal_not_found(result, snapshot_errors[source_id]), None, "", (None, False)
    status_code, status_malformed = _parse_status(source)
    if status_code is not None and status_code >= 400:
        return _terminal_not_found(
            result, f"source fetch status {status_code}"
        ), None, "", (None, False)
    snapshot = snapshots.get(source_id, "")
    if not snapshot.strip():
        return _terminal_not_found(result, "snapshot missing or empty"), None, "", (None, False)
    if not str(result.get("quote") or "").strip():
        return _terminal_not_found(result, "fact without quote"), None, "", (None, False)
    return None, source, snapshot, (status_code, status_malformed)


def _stage_quote(result: dict[str, Any], quote: str, snapshot: str,
                 config: dict[str, Any]) -> tuple[dict[str, Any] | None, float]:
    """Quote ratio / quote_match; below ``min_quote_ratio`` is terminal."""
    min_ratio = float(config.get("verification", {}).get("min_quote_ratio", 0.9))
    ratio = util.quote_ratio(quote, snapshot)
    result["quote_ratio"] = round(ratio, 4)
    # "exact" must mean "the quote is really a contiguous slice of the snapshot
    # (whitespace/markdown normalisation only)".  ``quote_ratio`` returns 1.0
    # only for a normalised substring; anything below that is a *near* match and
    # must not be advertised as verbatim -- a 244-char paragraph with one number
    # rewritten still scores 0.996 and used to be labelled exact + supported.
    result["quote_match"] = (
        "exact" if ratio >= 1.0 else "fuzzy" if ratio >= min_ratio else "none"
    )
    if ratio < min_ratio:
        return _terminal_not_found(
            result, f"quote not found in snapshot (ratio={ratio:.3f})"
        ), ratio
    return None, ratio


def _stage_binding(result: dict[str, Any], source: dict[str, Any],
                   hash_verified: dict[str, bool] | None,
                   anchor_states: dict[str, str] | None,
                   status_code: int | None,
                   status_malformed: bool) -> tuple[list[str], str]:
    """Hash/binding/anchor notes plus text_overlap. Returns (notes, anchor_state)."""
    source_id = str(result.get("source_id") or "")
    result["snapshot_hash_verified"] = bool((hash_verified or {}).get(source_id, False))
    missing_bound = _bound_missing(source, status_malformed)
    result["source_bound"] = not missing_bound
    anchor_state = (anchor_states or {}).get(source_id, "run-not-anchored")

    # Notes that apply to every later outcome are collected first so a
    # contradicted/stale verdict keeps the hash/binding warnings too.
    notes: list[str] = []
    if not result["snapshot_hash_verified"]:
        notes.append("snapshot hash not verified")
    if missing_bound:
        notes.append("source missing " + "/".join(missing_bound))
    if "url" in missing_bound and str(source.get("url") or "").strip():
        notes.append("url is not http(s)")
    if status_malformed:
        notes.append("fetch status malformed (not a number)")
    elif status_code is None:
        notes.append("fetch status unknown")
    if anchor_state != "anchored":
        notes.append(
            f"ledger not anchored in manifest ({anchor_state}); evidence capped at V1"
        )

    claim_text = str(result.get("text") or "")
    quote = str(result.get("quote") or "")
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
    return notes, anchor_state


def _stage_direction(result: dict[str, Any], notes: list[str]) -> dict[str, Any] | None:
    """Contradicted / ambiguous-direction early exits."""
    claim_text = str(result.get("text") or "")
    quote = str(result.get("quote") or "")
    # Deterministic semantic conflict: opposite direction words reject the claim
    # even when every number matches.  Only when the quote contains the claim's
    # number(s) (or the claim states none): otherwise the quote is about a
    # different metric and the direction word alone is not evidence against it.
    conflict = util.direction_conflict(claim_text, quote)
    if conflict and _claim_numbers_in_quote(result, quote):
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

    # The quote states both directions (e.g. "营收增长30%，净利润下降10%").  The
    # wayward claim cannot be confirmed deterministically from such a quote, so
    # downgrade instead of falling through to "supported" (the pre-fix bug: a
    # mixed quote disabled the direction check entirely).
    if util.direction_ambiguous(claim_text, quote):
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
        result["notes"] = "; ".join(
            ["引文同时出现相反方向，方向无法确定性确认"] + notes
        )
        return result
    return None


def _stage_short_quote(result: dict[str, Any], notes: list[str]) -> dict[str, Any] | None:
    """A quote with almost no non-numeric text cannot support a numeric claim."""
    claim_text = str(result.get("text") or "")
    quote = str(result.get("quote") or "")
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
    return None


def _stage_cross_language(result: dict[str, Any],
                          notes: list[str]) -> dict[str, Any] | None:
    """Contradict a cross-language *statement* on a glossary-backed polarity flip.

    "free-threaded 模式默认启用" (asserts enabled) must not survive a sentence that
    says "not enabled by default": two glossary terms (默认/enabled) plus opposite
    polarity is enough to call it contradicted.  Without two term matches this
    stage abstains (the soft check in ``_stage_issues`` asks for V3 review).
    """
    quote = str(result.get("quote") or "")
    claim_text = str(result.get("text") or "")
    quote_audit = result.get("audit") or {}
    if (
        not quote
        or str(result.get("quote_origin") or quote_audit.get("quote_origin") or "") != "lexical"
        or util.numeric_tokens(claim_text)
        or not util.cjk_char_count(claim_text)
        or util.cjk_char_count(quote)
    ):
        return None
    terms = glossary.match_terms(claim_text, quote)
    if len(terms) < 2:
        return None
    claim_negated = bool(_CN_NEGATION_RE.search(claim_text))
    quote_negated = bool(_EN_NEGATION_RE.search(quote))
    if claim_negated == quote_negated:
        return None
    result["verdict"] = "contradicted"
    result["confidence"] = "high"
    # Evidence against a claim gets no level, same rule as direction conflicts.
    result["evidence_level"] = None
    result["notes"] = "; ".join([
        "cross-language polarity mismatch "
        f"(glossary terms: {'/'.join(terms)})"
    ] + notes)
    return result


def _stage_issues(result: dict[str, Any], notes: list[str],
                  quote: str) -> tuple[list[str], str | None, str | None]:
    """Collect deterministic issues + wording/negation notes (no early exit)."""
    claim_text = str(result.get("text") or "")
    issues: list[str] = []
    # The quote was localized around the claim's number.  If audit.py found the
    # only matching sentence to be about a *different entity* (A公司 vs C公司),
    # the numbers agree but the support does not: never call that "supported".
    quote_audit = result.get("audit") or {}
    if quote_audit.get("quote_subject_mismatch"):
        issues.append(
            "quote is about a different entity than the claim "
            f"(subject score {quote_audit.get('quote_subject_score', 0)})"
        )
    # Cross-language statements: the deterministic layer can only prove the
    # *contradicting* case (glossary-backed opposite polarity).  Positive support
    # needs semantics the glossary does not provide, so it stays
    # partially_supported and is routed to the V3/host review.
    if (
        quote
        and str(result.get("quote_origin") or quote_audit.get("quote_origin") or "") == "lexical"
        and not util.numeric_tokens(claim_text)
        and util.cjk_char_count(claim_text) > 0
        and util.cjk_char_count(quote) == 0
    ):
        terms = glossary.match_terms(claim_text, quote)
        issues.append(
            "cross-language statement; needs semantic review "
            f"(glossary terms: {'/'.join(terms) if terms else 'none'})"
        )
    # Cross-language dates: "2024年10月7日" vs "October 7, 2024".  Compare the
    # extracted date triples instead of requiring the literal Chinese/numeric
    # form in the quote; this also excuses the year/month/day digits from the
    # per-number checks below (they are one value, not three independent ones).
    claim_dates = util.extract_dates(claim_text)
    date_ok = bool(claim_dates) and util.date_matches(
        claim_dates, util.extract_dates(quote)
    )
    claim_date_parts = util.date_components(claim_dates) if date_ok else set()

    def _is_date_part(value: Any) -> bool:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return number in claim_date_parts

    if not util.value_in_text(result.get("value"), quote) and not _is_date_part(
        result.get("value")
    ):
        issues.append("value not in quote")
    # A period inherited from the surrounding report text (``period_inherited``)
    # was never stated by the claim itself; demanding it inside the quote turned
    # a verbatim-supported sentence ("用户规模达 6.38 亿人") into a false
    # partially_supported.  Only an *explicit* period is checked against the
    # quote; an explicit period still catches "2023 年" claims quoted from a
    # 2024 sentence.
    inherited_period = bool((result.get("audit") or {}).get("period_inherited"))
    if (
        not inherited_period
        and not date_ok
        and not _period_present(result.get("period"), quote)
    ):
        issues.append("period not in quote")
    unit = str(result.get("unit") or "").strip()
    # The quote may write the unit in Chinese (百分之三十) or with a symbol (30%).
    if unit and not _unit_present(unit, util.normalize_chinese_numbers(quote)):
        # A year/month token is a date, not a measurement unit: "计划到 2029-10"
        # extracts value=2029 + unit=年, and the English table writes "2029-10",
        # so requiring the character 年 inside the quote was a false negative.
        if not _date_like_claim(result) and not (date_ok and unit in _DATE_UNITS):
            issues.append("unit not in quote")
    missing = util.missing_numbers(result.get("text"), quote)
    if date_ok:
        missing = [value for value in missing if not _is_date_part(value)]
    if missing:
        # A version reference (Python 3.13 / PEP 745) says *which* thing the
        # claim is about; the supporting quote does not have to repeat it.
        version_refs = util.version_references(claim_text)
        missing = [value for value in missing if value not in version_refs]
    if missing:
        issues.append("claim numbers not in quote: " + ", ".join(missing))
    scope = str(result.get("scope") or "").strip()
    if scope and scope not in quote:
        notes.append("scope not explicit in quote")
    # Statistical scope: 规模以上 / 重点平台 / 上市公司 / 样本 … narrow what the
    # number measures.  A claim that omits a narrowing qualifier over-generalises.
    for problem in util.scope_mismatch(str(result.get("text") or ""), quote):
        issues.append(problem)

    # Wording check: for long claims the conservative threshold is enough to
    # catch "clearly a different sentence".  Short claims (营收500亿元 vs
    # 净利润500亿元) used to skip the check entirely and pass as supported, so
    # they get a stricter threshold instead of an exemption.
    claim_cjk = util.cjk_char_count(claim_text)
    overlap_note = None
    if claim_cjk:
        threshold = (
            MIN_TEXT_OVERLAP if claim_cjk >= MIN_CLAIM_CONTEXT_CHARS
            else SHORT_CLAIM_MIN_OVERLAP
        )
        if result["text_overlap"] < threshold:
            overlap_note = "引文与断言用词差异过大，可能不是同一句话"

    # A claim that says «did not grow» is not proven by a quote that says
    # «declined»: the negation is flipped for direction comparison, but the
    # quote does not mirror it, so support cannot be confirmed deterministically.
    negation_note = None
    if util.direction_negation_mismatch(claim_text, quote):
        negation_note = "claim direction is negated but the quote states it plainly"
    return issues, overlap_note, negation_note


def _stage_freshness(result: dict[str, Any], source: dict[str, Any],
                     config: dict[str, Any], notes: list[str]) -> dict[str, Any] | None:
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
    return None


def _stage_verdict(result: dict[str, Any], notes: list[str], issues: list[str],
                   overlap_note: str | None, negation_note: str | None,
                   anchor_state: str, ratio: float) -> dict[str, Any]:
    """Final verdict precedence + notes join."""
    if issues or overlap_note or negation_note:
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
    elif result["quote_match"] == "exact":
        result["verdict"] = "supported"
        result["confidence"] = "high"
        result["evidence_level"] = _proof_level(
            result["snapshot_hash_verified"], result["source_bound"], anchor_state
        )
    else:
        # A near match (>= min_quote_ratio but not a verbatim substring) is not
        # proof: an inserted sentence or one rewritten digit keeps the ratio
        # above 0.9.  Report it as insufficient evidence for a human/LLM, never
        # as "supported".
        result["verdict"] = "partially_supported"
        result["confidence"] = "medium"
        result["evidence_level"] = "V1"
        notes.append(
            f"fuzzy quote match (ratio={ratio:.3f}); quote is not a verbatim "
            "substring of the snapshot"
        )
    result["notes"] = "; ".join(
        issues
        + ([overlap_note] if overlap_note else [])
        + ([negation_note] if negation_note else [])
        + notes
    ) or None
    return result


def _verify_claim_impl(claim: dict[str, Any], sources: dict[str, dict[str, Any]],
                       snapshots: dict[str, str], config: dict[str, Any],
                       snapshot_errors: dict[str, str] | None = None,
                       hash_verified: dict[str, bool] | None = None,
                       anchor_states: dict[str, str] | None = None) -> dict[str, Any]:
    result = dict(claim)
    result["checked_by"] = "deterministic-verifier"
    result["checked_at"] = util.now_iso()
    result["snapshot_hash_verified"] = False
    result["source_bound"] = False
    result["quote_ratio"] = 0.0
    result["quote_match"] = "none"
    result["text_overlap"] = 0.0

    terminal = _stage_claim_shape(result)
    if terminal is not None:
        return terminal

    terminal, source, snapshot, (status_code, status_malformed) = _stage_source(
        result, sources, snapshots, snapshot_errors
    )
    if terminal is not None:
        return terminal

    quote = str(result.get("quote") or "")
    terminal, ratio = _stage_quote(result, quote, snapshot, config)
    if terminal is not None:
        return terminal

    notes, anchor_state = _stage_binding(
        result, source, hash_verified, anchor_states, status_code, status_malformed
    )

    terminal = _stage_direction(result, notes)
    if terminal is not None:
        return terminal

    terminal = _stage_short_quote(result, notes)
    if terminal is not None:
        return terminal

    terminal = _stage_cross_language(result, notes)
    if terminal is not None:
        return terminal

    issues, overlap_note, negation_note = _stage_issues(result, notes, quote)

    terminal = _stage_freshness(result, source, config, notes)
    if terminal is not None:
        return terminal

    return _stage_verdict(
        result, notes, issues, overlap_note, negation_note, anchor_state, ratio
    )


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
    # A hand-written ledger row may have no claim_id; verify_all assigns
    # ``c-auto-N`` but this helper is public and used directly too.  A missing id
    # must not raise KeyError here (it used to crash report rendering).
    claim_ids = {
        str(claim.get("claim_id") or f"c-auto-{index}")
        for index, claim in enumerate(claims, start=1)
    }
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
    # A corrupted claim ledger is an un-auditable run, not a traceback: report a
    # readable error and return the "cannot audit" exit code (rc=2).  The same
    # applies to an EMPTY ledger: exiting 0 with "0 claims" used to look like a
    # successful verification.
    try:
        claims = load_claims(claims_path)
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        _cannot_audit(f"invalid JSON in claim ledger {claims_path}: {exc}")
    if not claims:
        _cannot_audit(f"claim ledger is empty: {claims_path}")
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
    # ledger edited afterwards shows up as a mismatch here.  A missing manifest
    # is NOT "nothing to check": it means the ledger is self-certifying, so the
    # evidence level must stay at V1 (``run-not-anchored``).
    try:
        manifest = util.read_json(run_dir / "manifest.json", default={}) or {}
    except ValueError as exc:  # corrupted manifest: same "cannot audit" path
        _cannot_audit(
            f"invalid JSON in manifest {run_dir / 'manifest.json'}: {exc}"
        )
    anchored = manifest.get("snapshot_hashes") or {}
    anchor_status: dict[str, str] = {}
    sources_file = run_dir / "sources.jsonl"
    sources_sha256 = str(manifest.get("sources_sha256") or "").strip()
    sources_hash_ok = True
    if sources_sha256 and sources_file.is_file():
        sources_hash_ok = util.sha256_bytes(sources_file.read_bytes()) == sources_sha256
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
        elif not sources_hash_ok:
            # The whole ledger file changed after fetch.  Treat it as a broken
            # anchor (cap at V1) instead of accusing every claim of fabrication.
            anchor_status[sid] = "ledger-file-changed"
            snapshot_errors.pop(sid, None)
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
        "sources_sha256_ok": sources_hash_ok,
    }

    # ``c-auto-N`` is a stable fallback id for ledger rows that were written
    # without one.  Before the fix such a row crashed citation_coverage with
    # KeyError('claim_id'); now it is verified, cited by the fallback id, and a
    # note records that the id was generated.
    verified = [
        verify_claim(
            claim, sources, snapshots, config, snapshot_errors, hash_verified,
            anchor_status, auto_claim_id=f"c-auto-{index}",
        )
        for index, claim in enumerate(claims, start=1)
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
    try:
        summary = verify_all(run_dir, config_mod.resolve(), args.claims, args.report)
    except SystemExit as exc:
        # cannot-audit path (empty/corrupt ledger, corrupt manifest/sources):
        # _cannot_audit already printed the readable reason; normalise the exit
        # code so both `python scripts/verify.py` and `vr verify` return 2.
        code = exc.code
        if isinstance(code, int):
            return code
        if code:
            print(code, file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("unsafe", summary.get("failed", 0)) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
