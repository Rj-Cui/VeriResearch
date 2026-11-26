"""Render a report skeleton and evidence summary from the verified claim ledger."""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import verify as verify_mod  # noqa: E402
import workspace  # noqa: E402

ACCEPTED_VERDICTS = {"supported", "inference"}
WEAK_VERDICTS = {"partially_supported", "stale", "ambiguous"}
# The wide gate: same set as ``verify`` / ``audit``.  A report is a publishable
# artifact, so it must fail whenever the ledger it renders is unsafe -- printing
# ``not_found`` rows and still exiting 0 was the F7 "three different answers"
# bug.
UNSAFE_VERDICTS = (
    "not_found", "contradicted", "partially_supported", "stale", "ambiguous",
)
# Same ordering as repair.VERDICT_SEVERITY: only used to detect a V3 verdict that
# is *weaker* than the current deterministic verdict (i.e. based on old tests).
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


def _cell(value) -> str:
    text = "" if value is None else str(value)
    text = html.escape(text)
    text = text.replace("|", "\\|").replace("\n", "<br>")
    return text


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def _gate_summary(claims: list[dict]) -> dict:
    """The report's release gate, computed from the verdicts this report renders.

    ``unsafe`` is the wide set used by ``vr verify`` / ``vr audit`` so the three
    entry points cannot disagree again (F7).  ``rc`` is what ``main`` returns.
    """
    counts: dict[str, int] = {}
    for claim in claims:
        verdict = str(claim.get("verdict") or "pending")
        counts[verdict] = counts.get(verdict, 0) + 1
    unsafe_by_verdict = {
        verdict: int(counts.get(verdict, 0))
        for verdict in UNSAFE_VERDICTS
        if int(counts.get(verdict, 0))
    }
    unsafe = sum(unsafe_by_verdict.values())
    return {
        "rc": 1 if unsafe else 0,
        "claims": len(claims),
        "counts": counts,
        "failed": int(counts.get("not_found", 0)) + int(counts.get("contradicted", 0)),
        "unsafe": unsafe,
        "unsafe_by_verdict": unsafe_by_verdict,
    }


def _llm_ledger_stale(run_dir: Path) -> str:
    """Why the merged V3 ledger must not be rendered, or "" when it is usable.

    A stale ``claims.llm-verified.jsonl`` used to be rendered silently (F7): the
    report table showed the old V3 ``supported`` even after the deterministic
    ledger had been re-verified to ``not_found``.  Four independent signals:

    1. the LLM ledger is older than ``claims.jsonl`` (the ledger was edited
       after the LLM pass);
    2. a claim text changed after the LLM pass;
    3. the deterministic verdict recorded in the LLM ledger differs from the
       current ``claims.verified.jsonl`` (e.g. a snapshot was edited and the
       run re-verified, so the V3 conclusion is based on old evidence);
    4. for older ledgers without that field: the V3 verdict is *weaker* than
       the current deterministic verdict (a stale V3 must not pass the gate).
    """
    llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
    if not llm_path.is_file():
        return ""
    raw_path = run_dir / "claims" / "claims.jsonl"
    reasons: list[str] = []
    try:
        if raw_path.is_file() and llm_path.stat().st_mtime_ns < raw_path.stat().st_mtime_ns:
            reasons.append(
                "claims.llm-verified.jsonl 比 claims.jsonl 旧"
                "（LLM 复核之后 ledger 又被改过）"
            )
    except OSError:
        pass
    try:
        llm_rows = util.read_jsonl(llm_path)
        raw_by_id = {
            str(row.get("claim_id")): row for row in util.read_jsonl(raw_path)
        } if raw_path.is_file() else {}
        verified_by_id = {
            str(row.get("claim_id")): str(row.get("verdict") or "")
            for row in util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
        }
    except (OSError, ValueError) as exc:
        # A corrupt LLM ledger must not crash the report renderer: fall back to
        # the deterministic ledger and say why.
        reasons.append(
            "claims.llm-verified.jsonl 无法读取/解析"
            f"（{type(exc).__name__}: {exc}）"
        )
        return "；".join(reasons[:2])
    for row in llm_rows:
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            continue
        raw = raw_by_id.get(claim_id)
        if raw is not None and str(row.get("text") or "") != str(raw.get("text") or ""):
            reasons.append(f"claim {claim_id} 的文本在 LLM 复核之后被改过")
            break
        recorded = str(row.get("deterministic_verdict") or "")
        current = verified_by_id.get(claim_id)
        if recorded and current and recorded != current:
            reasons.append(
                f"claim {claim_id} 的确定性结论已从 {recorded} 变为 {current}"
                "（LLM 判定基于旧核查）"
            )
            break
        final = str(row.get("verdict") or "")
        if (
            final
            and current
            and VERDICT_SEVERITY.get(final, 2) < VERDICT_SEVERITY.get(current, 2)
        ):
            # Older ledgers have no ``deterministic_verdict`` field; a V3 verdict
            # weaker than the fresh deterministic one can only come from stale
            # evidence (e.g. the snapshot was edited after the LLM pass).
            reasons.append(
                f"claim {claim_id} 的 V3 结论 {final} 比当前确定性核查 {current} "
                "宽松（基于旧证据）"
            )
            break
    return "；".join(reasons[:2])


def _load_claims(run_dir: Path) -> tuple[list[dict], bool, str]:
    """Pick the ledger to render: (claims, has_llm, v3_stale_warning).

    The LLM ledger is preferred only when it covers every deterministic claim
    **and** is not stale.  A stale V3 ledger is never rendered silently: the
    deterministic ledger wins and the report carries a ``V3 stale`` warning.
    Deterministic fields are merged in so older runs still show evidence level.
    """
    llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
    verified = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
    verified_by_id = {str(row.get("claim_id")): row for row in verified}
    stale = _llm_ledger_stale(run_dir)
    if llm_path.exists() and not stale:
        claims = util.read_jsonl(llm_path)
        if claims and (not verified or len(claims) >= len(verified)):
            merged = []
            for claim in claims:
                base = dict(verified_by_id.get(str(claim.get("claim_id")), {}))
                base.update({k: v for k, v in claim.items() if v is not None})
                merged.append(base)
            return merged, True, ""
    if verified:
        return verified, False, stale
    return util.read_jsonl(run_dir / "claims" / "claims.jsonl"), False, stale


def render(run_dir: str | Path, title: str, narrative_path: str | Path | None = None) -> Path:
    run_dir = Path(run_dir)
    claims, has_llm, stale_warning = _load_claims(run_dir)
    sources = util.read_jsonl(run_dir / "sources.jsonl")
    counts: dict[str, int] = {}
    for claim in claims:
        verdict = str(claim.get("verdict") or "pending")
        counts[verdict] = counts.get(verdict, 0) + 1
    failed = int(counts.get("not_found", 0)) + int(counts.get("contradicted", 0))
    gate = _gate_summary(claims)
    accepted = [c for c in claims if str(c.get("verdict")) in ACCEPTED_VERDICTS]
    weak = [c for c in claims if str(c.get("verdict")) in WEAK_VERDICTS]
    rejected = [
        c for c in claims
        if str(c.get("verdict")) not in ACCEPTED_VERDICTS | WEAK_VERDICTS
    ]

    claim_rows = []
    for claim in accepted:
        row = [f"[{claim.get('claim_id') or ''}]", str(claim.get("text") or "")]
        if has_llm:
            row.extend([
                str(claim.get("deterministic_verdict") or "-"),
                str(claim.get("llm_verdict") or "-"),
            ])
        row.extend([
            str(claim.get("verdict") or "pending"),
            str(claim.get("evidence_level") or "-"),
            str(claim.get("source_id") or "-"),
            str(claim.get("quote") or "")[:160],
        ])
        claim_rows.append(row)
    weak_rows = []
    for claim in weak:
        weak_rows.append([
            f"[{claim.get('claim_id') or ''}]",
            str(claim.get("text") or ""),
            str(claim.get("verdict") or "pending"),
            str(claim.get("notes") or claim.get("llm_reason") or "-"),
            str(claim.get("source_id") or "-"),
            str(claim.get("quote") or "")[:120],
        ])
    rejected_rows = []
    for claim in rejected:
        rejected_rows.append([
            f"[{claim.get('claim_id') or ''}]",
            str(claim.get("text") or ""),
            str(claim.get("verdict") or "pending"),
            str(claim.get("notes") or claim.get("llm_reason") or "-"),
            str(claim.get("source_id") or "-"),
            str(claim.get("quote") or "")[:120],
        ])
    source_rows = []
    for source in sources:
        source_rows.append([
            str(source.get("source_id") or ""),
            str(source.get("title") or "")[:80],
            str(source.get("url") or ""),
            str(source.get("published_at") or "-"),
            str(source.get("fetched_at") or ""),
            str(source.get("snapshot_path") or ""),
            str(source.get("content_hash") or "")[:20],
        ])
    independence = verify_mod.source_independence(sources, claims)
    independence_block = [
        "## 来源独立性",
        "",
        f"- Unique sources: {independence['unique_sources']}",
        f"- Unique domains: {independence['unique_domains']}",
        f"- Unique publishers: {independence['unique_publishers']}",
        f"- Duplicate content groups: `{json.dumps(independence['duplicate_content_groups'], ensure_ascii=False)}`",
        f"- Citations per source: `{json.dumps(independence['citations_per_source'], ensure_ascii=False)}`",
    ]
    if independence["single_source_warning"]:
        independence_block.append(
            "- **Warning**: multiple claims rely on one domain; do not present them as independent corroboration."
        )
    independence_block.append("")

    narrative = None
    if narrative_path:
        narrative = Path(narrative_path).read_text(encoding="utf-8")
    elif (run_dir / "outputs" / "narrative.md").exists():
        narrative = (run_dir / "outputs" / "narrative.md").read_text(encoding="utf-8")
    if narrative:
        narrative_block = [narrative.strip(), ""]
    else:
        narrative_block = [
            "## 摘要",
            "",
            "（由宿主 agent 基于 claim ledger 填写；不得引入 ledger 之外的事实。）",
            "",
        ]

    gate_line = (
        f"- Gate: rc={gate['rc']} · unsafe={gate['unsafe']} "
        f"（not_found+contradicted={gate['failed']}；"
        f"unsafe 明细 `{json.dumps(gate['unsafe_by_verdict'], ensure_ascii=False)}`）"
    )
    summary_block = [
        f"- Claims: {len(claims)}",
        f"- Counts: `{json.dumps(counts, ensure_ascii=False)}`",
        f"- Failed (not_found + contradicted): {failed}",
        f"- Weak evidence (partially_supported / stale / ambiguous): {len(weak)}",
        gate_line,
        "- Independent LLM verification: `outputs/llm-verification.md`" if has_llm else "",
    ]
    if stale_warning:
        summary_block.append(
            f"- **V3 stale**: {stale_warning}；本报告改用确定性 ledger，"
            "未使用旧 LLM 判定。"
        )
    summary_block.append("")

    body = [
        f"# {title}",
        "",
        "> 由 VeriResearch 生成。事实以 claim ledger 为准；推断已标注。",
        "",
        *narrative_block,
        "## 核查摘要",
        "",
        *summary_block,
        "## 事实与证据",
        "",
        _table(
            ["ID", "Claim", "Det", "LLM", "Final", "Level", "Source", "Quote"]
            if has_llm else ["ID", "Claim", "Verdict", "Level", "Source", "Quote"],
            claim_rows,
        ) if claim_rows else "（无通过核查的 claim）",
        "",
        "## 证据不足（不得当作事实使用）",
        "",
        _table(
            ["ID", "Claim", "Verdict", "Notes", "Source", "Quote"],
            weak_rows,
        ) if weak_rows else "（无）",
        "",
        "## 未通过核查",
        "",
        _table(
            ["ID", "Claim", "Verdict", "Notes", "Source", "Quote"],
            rejected_rows,
        ) if rejected_rows else "（无）",
        "",
        *independence_block,
        "## 来源",
        "",
        _table(
            ["ID", "Title", "URL", "Published", "Fetched", "Snapshot", "Hash"],
            source_rows,
        ) if source_rows else "（无来源）",
        "",
        "## 边界",
        "",
        "- `supported`：引文在快照中匹配，关键值/期间/单位/claim 中的数字在引文中出现。",
        "- `partially_supported`：引文匹配，但值/期间/单位/claim 数字缺失或不一致。",
        "- `not_found`：没有来源、快照、引文，引文不在快照中，或快照哈希/路径校验失败。",
        "- `stale`：来源超过时效窗口。",
        "- `ambiguous`：快照相关但无法判定，需要人工复核。",
        "- `inference`：推断，不作为事实。",
        "- `V1`：引文匹配；`V2`：引文 + 关键值/期间/单位/数字；`V3`：V2 + 独立 LLM 支持 + 快照哈希校验。",
        "- `Gate`：与 `vr verify` / `vr audit` 同口径；`unsafe` = "
        "not_found + contradicted + partially_supported + stale + ambiguous，"
        "unsafe > 0 时 `scripts/report.py` 退出码为 1。",
        "",
    ]
    out = run_dir / "outputs" / "report.md"
    util.atomic_write_text(out, "\n".join(body))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a report skeleton.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--title", required=True)
    args = parser.parse_args(argv)
    run_dir = workspace.find_run(args.run)
    claims, _has_llm, stale_warning = _load_claims(run_dir)
    gate = _gate_summary(claims)
    out = render(run_dir, args.title)
    workspace.update_manifest(
        run_dir, status="completed", finished_at=util.now_iso()
    )
    payload = {"report": str(out), "gate": gate, "v3_stale": bool(stale_warning)}
    if stale_warning:
        payload["v3_stale_reason"] = stale_warning
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if stale_warning:
        print(
            f"[report] V3 stale: {stale_warning}；已改用确定性 ledger，"
            "报告不会展示旧 LLM 判定。",
            file=sys.stderr,
        )
    return int(gate["rc"])


if __name__ == "__main__":
    raise SystemExit(main())
