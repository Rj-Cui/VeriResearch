"""Rule-based repair plan for claims that did not pass verification.

This script never rewrites claims or fetches sources.  It turns verifier notes
into a small, auditable action list so a host agent (or a human) can decide what
to fix: replace a quote, refetch a snapshot, find a newer source, split a claim,
or downgrade it to inference.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402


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


def build_plan(run_dir: str | Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    claims = _load_claims(run_dir)
    items = [
        suggest(claim)
        for claim in claims
        if str(claim.get("verdict") or "pending")
        not in ("supported", "inference")
    ]
    by_action: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    for item in items:
        by_action[item["action"]] = by_action.get(item["action"], 0) + 1
        by_severity[item["severity"]] = by_severity.get(item["severity"], 0) + 1
    plan = {
        "run": str(run_dir),
        "claims": len(claims),
        "repair_items": len(items),
        "by_action": by_action,
        "by_severity": by_severity,
        "items": items,
    }
    util.write_json(run_dir / "outputs" / "repair-plan.json", plan)
    lines = [
        "# Repair Plan",
        "",
        f"- Claims: {len(claims)}",
        f"- Repair items: {len(items)}",
        f"- By severity: `{json.dumps(by_severity, ensure_ascii=False)}`",
        f"- By action: `{json.dumps(by_action, ensure_ascii=False)}`",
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
    (run_dir / "outputs" / "repair-plan.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a repair plan for failed claims.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    run_dir = workspace.find_run(args.run)
    plan = build_plan(run_dir)
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(f"repair items: {plan['repair_items']}")
        print(f"by action: {json.dumps(plan['by_action'], ensure_ascii=False)}")
        print(f"plan: {run_dir / 'outputs' / 'repair-plan.md'}")
    return 0 if plan["repair_items"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
