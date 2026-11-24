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


def _load_claims(run_dir: Path) -> tuple[list[dict], bool]:
    """Prefer the LLM ledger only when it covers every deterministic claim.

    A capped run still writes every claim (unprocessed ones as
    ``llm_verdict=skipped``), so length is the useful completeness check.
    Deterministic fields are merged in so older runs still show evidence level.
    """
    llm_path = run_dir / "claims" / "claims.llm-verified.jsonl"
    verified = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
    verified_by_id = {str(row.get("claim_id")): row for row in verified}
    if llm_path.exists():
        claims = util.read_jsonl(llm_path)
        if claims and (not verified or len(claims) >= len(verified)):
            merged = []
            for claim in claims:
                base = dict(verified_by_id.get(str(claim.get("claim_id")), {}))
                base.update({k: v for k, v in claim.items() if v is not None})
                merged.append(base)
            return merged, True
    if verified:
        return verified, False
    return util.read_jsonl(run_dir / "claims" / "claims.jsonl"), False


def render(run_dir: str | Path, title: str, narrative_path: str | Path | None = None) -> Path:
    run_dir = Path(run_dir)
    claims, has_llm = _load_claims(run_dir)
    sources = util.read_jsonl(run_dir / "sources.jsonl")
    counts: dict[str, int] = {}
    for claim in claims:
        verdict = str(claim.get("verdict") or "pending")
        counts[verdict] = counts.get(verdict, 0) + 1
    failed = int(counts.get("not_found", 0)) + int(counts.get("contradicted", 0))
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

    body = [
        f"# {title}",
        "",
        "> 由 VeriResearch 生成。事实以 claim ledger 为准；推断已标注。",
        "",
        *narrative_block,
        "## 核查摘要",
        "",
        f"- Claims: {len(claims)}",
        f"- Counts: `{json.dumps(counts, ensure_ascii=False)}`",
        f"- Failed (not_found + contradicted): {failed}",
        f"- Weak evidence (partially_supported / stale / ambiguous): {len(weak)}",
        "- Independent LLM verification: `outputs/llm-verification.md`" if has_llm else "",
        "",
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
        "",
    ]
    out = run_dir / "outputs" / "report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(body), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a report skeleton.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--title", required=True)
    args = parser.parse_args(argv)
    run_dir = workspace.find_run(args.run)
    out = render(run_dir, args.title)
    workspace.update_manifest(
        run_dir, status="completed", finished_at=util.now_iso()
    )
    print(json.dumps({"report": str(out)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
