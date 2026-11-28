"""Rule-based repair plan for claims that did not pass verification.

``build_repair_plan`` turns verifier notes into a small, auditable action list
**and** 0-3 executable rewrite candidates per failed claim.  Candidates are
grounded in data that already exists (the source snapshots and the audit
metadata); a quote is only ever proposed by slicing it out of the snapshot
itself, never by inventing text.

``apply_repairs`` closes the loop: it applies the candidates a strategy allows,
writes ``claims/claims.repaired.jsonl`` (never ``claims.jsonl``), re-runs
deterministic verification on the repaired ledger and writes
``outputs/repair-verification.{json,md}`` comparing before/after verdicts.
``verify_all`` always writes ``claims/claims.verified.jsonl`` and
``outputs/verification.{json,md}``, so those original run artifacts are backed
up in memory and restored byte-for-byte afterwards.

This module never fetches sources and never calls an LLM on its own.  The only
optional LLM path is the ``--llm`` CLI flag, which delegates to
``llm_verify.verify_run`` before the plan is built.

Candidate kinds::

    replace_quote | fix_source | downgrade_to_inference | drop
    add_scope_note | split_claim | human_review

Strategies accepted by :func:`apply_repairs`:

``safest``
    Only high-confidence candidates that need no human-written sentence:
    ``replace_quote``, ``fix_source``, ``downgrade_to_inference``.
``aggressive``
    The above plus medium-confidence ``add_scope_note`` and ``drop``.  A patch
    containing a ``text`` field (a human rewrite) is *never* applied by either
    strategy.

Because a downgrade/drop does not produce evidence, ``apply_repairs`` reports
those as ``laundered`` and keeps them in the risk-adjusted ``repaired_unsafe``
count; the CLI only exits 0 when ``repaired_unsafe == 0``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402


# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

CANDIDATE_KINDS = (
    "replace_quote",
    "fix_source",
    "downgrade_to_inference",
    "drop",
    "add_scope_note",
    "split_claim",
    "human_review",
)
# Display/priority order for generated candidates.  Lower index wins when a
# claim would otherwise collect more than MAX_CANDIDATES repairs.
CANDIDATE_PRIORITY = {kind: index for index, kind in enumerate(CANDIDATE_KINDS)}
CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2}
MAX_CANDIDATES = 3
MAX_QUOTE_CHARS = 240
# Align with verify.MIN_QUOTE_CONTEXT_CHARS: a shorter quote is rejected by the
# deterministic verifier, so proposing it would be a guaranteed regression.
MIN_QUOTE_CONTEXT = 6
SENTENCE_TERMINATORS = "。！？!?；;…\n"
CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,、])")
YEAR_TOKEN_RE = re.compile(r"^[+-]?(?:19|20)\d{2}$")
UNIT_SUFFIXES = ("元", "人", "个", "部", "种", "家", "台", "次")

# Verdicts that make a claim unsafe evidence (kept local so repair does not
# depend on verify's exact constant if the verifier evolves).
UNSAFE_VERDICTS = (
    "not_found", "contradicted", "partially_supported", "stale", "ambiguous",
)
# Higher = worse.  `supported`/`inference` are both "safe evidence".
VERDICT_SEVERITY = {
    "supported": 0,
    "inference": 0,
    "partially_supported": 1,
    "pending": 2,
    "stale": 2,
    "ambiguous": 2,
    "not_found": 3,
    "contradicted": 4,
}

SAFE_APPLY_KINDS = frozenset({"replace_quote", "fix_source", "downgrade_to_inference"})
AGGRESSIVE_APPLY_KINDS = frozenset({"add_scope_note", "drop"})


# ---------------------------------------------------------------------------
# existing action list (kept backward compatible)
# ---------------------------------------------------------------------------

def _notes(claim: dict[str, Any]) -> str:
    return " ".join(
        str(value)
        for value in (claim.get("notes"), claim.get("llm_reason"))
        if value
    ).lower()


def suggest(claim: dict[str, Any]) -> dict[str, Any]:
    verdict = str(claim.get("verdict") or "pending")
    notes = _notes(claim)
    action = "human_review"
    reason = "需要人工判断"

    if verdict == "contradicted":
        action = "remove_or_downgrade"
        reason = "来源与 claim 冲突；删除该 claim，或降级为推断并说明冲突"
    elif verdict == "stale":
        action = "find_newer_source"
        reason = "来源超过时效窗口；寻找更新来源，或标注为历史数据"
    elif verdict == "ambiguous":
        action = "human_review"
        reason = "快照相关但无法判定；人工确认范围/口径"
    elif verdict == "not_found":
        if "snapshot path escapes" in notes:
            action = "quarantine_source"
            reason = "快照路径越界，来源不可信；隔离该来源后重新抓取"
        elif "hash mismatch" in notes:
            action = "refetch_source"
            reason = "快照哈希不一致；重新抓取并生成新快照"
        elif "fetch status" in notes or "source has no snapshot" in notes:
            action = "refetch_source"
            reason = "来源抓取失败或没有快照；重新抓取"
        elif "source" in notes and "not found" in notes:
            action = "fix_source_id"
            reason = "source_id 在 sources.jsonl 中不存在；修正 id 或补来源"
        elif "without source_id" in notes:
            action = "add_source_or_downgrade"
            reason = "事实没有 source_id；补来源，或降级为推断"
        elif "without quote" in notes:
            action = "add_quote_or_downgrade"
            reason = "事实没有引文；补原文引文，或降级为推断"
        elif "quote not found" in notes:
            action = "replace_quote_or_refetch"
            reason = "引文不在快照中；换引文或重新抓取来源"
        else:
            action = "refetch_or_replace_quote"
            reason = "证据缺失；重新抓取或替换引文"
    elif verdict == "partially_supported":
        if "claim numbers not in quote" in notes:
            action = "split_or_rewrite_claim"
            reason = "claim 含引文没有的数字；拆分 claim 或改写为引文支持的数字"
        elif "value not in quote" in notes:
            action = "add_value_or_rewrite"
            reason = "关键数值不在引文中；补含该数值的引文，或改写 claim"
        elif "period not in quote" in notes:
            action = "add_period_or_rewrite"
            reason = "期间不在引文中；补含期间的引文，或改写 claim"
        elif "unit not in quote" in notes:
            action = "add_unit_or_rewrite"
            reason = "单位不在引文中；补含单位的引文，或改写 claim"
        else:
            action = "add_missing_evidence"
            reason = "引文匹配但证据不完整；补齐数值/期间/单位/范围"
    elif verdict == "pending":
        action = "run_verification"
        reason = "尚未核查；先运行 verify"

    return {
        "claim_id": claim.get("claim_id"),
        "verdict": verdict,
        "severity": "failed" if verdict in ("not_found", "contradicted", "stale", "ambiguous") else "warning",
        "action": action,
        "reason": reason,
        "notes": claim.get("notes") or claim.get("llm_reason"),
        "source_id": claim.get("source_id"),
        "quote": claim.get("quote"),
        "text": claim.get("text"),
    }


# ---------------------------------------------------------------------------
# config helpers
# ---------------------------------------------------------------------------

def _min_quote_ratio(config: dict[str, Any] | None) -> float:
    try:
        return float((config or {}).get("verification", {}).get("min_quote_ratio", 0.9))
    except (AttributeError, TypeError, ValueError):
        return 0.9


def _default_config() -> dict[str, Any]:
    """Resolve config for apply/verify; never raise when optional files are odd."""
    try:
        import config as config_mod

        try:
            return config_mod.resolve()
        except Exception:  # noqa: BLE001 - a broken local config must not kill repair
            return config_mod.load_defaults() or {}
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------------------
# candidate grounding gate (round 3)
# ---------------------------------------------------------------------------
#
# A snapshot slice that merely repeats the claim's numbers is not evidence for
# the claim: ``2024年A公司营收100亿元`` used to be "repaired" with the slice
# ``2024年B公司营收100亿元`` and re-verified as ``supported`` (F9 laundering).
# A candidate quote must therefore pass two independent gates before it may be
# proposed, both built on ``util.text_overlap`` / ``util.content_chars``:
#
# 1. text overlap: the quote must share at least ``MIN_QUOTE_OVERLAP`` of the
#    claim's content characters (same floor as ``verify.MIN_TEXT_OVERLAP``);
# 2. subject: the entity/subject named by the claim must not be absent from the
#    quote (Latin token A/B/C ... or the CJK head before 公司/集团/...).
#
# A candidate that passes but stays under ``LOW_OVERLAP_RISK`` is still marked
# ``regression_risk`` so a reviewer can see why it is not a clean repair.
MIN_QUOTE_OVERLAP = 0.45
LOW_OVERLAP_RISK = 0.8
SUBJECT_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,5}")
SUBJECT_NOUN_SUFFIXES = (
    "公司", "集团", "企业", "银行", "大学", "研究院", "政府", "机构", "平台",
    "部门",
)
SUBJECT_LEADING_NOISE = set("该本其这那各每们年月日")


def _latin_subject_tokens(text: str) -> set[str]:
    """Short Latin tokens that usually name an entity (A, B, GDP, CoCo)."""
    return {token.lower() for token in SUBJECT_LATIN_RE.findall(text or "")}


def _cjk_subject_chars(text: str) -> set[str]:
    """Content chars of CJK named-entity heads (the part before 公司/集团/...).

    Only a short window before the noun suffix is inspected, cut at the
    previous punctuation/number, and common leading noise (该/本/年/月...) is
    dropped.  ``2024年甲公司营收`` therefore yields ``{甲}`` while a bare
    ``公司营收`` yields nothing (no named subject -> cannot judge).
    """
    chars: set[str] = set()
    text = str(text or "")
    for suffix in SUBJECT_NOUN_SUFFIXES:
        cursor = 0
        while True:
            index = text.find(suffix, cursor)
            if index < 0:
                break
            window = text[max(0, index - 6):index]
            window = re.split(r"[，,。！？；;、\s0-9]", window)[-1]
            window = "".join(
                char for char in window if char not in SUBJECT_LEADING_NOISE
            )
            chars.update(util.content_chars(window))
            cursor = index + len(suffix)
    return chars


def _subject_conflict(claim_text: str, quote_text: str) -> bool:
    """True when the claim and the quote name disjoint subjects/entities."""
    claim_latin = _latin_subject_tokens(claim_text)
    quote_latin = _latin_subject_tokens(quote_text)
    if (
        claim_latin
        and quote_latin
        and not (claim_latin & quote_latin)
        and all(len(token) <= 2 for token in claim_latin)
    ):
        return True
    claim_cjk = _cjk_subject_chars(claim_text)
    if claim_cjk and not (claim_cjk & util.content_chars(quote_text)):
        return True
    return False


def _quote_grounding(claim_text: str, quote_text: str) -> tuple[bool, list[str]]:
    """Return ``(allowed, regression_risk_reasons)`` for a proposed quote."""
    if not str(quote_text or "").strip():
        return False, ["空引文"]
    overlap = util.text_overlap(claim_text, quote_text)
    if overlap < MIN_QUOTE_OVERLAP:
        return False, [
            f"引文与 claim 的 content 重合 {overlap:.2f} < {MIN_QUOTE_OVERLAP}"
        ]
    if _subject_conflict(claim_text, quote_text):
        return False, ["引文的主体/实体与 claim 不符（同数字不同主语）"]
    reasons: list[str] = []
    if overlap < LOW_OVERLAP_RISK:
        reasons.append(f"文本重合仅 {overlap:.2f}（< {LOW_OVERLAP_RISK}）")
    return True, reasons


def _quote_risk(claim_text: str, quote_text: str) -> list[str]:
    """Risk reasons for an already-gated quote (empty list = clean match)."""
    _allowed, reasons = _quote_grounding(claim_text, quote_text)
    return reasons


# ---------------------------------------------------------------------------
# snapshots (read-only; repair never fetches)
# ---------------------------------------------------------------------------

def _read_source_snapshot(run_dir: Path, source: dict[str, Any]) -> str:
    """Decoded snapshot text for one source, or "" when unavailable/edited.

    Mirrors the verifier's safety rules without importing it: the path must stay
    inside ``<run>/snapshots`` and a recorded hash must match, otherwise the
    snapshot cannot be used as a quote source.
    """
    rel = str(source.get("snapshot_path") or "").strip()
    if not rel:
        return ""
    try:
        snapshots_root = (run_dir / "snapshots").resolve()
        path = (run_dir / rel).resolve()
        path.relative_to(snapshots_root)
    except (OSError, ValueError):
        return ""
    if not path.is_file():
        return ""
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    expected_hash = str(source.get("content_hash") or "").strip()
    zero_hash = "sha256:" + ("0" * 64)
    if expected_hash and expected_hash != zero_hash:
        if util.sha256_bytes(data) != expected_hash:
            return ""
    text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _load_snapshots(run_dir: Path) -> dict[str, str]:
    snapshots: dict[str, str] = {}
    for source in util.read_jsonl(run_dir / "sources.jsonl"):
        source_id = str(source.get("source_id") or "")
        if not source_id:
            continue
        text = _read_source_snapshot(run_dir, source)
        if text:
            snapshots[source_id] = text
    return snapshots


def _numbers_of(text: str) -> set[str]:
    numbers = {util.canonical_number(token) for token in util.numeric_tokens(text)}
    numbers.discard(None)
    return numbers


def _strong_numbers(text: str) -> list[str]:
    """Numbers a quote must repeat (years excluded; they anchor periods, not values)."""
    ordered: list[str] = []
    for token in util.numeric_tokens(text):
        if YEAR_TOKEN_RE.match(token.strip()):
            continue
        canonical = util.canonical_number(token)
        if canonical is None or canonical in ordered:
            continue
        ordered.append(canonical)
    return ordered


def _sentence_spans(snapshot: str) -> list[dict[str, Any]]:
    """Sentence spans as exact snapshot slices with their canonical numbers."""
    spans: list[dict[str, Any]] = []

    def add(start: int, end: int) -> None:
        raw = snapshot[start:end]
        stripped = raw.strip()
        if not stripped:
            return
        offset = start + (len(raw) - len(raw.lstrip()))
        text = snapshot[offset:offset + len(stripped)]
        spans.append({
            "start": offset,
            "end": offset + len(text),
            "text": text,
            "numbers": _numbers_of(text),
        })

    index = 0
    start = 0
    length = len(snapshot)
    while index < length:
        if snapshot[index] not in SENTENCE_TERMINATORS:
            index += 1
            continue
        end = index + 1
        while end < length and snapshot[end] in SENTENCE_TERMINATORS:
            end += 1
        add(start, end)
        start = end
        index = end
    add(start, length)
    return spans


def _clause_spans(snapshot: str, sentence: dict[str, Any]) -> list[dict[str, Any]]:
    """Comma-separated clause spans of one long sentence (exact slices)."""
    spans: list[dict[str, Any]] = []
    text = snapshot[sentence["start"]:sentence["end"]]
    cursor = sentence["start"]
    for piece in CLAUSE_SPLIT_RE.split(text):
        if not piece:
            continue
        stripped = piece.strip()
        if stripped:
            offset = cursor + (len(piece) - len(piece.lstrip()))
            body = snapshot[offset:offset + len(stripped)]
            spans.append({
                "start": offset,
                "end": offset + len(body),
                "text": body,
                "numbers": _numbers_of(body),
            })
        cursor += len(piece)
    return spans


def _requirement_present(requirement: str, text: str) -> bool:
    requirement = str(requirement or "").strip()
    if not requirement:
        return True
    if requirement in text:
        return True
    # Period may be written without the trailing 年/年度.
    base = re.sub(r"(年度|年)$", "", requirement).strip()
    if base and util.value_in_text(base, text):
        return True
    # Unit variants: 亿元 vs 亿, 万人 vs 万.
    for suffix in UNIT_SUFFIXES:
        if requirement.endswith(suffix) and len(requirement) > len(suffix):
            if requirement[:-len(suffix)] in text:
                return True
    return False


def _locate_quote(claim_text: str, snapshot: str,
                  require: tuple[str, ...] = ()) -> str:
    """Return a verbatim snapshot slice that supports ``claim_text``, or "".

    A slice is only returned when it contains every non-year number of the claim
    (and every optional requirement such as the claim's period/unit), so repair
    can never propose a quote that does not carry the claim's own numbers.
    """
    if not snapshot:
        return ""
    anchors = _strong_numbers(claim_text)
    if not anchors:
        return ""
    required_terms = tuple(str(item).strip() for item in require if str(item).strip())

    candidates: list[tuple[int, int, str]] = []

    def consider(text: str, numbers: set[str]) -> None:
        if not all(anchor in numbers for anchor in anchors):
            return
        if not all(_requirement_present(term, text) for term in required_terms):
            return
        if util.meaningful_char_count(text) < MIN_QUOTE_CONTEXT:
            return
        # Round 3: the slice must also be about the claim's own sentence
        # (subject + wording), not merely repeat its numbers.
        if not _quote_grounding(claim_text, text)[0]:
            return
        too_long = 1 if len(text) > MAX_QUOTE_CHARS else 0
        candidates.append((too_long, len(text), text))

    for sentence in _sentence_spans(snapshot):
        consider(sentence["text"], sentence["numbers"])
        if len(sentence["text"]) > MAX_QUOTE_CHARS:
            for clause in _clause_spans(snapshot, sentence):
                consider(clause["text"], clause["numbers"])

    if not candidates:
        return ""
    # Prefer a quote that fits the length cap, then the tightest one.
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def _is_snapshot_substring(quote: str, snapshot: str) -> bool:
    return bool(quote) and bool(snapshot) and quote in snapshot


def _source_incident(notes: str) -> bool:
    """True when the failure is about the *source*, not about the claim text.

    Rewriting or dropping the claim would hide a fetch/integrity problem, so
    those cases only get a human-review action.
    """
    return any(
        marker in notes
        for marker in (
            "snapshot path escapes",
            "hash mismatch",
            "fetch status",
            "source has no snapshot",
            "snapshot file is missing",
            "snapshot missing or empty",
            "source not found",
            "ledger edited after fetch",
        )
    )


# ---------------------------------------------------------------------------
# candidate builders
# ---------------------------------------------------------------------------

def _candidate(kind: str, label: str, claim_patch: dict[str, Any] | None,
               evidence: list[Any], confidence: str,
               regression_risk: bool = False,
               regression_risk_reasons: list[str] | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": kind,
        "label": label,
        "claim_patch": dict(claim_patch or {}),
        "evidence": [str(item) for item in evidence if str(item).strip()],
        "confidence": confidence,
        "regression_risk": bool(regression_risk),
    }
    reasons = [
        str(reason) for reason in (regression_risk_reasons or []) if str(reason).strip()
    ]
    if reasons:
        row["regression_risk_reasons"] = reasons
    return row


def _mismatch_candidate(claim: dict[str, Any], snapshots: dict[str, str],
                        config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Rule 2: `audit.citation_mismatch` (or a detected one) -> fix_source.

    The patch also replaces the quote when the old quote does not belong to the
    suggested source; otherwise fixing only the id would keep the claim
    ``not_found`` and the repair would be useless.
    """
    audit = claim.get("audit") or {}
    mismatch = audit.get("citation_mismatch") or {}
    claim_text = str(claim.get("text") or "")
    quote = str(claim.get("quote") or "")
    verdict = str(claim.get("verdict") or "pending")
    cited = str(mismatch.get("cited") or claim.get("source_id") or "")
    suggested = str(mismatch.get("suggested") or "")
    evidence: list[str] = []
    auto_quote = ""

    if suggested:
        evidence.append(
            f"audit.citation_mismatch: 原引 {cited or '—'}，数字实际在 {suggested}"
        )
        why = str(mismatch.get("why") or "").strip()
        if why:
            evidence.append(why)
    else:
        # Detect the mis-citation: the claim's numbers are absent from its cited
        # snapshot but present in another snapshot.
        if not snapshots or not cited or verdict not in ("not_found", "partially_supported"):
            return []
        anchors = _strong_numbers(claim_text)
        if not anchors:
            return []
        cited_snapshot = snapshots.get(cited, "")
        if cited_snapshot and all(
            anchor in _numbers_of(cited_snapshot) for anchor in anchors
        ):
            return []  # numbers do live in the cited source; quote repair can fix it
        hits: list[tuple[str, str]] = []
        for source_id in sorted(snapshots):
            if source_id == cited:
                continue
            located = _locate_quote(claim_text, snapshots[source_id])
            if located:
                hits.append((source_id, located))
        if not hits:
            return []
        suggested, auto_quote = hits[0]
        evidence.append(
            f"所引来源 {cited} 的快照里找不到该数字，但在 {suggested} 找到"
        )

    if suggested == cited or suggested not in snapshots:
        return []
    target_snapshot = snapshots[suggested]
    suggestion_quote = str(audit.get("suggestion_quote") or "").strip()
    chosen_quote = ""
    suggestion_ok = bool(suggestion_quote) and _is_snapshot_substring(
        suggestion_quote, target_snapshot
    )
    if suggestion_ok and not _quote_grounding(claim_text, suggestion_quote)[0]:
        suggestion_ok = False
        evidence.append(
            "audit.suggestion_quote 与 claim 的文本/主体不符（< "
            f"{MIN_QUOTE_OVERLAP} 或主体不同），未采用"
        )
    if suggestion_ok:
        chosen_quote = suggestion_quote
        evidence.append("audit.suggestion_quote 是建议来源快照中的原句，直接沿用")
    elif auto_quote and _is_snapshot_substring(auto_quote, target_snapshot):
        chosen_quote = auto_quote
        evidence.append("从建议来源快照中截取原句作为新引文")
    elif not quote or util.quote_ratio(quote, target_snapshot) < _min_quote_ratio(config):
        chosen_quote = _locate_quote(claim_text, target_snapshot)
        if chosen_quote:
            evidence.append("从建议来源快照中截取原句作为新引文")

    patch: dict[str, Any] = {"source_id": suggested}
    risk_reasons: list[str] = []
    if chosen_quote:
        patch["quote"] = chosen_quote
        evidence.append("原引文不属于建议来源，已一并替换")
        risk_reasons.extend(_quote_risk(claim_text, chosen_quote))
    else:
        risk_reasons.append("只改 source_id，未替换引文（引文/主体未核对）")
    confidence = "high" if chosen_quote else "medium"
    label = f"改引到实际承载该数字的来源 {suggested}"
    if chosen_quote:
        label += "，并换成该来源的原句"
    return [_candidate(
        "fix_source", label, patch, evidence, confidence,
        regression_risk=bool(risk_reasons),
        regression_risk_reasons=risk_reasons,
    )]


def _replace_quote_candidate(claim: dict[str, Any], snapshots: dict[str, str],
                             config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Rule 1: empty/mismatched quote but the cited snapshot contains the number."""
    source_id = str(claim.get("source_id") or "")
    snapshot = snapshots.get(source_id, "")
    if not snapshot:
        return []  # no source: downgrade / human review instead
    quote = str(claim.get("quote") or "")
    claim_text = str(claim.get("text") or "")
    if quote and util.quote_ratio(quote, snapshot) >= _min_quote_ratio(config):
        return []  # quote already matches the snapshot
    audit = claim.get("audit") or {}
    suggestion_quote = str(audit.get("suggestion_quote") or "").strip()
    evidence: list[str] = []
    located = ""
    if _is_snapshot_substring(suggestion_quote, snapshot):
        if _quote_grounding(claim_text, suggestion_quote)[0]:
            located = suggestion_quote
            evidence.append("audit.suggestion_quote 是所引快照中的原句，可直接替换")
        else:
            evidence.append(
                "audit.suggestion_quote 与 claim 的文本/主体不符，未采用"
            )
    if not located:
        located = _locate_quote(claim_text, snapshot)
        if not located:
            return []
        evidence.append("在所引来源快照中定位到同时包含该 claim 数字的原句")
    if not quote.strip():
        evidence.append("原 claim 没有引文（fact without quote）")
    else:
        evidence.append(
            f"原引文与所引快照不匹配（quote_ratio={util.quote_ratio(quote, snapshot):.3f}）"
        )
    risk_reasons = _quote_risk(claim_text, located)
    return [_candidate(
        "replace_quote", "换成快照中的原句引文", {"quote": located}, evidence, "high",
        regression_risk=bool(risk_reasons),
        regression_risk_reasons=risk_reasons,
    )]


def _downgrade_candidate(claim: dict[str, Any]) -> list[dict[str, Any]]:
    """Rule 3: fact without a usable source/quote and low confidence."""
    if str(claim.get("claim_type") or "fact") != "fact":
        return []
    if claim.get("source_id") and claim.get("quote"):
        return []
    confidence = str(claim.get("confidence") or "").strip().lower()
    if confidence and confidence != "low":
        return []
    reason = claim.get("notes") or claim.get("llm_reason") or "fact 没有可核实的来源或引文"
    return [_candidate(
        "downgrade_to_inference",
        "无法核实：降级为推断",
        {"claim_type": "inference", "notes": "无法核实，降级为推断"},
        [reason],
        "high",
        regression_risk=True,
        regression_risk_reasons=[
            "降级为 inference 没有产生新证据，unsafe 未被消除（只改变标签，需人工确认）"
        ],
    )]


def _drop_candidate(claim: dict[str, Any],
                    existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rule 4: not_found with no candidate evidence at all -> remove from facts."""
    if existing:
        return []
    if str(claim.get("verdict") or "pending") != "not_found":
        return []
    notes = _notes(claim)
    if _source_incident(notes):
        return []
    evidence = [claim.get("notes") or claim.get("llm_reason") or "没有任何来源支撑该断言"]
    evidence.append("所引来源与其他来源快照均未定位到该 claim 的数字")
    return [_candidate(
        "drop",
        "从事实段落移除该条（任何来源都无法支撑）",
        {},
        evidence,
        "medium",
        regression_risk=True,
        regression_risk_reasons=[
            "删除 claim 不产生证据，unsafe 只是不再出现在 ledger 中（需保留 tombstone 审计）"
        ],
    )]


def _partial_candidates(claim: dict[str, Any],
                        snapshots: dict[str, str]) -> list[dict[str, Any]]:
    """Rule 6: partially_supported -> add a scope note or a better same-source quote."""
    if str(claim.get("verdict") or "pending") != "partially_supported":
        return []
    notes = _notes(claim)
    claim_text = str(claim.get("text") or "")
    source_id = str(claim.get("source_id") or "")
    snapshot = snapshots.get(source_id, "")
    period = str(claim.get("period") or "").strip()
    unit = str(claim.get("unit") or "").strip()
    missing_period = "period not in quote" in notes
    missing_unit = "unit not in quote" in notes
    missing_scope = "scope not explicit in quote" in notes or "scope not in quote" in notes
    missing_value = "value not in quote" in notes
    missing_numbers = "claim numbers not in quote" in notes
    evidence = [claim.get("notes") or claim.get("llm_reason") or "证据不完整"]

    if missing_period or missing_unit or missing_scope:
        require: list[str] = []
        if missing_period and period:
            require.append(period)
        if missing_unit and unit:
            require.append(unit)
        located = _locate_quote(claim_text, snapshot, require=tuple(require)) if snapshot else ""
        if located:
            what = "、".join(
                item for item in (
                    "期间" if missing_period else "",
                    "单位" if missing_unit else "",
                    "口径" if missing_scope else "",
                ) if item
            )
            risk_reasons = _quote_risk(claim_text, located)
            return [_candidate(
                "replace_quote",
                f"换成同时覆盖{what}的同源原句引文",
                {"quote": located},
                evidence + [f"同源快照中存在同时包含数字与{what}的原句"],
                "high",
                regression_risk=bool(risk_reasons),
                regression_risk_reasons=risk_reasons,
            )]
        return [_candidate(
            "add_scope_note",
            "加「口径/期间待确认」标注（先别当作已证实数值）",
            {"scope": "口径/期间待确认", "notes": "口径/期间待确认"},
            evidence + ["同源快照没有同时命中数字与期间/单位的句子"],
            "medium",
        )]

    if missing_value or missing_numbers:
        located = _locate_quote(claim_text, snapshot) if snapshot else ""
        if located:
            risk_reasons = _quote_risk(claim_text, located)
            return [_candidate(
                "replace_quote",
                "换成包含该 claim 全部数字的同源原句引文",
                {"quote": located},
                evidence + ["同源快照中存在包含全部数字的原句"],
                "high",
                regression_risk=bool(risk_reasons),
                regression_risk_reasons=risk_reasons,
            )]
    return []


def _human_review_candidates(claim: dict[str, Any]) -> list[dict[str, Any]]:
    """Rules 5 and generic escalations: contradicted / stale / ambiguous / pending."""
    verdict = str(claim.get("verdict") or "pending")
    claim_text = str(claim.get("text") or "")
    quote = str(claim.get("quote") or "")

    if verdict == "contradicted":
        evidence = [claim.get("notes") or claim.get("llm_reason") or "来源与 claim 方向相反"]
        conflict = util.direction_conflict(claim_text, quote)
        patch: dict[str, Any] = {}
        label = "方向与来源相反：人工确认后按来源方向改写"
        if conflict:
            claim_direction, quote_direction = conflict
            claim_events = util.direction_events(claim_text)
            quote_events = util.direction_events(quote)
            claim_token = next(
                (event["token"] for event in claim_events
                 if str(event["direction"]) == claim_direction), "",
            )
            quote_token = next(
                (event["token"] for event in quote_events
                 if str(event["direction"]) == quote_direction), "",
            )
            if claim_token and quote_token and claim_token in claim_text:
                rewritten = claim_text.replace(claim_token, quote_token, 1)
                # The rewrite is only safe when it removes the deterministic
                # direction conflict and keeps the quote's direction word.
                if (
                    util.direction_of(rewritten) == quote_direction
                    and util.direction_conflict(rewritten, quote) is None
                ):
                    patch["text"] = rewritten
                    label = f"按引文方向改写为「{quote_token}」后人工确认"
                    evidence.append(f"引文方向词：{quote_token}；候选句保留该方向词")
        confidence = "medium" if patch else "low"
        return [_candidate("human_review", label, patch, evidence, confidence)]

    if verdict == "stale":
        return [_candidate(
            "human_review",
            "来源超过时效：找更新来源或标注为历史数据",
            {},
            [claim.get("notes") or "source older than the freshness window"],
            "medium",
        )]
    if verdict == "ambiguous":
        return [_candidate(
            "human_review",
            "快照相关但无法判定：人工确认范围/口径",
            {},
            [claim.get("notes") or "ambiguous evidence"],
            "medium",
        )]
    if verdict == "pending":
        return [_candidate(
            "human_review",
            "尚未核查：先运行 verify，再决定是否改写",
            {},
            ["verdict is pending"],
            "low",
        )]
    return []


def _split_candidate(claim: dict[str, Any]) -> list[dict[str, Any]]:
    """Rule 7: a claim split from a multi-fact sentence should stay split."""
    audit = claim.get("audit") or {}
    split_from = str(audit.get("split_from") or "").strip()
    if not split_from:
        return []
    return [_candidate(
        "split_claim",
        "拆成独立断言：一句话只保留一个可核查事实",
        {},
        [f"audit.split_from: {split_from}"],
        "medium",
    )]


def _conflict_note_candidate(claim: dict[str, Any],
                             conflict_hints: dict[str, list[str]] | None) -> list[dict[str, Any]]:
    claim_id = str(claim.get("claim_id") or "")
    hints = (conflict_hints or {}).get(claim_id) or []
    if not hints:
        return []
    return [_candidate(
        "add_scope_note",
        "跨来源口径不同：并列说明口径，不要相加或取平均",
        {"scope": "口径待确认"},
        hints,
        "medium",
    )]


def _conflict_hints(claims: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Cross-source conflict hints per claim id (uses scripts/conflicts.py if present)."""
    hints: dict[str, list[str]] = {}
    try:
        import conflicts as conflicts_mod

        result = conflicts_mod.detect_conflicts(claims)
    except Exception:  # noqa: BLE001 - conflicts are an optional hint, never a blocker
        return hints
    entries = list(result.get("conflicts") or []) + list(result.get("loose_groups") or [])
    for entry in entries:
        kind = str(entry.get("kind") or "")
        period = str(entry.get("period") or "期间未知")
        unit = str(entry.get("unit") or "单位未知")
        values = list(entry.get("values") or [])
        for value in values:
            claim_id = str(value.get("claim_id") or "")
            if not claim_id:
                continue
            others = [
                f"{item.get('value')}（{item.get('source_id') or '未知来源'}）"
                for item in values
                if str(item.get("claim_id")) != claim_id
            ]
            if kind == "same_metric_conflict" and others:
                hints.setdefault(claim_id, []).append(
                    f"跨来源口径冲突：{period}/{unit} 另有 {'、'.join(others)}，"
                    "报告必须并列说明口径"
                )
            elif others:
                hints.setdefault(claim_id, []).append(
                    f"同期间同单位另有不同数值（{'、'.join(others)}），请确认口径"
                )
    return hints


def build_candidates(claim: dict[str, Any], snapshots: dict[str, str] | None = None,
                     config: dict[str, Any] | None = None,
                     conflict_hints: dict[str, list[str]] | None = None
                     ) -> list[dict[str, Any]]:
    """Return 0-3 executable rewrite candidates for one failed claim.

    Every candidate is a dict with ``kind``, ``label``, ``claim_patch``,
    ``evidence`` and ``confidence``.  A proposed ``quote`` is always an exact
    slice of the relevant snapshot (never generated text).
    """
    snapshots = snapshots or {}
    claim_text = str(claim.get("text") or "")
    if not claim_text.strip():
        return []
    verdict = str(claim.get("verdict") or "pending")
    notes = _notes(claim)

    collected: list[dict[str, Any]] = []
    collected.extend(_mismatch_candidate(claim, snapshots, config))
    collected.extend(_replace_quote_candidate(claim, snapshots, config))
    collected.extend(_downgrade_candidate(claim))

    if verdict == "contradicted":
        collected.extend(_human_review_candidates(claim))
    elif verdict == "partially_supported":
        collected.extend(_partial_candidates(claim, snapshots))
        collected.extend(_conflict_note_candidate(claim, conflict_hints))
    elif verdict in ("stale", "ambiguous", "pending"):
        collected.extend(_human_review_candidates(claim))

    collected.extend(_drop_candidate(claim, collected))
    collected.extend(_split_candidate(claim))

    if not collected and verdict not in ("supported", "inference"):
        if _source_incident(notes):
            collected.append(_candidate(
                "human_review",
                "来源抓取/完整性异常：先重新抓取并复核快照",
                {},
                [claim.get("notes") or claim.get("llm_reason") or "source error"],
                "medium",
            ))
        else:
            collected.append(_candidate(
                "human_review",
                "确定性核查无法给出安全改法：人工复核",
                {},
                [claim.get("notes") or claim.get("llm_reason") or "no safe candidate"],
                "low",
            ))

    # De-duplicate by kind (keep the first/best patch), then order by priority.
    by_kind: dict[str, dict[str, Any]] = {}
    for candidate in collected:
        kind = str(candidate.get("kind") or "")
        if kind not in CANDIDATE_KINDS:
            continue
        by_kind.setdefault(kind, candidate)
    ordered = sorted(
        by_kind.values(),
        key=lambda item: (
            CANDIDATE_PRIORITY.get(str(item["kind"]), 99),
            CONFIDENCE_ORDER.get(str(item.get("confidence")), 9),
        ),
    )
    return ordered[:MAX_CANDIDATES]


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def _load_claims(run_dir: Path) -> list[dict[str, Any]]:
    llm = run_dir / "claims" / "claims.llm-verified.jsonl"
    if llm.exists():
        rows = util.read_jsonl(llm)
        if rows:
            return rows
    verified = run_dir / "claims" / "claims.verified.jsonl"
    if verified.exists():
        rows = util.read_jsonl(verified)
        if rows:
            return rows
    return util.read_jsonl(run_dir / "claims" / "claims.jsonl")


def _plan_markdown(plan: dict[str, Any]) -> str:
    items = plan["items"]
    lines = [
        "# Repair Plan",
        "",
        f"- Claims: {plan['claims']}",
        f"- Repair items: {plan['repair_items']}",
        f"- Candidate actions: {plan.get('candidate_total', 0)}",
        f"- By severity: `{json.dumps(plan['by_severity'], ensure_ascii=False)}`",
        f"- By action: `{json.dumps(plan['by_action'], ensure_ascii=False)}`",
        f"- By candidate kind: `{json.dumps(plan.get('by_candidate', {}), ensure_ascii=False)}`",
        f"- Candidates flagged `regression_risk`: {plan.get('candidate_regression_risk', 0)}",
        "",
        "| ID | Verdict | Severity | Action | Reason |",
        "|---|---|---|---|---|",
    ]
    for item in items:
        reason = str(item["reason"]).replace("|", "\\|")
        lines.append(
            f"| {item['claim_id']} | {item['verdict']} | {item['severity']} | "
            f"{item['action']} | {reason} |"
        )
    lines.extend([
        "",
        "## 改写候选",
        "",
        "> `apply` 只应用策略允许的动作；带 `text` 的人工改写候选永远不会被自动应用。",
        "> 引文候选必须先过主体/文本重合门槛（content 重合 ≥ "
        f"{MIN_QUOTE_OVERLAP} 且主体一致）；`regression risk` 标记表示该候选"
        "可能只是改标签/改来源，不产生新证据。",
        "",
    ])
    for item in items:
        lines.append(
            f"### {item['claim_id']} · {item['verdict']} · {item['action']}"
        )
        candidates = item.get("candidates") or []
        if not candidates:
            lines.append("- （没有安全候选，需人工处理）")
            lines.append("")
            continue
        for candidate in candidates:
            patch = json.dumps(candidate.get("claim_patch") or {}, ensure_ascii=False)
            risk = " ⚠regression-risk" if candidate.get("regression_risk") else ""
            lines.append(
                f"- **{candidate['kind']}**（{candidate['confidence']}）"
                f"{candidate['label']}{risk}：`{patch[:240]}`"
            )
            for reason in (candidate.get("regression_risk_reasons") or [])[:2]:
                lines.append(f"  - ⚠ {reason}")
            for evidence in (candidate.get("evidence") or [])[:2]:
                lines.append(f"  - {evidence}")
        lines.append("")
    return "\n".join(lines)


def build_repair_plan(run_dir: str | Path,
                      config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the repair plan (action list + executable candidates) and write it."""
    run_dir = Path(run_dir)
    claims = _load_claims(run_dir)
    snapshots = _load_snapshots(run_dir)
    hints = _conflict_hints(claims)
    items: list[dict[str, Any]] = []
    for claim in claims:
        verdict = str(claim.get("verdict") or "pending")
        if verdict in ("supported", "inference"):
            continue
        item = suggest(claim)
        item["candidates"] = build_candidates(
            claim, snapshots, config, conflict_hints=hints
        )
        items.append(item)

    by_action: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    by_candidate: dict[str, int] = {}
    candidate_regression_risk = 0
    for item in items:
        by_action[item["action"]] = by_action.get(item["action"], 0) + 1
        by_severity[item["severity"]] = by_severity.get(item["severity"], 0) + 1
        for candidate in item["candidates"]:
            kind = str(candidate["kind"])
            by_candidate[kind] = by_candidate.get(kind, 0) + 1
            if candidate.get("regression_risk"):
                candidate_regression_risk += 1

    plan: dict[str, Any] = {
        "run": str(run_dir),
        "claims": len(claims),
        "repair_items": len(items),
        "candidate_total": sum(len(item["candidates"]) for item in items),
        "candidate_regression_risk": candidate_regression_risk,
        "by_action": by_action,
        "by_severity": by_severity,
        "by_candidate": by_candidate,
        "items": items,
    }
    util.write_json(run_dir / "outputs" / "repair-plan.json", plan)
    (run_dir / "outputs").mkdir(parents=True, exist_ok=True)
    util.atomic_write_text(
        run_dir / "outputs" / "repair-plan.md",
        _plan_markdown(plan) + "\n",
    )
    return plan


def build_plan(run_dir: str | Path) -> dict[str, Any]:
    """Backward-compatible name for :func:`build_repair_plan`."""
    return build_repair_plan(run_dir)


# ---------------------------------------------------------------------------
# apply: patch claims, re-verify, roll back regressions, restore original files
# ---------------------------------------------------------------------------

VERIFICATION_ARTIFACTS = (
    ("claims", "claims.verified.jsonl"),
    ("outputs", "verification.json"),
    ("outputs", "verification.md"),
)


@contextlib.contextmanager
def _preserve_verification_artifacts(run_dir: Path) -> Iterator[None]:
    """Back up the files ``verify_all`` overwrites, then restore them byte-for-byte.

    The original run's deterministic verdicts must survive a repair trial run:
    a repaired ledger is a *proposal*, not a replacement for the run's evidence.
    Files that did not exist before are removed again on exit.  Restores go
    through the atomic writer, so an interruption cannot leave a half-written
    ``claims.verified.jsonl`` either (a restore failure is raised, not hidden).
    """
    backups: dict[Path, bytes | None] = {}
    for parents, name in VERIFICATION_ARTIFACTS:
        path = run_dir / parents / name
        backups[path] = path.read_bytes() if path.is_file() else None
    in_flight: BaseException | None = None
    try:
        yield
    except BaseException as exc:  # noqa: BLE001 - restore, then re-raise verbatim
        in_flight = exc
        raise
    finally:
        failures: list[str] = []
        for path, data in backups.items():
            try:
                if data is None:
                    if path.exists():
                        path.unlink()
                else:
                    util.atomic_write_bytes(path, data)
            except OSError as exc:  # noqa: BLE001 - collected below
                failures.append(f"{path}: {exc}")
        if failures and in_flight is None:
            raise RuntimeError(
                "could not restore the original verification artifacts "
                "(the run's evidence pack may be overwritten): "
                + "; ".join(failures)
            )


def _base_claims(run_dir: Path) -> list[dict[str, Any]]:
    """The ledger a repair is applied to: the run's own ``claims.jsonl`` when present."""
    raw = run_dir / "claims" / "claims.jsonl"
    if raw.is_file():
        rows = util.read_jsonl(raw)
        if rows:
            return [dict(row) for row in rows]
    return [dict(row) for row in _load_claims(run_dir)]


def _before_verdicts(run_dir: Path, base_claims: list[dict[str, Any]],
                     plan: dict[str, Any]) -> dict[str, str]:
    verdicts: dict[str, str] = {}
    for row in util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl"):
        claim_id = str(row.get("claim_id") or "")
        if claim_id:
            verdicts[claim_id] = str(row.get("verdict") or "pending")
    if verdicts:
        return verdicts
    for item in plan.get("items") or []:
        claim_id = str(item.get("claim_id") or "")
        if claim_id:
            verdicts[claim_id] = str(item.get("verdict") or "pending")
    for claim in base_claims:
        claim_id = str(claim.get("claim_id") or "")
        if claim_id and claim_id not in verdicts:
            verdicts[claim_id] = str(claim.get("verdict") or "pending")
    return verdicts


def _verdict_summary(verdicts: dict[str, str], total: int) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for verdict in verdicts.values():
        counts[verdict] = counts.get(verdict, 0) + 1
    unsafe = sum(counts.get(verdict, 0) for verdict in UNSAFE_VERDICTS)
    failed = counts.get("not_found", 0) + counts.get("contradicted", 0)
    return {"claims": total, "counts": counts, "unsafe": unsafe, "failed": failed}


def _severity(verdict: Any) -> int:
    return VERDICT_SEVERITY.get(str(verdict or ""), 2)


def _is_regression(before: Any, after: Any) -> bool:
    if not before or not after:
        return False
    if str(before) == "pending":
        return False  # never verified: no evidence that the new verdict is worse
    return _severity(after) > _severity(before)


def _choose_candidate(candidates: list[dict[str, Any]], strategy: str) -> dict[str, Any] | None:
    """Pick the first candidate the strategy allows; never apply human-written text."""
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        kind = str(candidate.get("kind") or "")
        confidence = str(candidate.get("confidence") or "")
        patch = candidate.get("claim_patch") or {}
        if isinstance(patch, dict) and "text" in patch:
            continue  # never apply a generated/human rewrite automatically
        if kind in SAFE_APPLY_KINDS and confidence == "high":
            return candidate
        if (
            strategy == "aggressive"
            and kind in AGGRESSIVE_APPLY_KINDS
            and confidence in ("high", "medium")
        ):
            return candidate
    return None


def _apply_claim_patch(claim: dict[str, Any],
                       candidate: dict[str, Any]) -> dict[str, Any]:
    patched = dict(claim)
    for key, value in (candidate.get("claim_patch") or {}).items():
        if key == "notes":
            existing = str(patched.get("notes") or "").strip()
            note = str(value or "").strip()
            if note and note not in existing:
                patched["notes"] = f"{existing}; {note}" if existing else note
        else:
            patched[key] = value
    return patched


def _build_ledger(base_claims: list[dict[str, Any]],
                  selected: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for claim in base_claims:
        claim_id = str(claim.get("claim_id") or "")
        candidate = selected.get(claim_id)
        if candidate is None:
            rows.append(dict(claim))
        elif str(candidate.get("kind")) == "drop":
            continue
        else:
            rows.append(_apply_claim_patch(claim, candidate))
    return rows


def _md_cell(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", "<br>")


def _render_verification_markdown(summary: dict[str, Any]) -> str:
    before = summary["before"]
    after = summary["after"]
    laundered = int(summary.get("laundered", 0) or 0)
    repaired_unsafe = int(summary.get("repaired_unsafe", after["unsafe"]) or 0)
    lines = [
        "# Repair Verification",
        "",
        f"- Strategy: `{summary['strategy']}`",
        f"- Applied: {summary['applied']}",
        f"- Skipped: {summary['skipped']}",
        f"- Rejected (regression): {summary['rejected_regression']}",
        f"- Before: claims={before['claims']} "
        f"counts={json.dumps(before['counts'], ensure_ascii=False)} "
        f"unsafe={before['unsafe']} failed={before['failed']}",
        f"- After: claims={after['claims']} "
        f"counts={json.dumps(after['counts'], ensure_ascii=False)} "
        f"unsafe={after['unsafe']} failed={after['failed']}",
        f"- Repaired unsafe (risk-adjusted): {repaired_unsafe} "
        f"(after.unsafe={after['unsafe']} + laundered={laundered})",
        f"- Laundered (downgraded to inference / dropped): {laundered}",
        f"- Unsafe delta: {after['unsafe'] - before['unsafe']:+d}",
        "",
    ]
    if laundered:
        lines.extend([
            f"> **WARNING**: {laundered} 条原 unsafe 的 claim 被降级为 "
            "`inference` 或直接 `drop`。这**不是**修复：没有产生新证据，"
            f"风险计数仍为 repaired_unsafe={repaired_unsafe}，"
            "需要人工确认后才能当作已解决。",
            "",
        ])
    lines.extend([
        "| ID | Action | Kind | Before | After | Status | Reason |",
        "|---|---|---|---|---|---|---|",
    ])
    if summary["changes"]:
        for change in summary["changes"]:
            lines.append(
                "| " + " | ".join(
                    _md_cell(change.get(key))
                    for key in (
                        "claim_id", "action", "kind", "before_verdict",
                        "after_verdict", "status", "reason",
                    )
                ) + " |"
            )
    else:
        lines.append("| — | — | — | — | — | — | 没有需要修复的 claim |")
    next_command = str((summary.get("repaired_ledger") or {}).get("next_command") or "")
    lines.extend([
        "",
        "> 重跑的是确定性核查。原始 `claims/claims.verified.jsonl`、"
        "`outputs/verification.json`、`outputs/verification.md` 已在 apply 结束后"
        "按字节还原，原 run 的核查结论未被覆盖。",
        "",
        "## 让修复结果生效（proposal -> consumer）",
        "",
        "`claims.repaired.jsonl` 只是**提案**，不会自动生效。用它重新核查：",
        "",
        f"```bash\n{next_command}\n```",
        "",
    ])
    return "\n".join(lines)


def apply_repairs(run_dir: str | Path, plan: dict[str, Any] | None = None,
                  config: dict[str, Any] | None = None,
                  strategy: str = "safest") -> dict[str, Any]:
    """Apply strategy-approved candidates, re-verify, and report before/after.

    Writes ``claims/claims.repaired.jsonl`` (never ``claims.jsonl``),
    ``outputs/repair-verification.json`` and ``outputs/repair-verification.md``.
    A repair that makes a claim's verdict worse is rolled back and reported as
    ``rejected_regression``.  Original run artifacts are restored byte-for-byte.

    The repaired ledger is **staged** and only written to its final name after
    verification succeeds, atomically: an interrupted/crashed apply cannot leave
    a patched-but-unverified ``claims.repaired.jsonl`` behind.

    A downgrade to ``inference`` or a ``drop`` does not remove the risk, it only
    removes the verdict from the ledger.  The summary therefore reports
    ``laundered`` (original unsafe claims downgraded/dropped) and
    ``repaired_unsafe`` (risk-adjusted residual: after.unsafe + laundered), and
    the CLI exits non-zero while ``repaired_unsafe > 0``.
    """
    if strategy not in ("safest", "aggressive"):
        raise ValueError(f"unknown repair strategy: {strategy}")
    run_dir = Path(run_dir)
    if config is None:
        config = _default_config()
    if plan is None:
        plan = build_repair_plan(run_dir, config)

    base_claims = _base_claims(run_dir)
    base_by_id = {str(claim.get("claim_id") or ""): claim for claim in base_claims}
    before_verdicts = _before_verdicts(run_dir, base_claims, plan)
    before = _verdict_summary(before_verdicts, len(base_claims))

    items = list(plan.get("items") or [])
    selected: dict[str, dict[str, Any]] = {}
    change_order: list[str] = []
    change_by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        claim_id = str(item.get("claim_id") or "")
        if not claim_id:
            continue
        if claim_id in change_by_id:
            continue
        change_order.append(claim_id)
        change_by_id[claim_id] = {
            "claim_id": claim_id,
            "action": item.get("action"),
            "kind": None,
            "before_verdict": before_verdicts.get(claim_id),
            "after_verdict": None,
            "status": "skipped",
            "reason": "",
        }
        if claim_id not in base_by_id:
            change_by_id[claim_id]["reason"] = "claim 不在当前 ledger 中，无法应用"
            continue
        candidate = _choose_candidate(item.get("candidates") or [], strategy)
        if candidate is None:
            change_by_id[claim_id]["reason"] = "没有符合策略的安全候选（留给人工）"
            continue
        selected[claim_id] = candidate
        change_by_id[claim_id]["kind"] = candidate.get("kind")

    repaired_path = run_dir / "claims" / "claims.repaired.jsonl"
    staged_path = run_dir / "claims" / (
        f".claims.repaired.staged-{os.getpid()}-{threading.get_ident()}.jsonl"
    )
    rejected: dict[str, str] = {}
    after_rows: list[dict[str, Any]] = []
    after_summary: dict[str, Any] = {}
    import verify as verify_mod  # local import keeps plan-only use lightweight

    try:
        with _preserve_verification_artifacts(run_dir):
            # Stage first: verify_all needs a readable ledger, but the final
            # deliverable must not appear until it passed verification.
            staged_claims = _build_ledger(base_claims, selected)
            util.write_jsonl(staged_path, staged_claims)
            if staged_claims:
                after_summary = verify_mod.verify_all(
                    run_dir, config, claims_path=staged_path
                )
                after_rows = util.read_jsonl(
                    run_dir / "claims" / "claims.verified.jsonl"
                )
            else:
                # ``aggressive`` may legitimately drop every claim.  The
                # verifier refuses an empty ledger (cannot audit), but "nothing
                # left to verify" is a valid (laundered) repair outcome: report
                # it explicitly instead of crashing.
                after_summary = {
                    "claims": 0, "counts": {}, "unsafe": 0, "failed": 0,
                }
                after_rows = []
            after_by_id = {
                str(row.get("claim_id") or ""): str(row.get("verdict") or "")
                for row in after_rows
            }
            for claim_id, candidate in selected.items():
                if str(candidate.get("kind")) == "drop":
                    continue  # removing an unsupported claim cannot be a regression
                if _is_regression(before_verdicts.get(claim_id), after_by_id.get(claim_id)):
                    rejected[claim_id] = after_by_id.get(claim_id, "unknown")
            if rejected:
                for claim_id in rejected:
                    selected.pop(claim_id, None)
                util.write_jsonl(staged_path, _build_ledger(base_claims, selected))
                after_summary = verify_mod.verify_all(
                    run_dir, config, claims_path=staged_path
                )
                after_rows = util.read_jsonl(
                    run_dir / "claims" / "claims.verified.jsonl"
                )
        # The repaired ledger is delivered with its post-repair verdicts; the
        # write is atomic so an interruption leaves the old complete file (or
        # no file), never a truncated one.
        util.write_jsonl(repaired_path, after_rows)
    finally:
        try:
            if staged_path.exists():
                staged_path.unlink()
        except OSError:
            pass

    final_by_id = {
        str(row.get("claim_id") or ""): str(row.get("verdict") or "")
        for row in after_rows
    }
    applied = 0
    for claim_id in change_order:
        change = change_by_id[claim_id]
        candidate = selected.get(claim_id)
        if candidate is not None:
            change["status"] = (
                "dropped" if str(candidate.get("kind")) == "drop" else "applied"
            )
            change["after_verdict"] = final_by_id.get(
                claim_id, "dropped" if change["status"] == "dropped" else None
            )
            change["reason"] = str(candidate.get("label") or "")
            change["regression_risk"] = bool(candidate.get("regression_risk"))
            applied += 1
        elif claim_id in rejected:
            change["status"] = "rejected_regression"
            change["after_verdict"] = final_by_id.get(claim_id)
            change["rejected_verdict"] = rejected[claim_id]
            change["reason"] = (
                f"应用后 verdict 变差（{before_verdicts.get(claim_id)} → "
                f"{rejected[claim_id]}），已回滚"
            )
        else:
            # Skipped claims were re-verified too: report their unchanged verdict.
            change["after_verdict"] = final_by_id.get(
                claim_id, before_verdicts.get(claim_id)
            )
    changes = [change_by_id[claim_id] for claim_id in change_order]
    for change in changes:
        # Alias keys make the before/after pair easy to consume by name.
        change.setdefault("old_verdict", change.get("before_verdict"))
        change.setdefault("new_verdict", change.get("after_verdict"))
    skipped = sum(1 for change in changes if change["status"] == "skipped")

    # Risk accounting: dropping/downgrading an unsafe claim removes its verdict
    # from the ledger but does not produce evidence for it.  Such claims must not
    # be reported as "fixed" (F10); they stay in the risk count as `laundered`.
    laundered_claims: list[dict[str, Any]] = []
    for claim_id in change_order:
        candidate = selected.get(claim_id)
        if candidate is None:
            continue
        kind = str(candidate.get("kind") or "")
        if kind not in ("downgrade_to_inference", "drop"):
            continue
        if str(before_verdicts.get(claim_id) or "") not in UNSAFE_VERDICTS:
            continue
        laundered_claims.append({
            "claim_id": claim_id,
            "kind": kind,
            "before_verdict": before_verdicts.get(claim_id),
            "after_verdict": final_by_id.get(claim_id, "dropped"),
            "label": candidate.get("label"),
        })
    after_unsafe_ids = sorted(
        claim_id for claim_id, verdict in final_by_id.items()
        if verdict in UNSAFE_VERDICTS
    )
    laundered = len(laundered_claims)
    repaired_unsafe = len(after_unsafe_ids) + laundered

    counts = after_summary.get("counts") or {}
    after = {
        "claims": len(after_rows),
        "counts": counts,
        "unsafe": int(after_summary.get("unsafe", 0)),
        "failed": int(after_summary.get("failed", 0)),
        "unsafe_claims": after_unsafe_ids,
    }
    run_ref = str(run_dir.resolve())
    repaired_ref = str(repaired_path.resolve())
    repaired_ledger = {
        "path": str(repaired_path),
        "status": "proposal",
        "auto_applied": False,
        "consumer": "verify --claims",
        "next_command": (
            f'python scripts/verify.py --run "{run_ref}" '
            f'--claims "{repaired_ref}"'
        ),
        "overwrite_command": (
            f'vr verify --run "{run_ref}" --claims "{repaired_ref}"'
        ),
        "warning": (
            "claims.repaired.jsonl 只是提案，不会自动生效（不是 --use-repaired 语义）；"
            "`python scripts/verify.py --claims` 只读该文件重新核查"
            "（重写 claims.verified.jsonl），不改 claims.jsonl；"
            "`vr verify --claims` 会用它覆盖 claims/claims.jsonl（现有语义），"
            "执行前请先备份原 ledger。"
        ),
    }
    summary: dict[str, Any] = {
        "run": str(run_dir),
        "strategy": strategy,
        "applied": applied,
        "skipped": skipped,
        "rejected_regression": len(rejected),
        "before": before,
        "after": after,
        "repaired_unsafe": repaired_unsafe,
        "laundered": laundered,
        "laundered_claims": laundered_claims,
        "changes": changes,
        "claims_path": str(repaired_path),
        "repaired_ledger": repaired_ledger,
        "verification_json": str(run_dir / "outputs" / "repair-verification.json"),
        "verification_md": str(run_dir / "outputs" / "repair-verification.md"),
    }
    util.write_json(run_dir / "outputs" / "repair-verification.json", summary)
    (run_dir / "outputs").mkdir(parents=True, exist_ok=True)
    util.atomic_write_text(
        run_dir / "outputs" / "repair-verification.md",
        _render_verification_markdown(summary) + "\n",
    )
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a repair plan (with rewrite candidates) for failed claims."
    )
    parser.add_argument("--run", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--candidates", action="store_true",
        help="Accepted for compatibility; candidates are always included in the plan.",
    )
    parser.add_argument(
        "--apply", choices=["safest", "aggressive"], default=None,
        help="Apply candidates, re-run deterministic verification, write claims.repaired.jsonl.",
    )
    parser.add_argument(
        "--llm", nargs="?", const="dry-run", default=None, metavar="PROVIDER",
        help="Run llm_verify.verify_run(provider=...) first (dry-run by default; no network).",
    )
    args = parser.parse_args(argv)
    run_dir = workspace.find_run(args.run)
    config = _default_config()

    if args.llm is not None:
        try:
            import llm_verify
        except ImportError as exc:  # noqa: BLE001
            print(f"[repair] 无法导入 llm_verify: {exc}", file=sys.stderr)
            return 2
        provider = str(args.llm or "").strip()
        if not provider:
            provider = str(
                (config.get("verification", {}).get("llm", {}) or {}).get("provider")
                or "command"
            )
        llm_summary = llm_verify.verify_run(run_dir, config, provider=provider)
        if not args.json:
            print(
                f"llm verify: provider={provider} "
                f"claims={llm_summary.get('claims')} skipped={llm_summary.get('skipped')}"
            )

    plan = build_repair_plan(run_dir, config)
    if args.apply:
        result = apply_repairs(run_dir, plan, config, strategy=args.apply)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            before, after = result["before"], result["after"]
            laundered = int(result.get("laundered", 0) or 0)
            repaired_unsafe = int(
                result.get("repaired_unsafe", after.get("unsafe", 0)) or 0
            )
            print(f"strategy: {result['strategy']}")
            print(
                f"applied: {result['applied']} / skipped: {result['skipped']} "
                f"/ rejected_regression: {result['rejected_regression']}"
            )
            print(
                f"unsafe: {before['unsafe']} -> {after['unsafe']} "
                f"(counts {json.dumps(before['counts'], ensure_ascii=False)} -> "
                f"{json.dumps(after['counts'], ensure_ascii=False)})"
            )
            print(
                f"repaired_unsafe: {repaired_unsafe} "
                f"(after.unsafe={after['unsafe']} + laundered={laundered})"
            )
            if laundered:
                print(
                    f"WARNING: laundered={laundered} —— 这些原 unsafe 的 claim 只是被"
                    "降级为 inference 或直接 drop，没有产生新证据，不能当作已修复；"
                    f"repaired_unsafe={repaired_unsafe}，需要人工确认。"
                )
                for claim in result.get("laundered_claims") or []:
                    print(
                        f"  - {claim.get('claim_id')}: {claim.get('kind')} "
                        f"({claim.get('before_verdict')} -> "
                        f"{claim.get('after_verdict')})"
                    )
            print(f"repaired claims: {result['claims_path']}")
            print(f"verification: {result['verification_md']}")
            ledger = result.get("repaired_ledger") or {}
            if ledger.get("next_command"):
                print(f"next (proposal -> consumer): {ledger['next_command']}")
            if ledger.get("warning"):
                print(f"note: {ledger['warning']}")
        return 0 if int(result.get("repaired_unsafe", 0) or 0) == 0 else 1

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(f"repair items: {plan['repair_items']}")
        print(f"candidates: {plan.get('candidate_total', 0)}")
        print(
            "candidates with regression risk: "
            f"{plan.get('candidate_regression_risk', 0)}"
        )
        print(f"by action: {json.dumps(plan['by_action'], ensure_ascii=False)}")
        print(f"by candidate: {json.dumps(plan.get('by_candidate', {}), ensure_ascii=False)}")
        print(f"plan: {run_dir / 'outputs' / 'repair-plan.md'}")
        if args.candidates:
            for item in plan["items"]:
                kinds = ", ".join(
                    f"{candidate['kind']}({candidate['confidence']})"
                    for candidate in item.get("candidates") or []
                )
                print(f"  {item['claim_id']}: {kinds or 'no candidate'}")
    return 0 if plan["repair_items"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
