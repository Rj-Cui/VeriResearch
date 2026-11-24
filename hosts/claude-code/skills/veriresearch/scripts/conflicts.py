"""Cross-source numeric conflict detection.

The deterministic verifier checks each claim against its own snapshot.  It cannot
notice that two *different* sources give different numbers for what looks like
the same metric and period -- which is the most expensive kind of citation error
in Chinese market research (口径分裂).

Two levels are reported, and the difference matters:

``conflicts``
    Same unit, same period, and a highly similar **metric head** (the words
    directly before the number, with structural words removed), but different
    values from different sources.  These are likely the same metric measured
    under different statistical scopes.

``loose_groups``
    Same unit and period but a different-looking metric head (for example
    营收规模 vs IP 改编市场规模).  These are *not* claimed as conflicts; they are
    listed so a human can confirm whether the report is mixing scopes.

Nothing here decides which number is right.  Two numbers can legitimately
differ because the scopes differ; the audit conclusion is "the report must show
both and name the scope".
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

HEAD_CHARS = 16
CONFLICT_THRESHOLD = 0.70
MIN_SPREAD = 0.005  # ignore <0.5% differences: rounding noise

_PUNCT_SPLIT_RE = re.compile(r"[，,。；;：:（）()\[\]【】、\s]")
_DIGITS_RE = re.compile(r"[0-9]+")
# Structural words carry no metric identity.  They are removed before comparing
# metric heads so that 网络文学市场营收规模 and 网络文学营收规模 compare equal,
# while 网络文学营收 and 网络文学出海 stay different (营收/出海 are the metric).
_STRUCTURAL_RE = re.compile(
    "|".join(
        re.escape(word)
        for word in sorted(
            (
                "数据显示", "数据来源", "报告称", "报告显示", "据初步统计", "据统计", "根据",
                "年度", "全国", "中国", "市场规模", "规模", "市场",
                "达到", "约为", "约达", "超过", "逾", "已达", "共计", "合计", "累计",
                "同比增长", "环比增长", "增长", "下降", "分别", "同比", "环比",
                "其中", "以及", "方面", "以上", "左右", "达到",
                "达", "约", "为", "是", "已", "将", "至", "到",
                "在", "的", "了", "共", "和", "与", "统计", "据",
                "年", "月", "日", "季度", "上半年", "下半年",
            ),
            key=len,
            reverse=True,
        )
    ),
    re.UNICODE,
)

_UNIT_ALIASES = {
    "％": "%",
    "亿": "亿元",
    "万": "万",
    "万元": "万元",
    "元": "元",
    "万人": "万人",
    "万部": "万部",
}


def normalize_unit(unit: Any) -> str:
    """Fold unit spellings so '亿' and '亿元' group together."""
    raw = str(unit or "").strip().replace(" ", "")
    if not raw:
        return ""
    return _UNIT_ALIASES.get(raw, raw)


def normalize_period(period: Any) -> str:
    raw = str(period or "").strip()
    if not raw:
        return ""
    match = re.search(r"(20\d{2})", raw)
    if not match:
        return raw.lower()
    year = match.group(1)
    quarter = re.search(r"第?([一二三四1-4])\s*季度", raw)
    half = re.search(r"(上半年|下半年)", raw)
    suffix = ""
    if quarter:
        suffix = "-Q" + {"一": "1", "二": "2", "三": "3", "四": "4"}.get(
            quarter.group(1), quarter.group(1)
        )
    elif half:
        suffix = "-" + half.group(1)
    return year + suffix


def metric_head(claim_text: str, value_text: str | None = None) -> str:
    """Normalized words directly before the claim's number.

    ``2024 年中国网络文学市场营收规模达 495.50 亿元`` -> ``网络文学营收``
    """
    text = str(claim_text or "")
    position = -1
    if value_text:
        token = str(value_text).strip()
        for candidate in (token, token.rstrip("0").rstrip(".")):
            position = text.find(candidate)
            if position >= 0:
                break
    if position < 0:
        numbers = util.numeric_tokens(text)
        if numbers:
            position = text.find(numbers[0])
    prefix = text[:position] if position > 0 else text[-HEAD_CHARS:]
    prefix = re.sub(r"\s+", "", prefix)
    head = _PUNCT_SPLIT_RE.split(prefix)[-1]
    head = _STRUCTURAL_RE.sub("", head)
    head = _DIGITS_RE.sub("", head)
    head = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", head)
    return head[-HEAD_CHARS:]


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", text or "")
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[index:index + 2] for index in range(len(cleaned) - 1)}


def head_similarity(left: str, right: str) -> float:
    """Symmetric Dice similarity over character bigrams.

    ``min()`` is deliberately avoided: it lets a very short head match any
    longer head that contains it.
    """
    left_set, right_set = _bigrams(left), _bigrams(right)
    if not left_set or not right_set:
        return 0.0
    return 2 * len(left_set & right_set) / (len(left_set) + len(right_set))


def _canonical_value(value: Any) -> str | None:
    if value is None:
        return None
    return util.canonical_number(value)


def _collect_items(claims: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for claim in claims:
        if str(claim.get("claim_type") or "fact") != "fact":
            continue
        if claim.get("value") is None:
            continue
        # A claim whose own evidence failed cannot prove a conflict.
        if str(claim.get("verdict") or "pending") not in ("supported", "partially_supported"):
            continue
        canonical = _canonical_value(claim.get("value"))
        if canonical is None:
            continue
        value_text = str(claim.get("value"))
        items.append(
            {
                "claim_id": str(claim.get("claim_id") or ""),
                "source_id": str(claim.get("source_id") or ""),
                "value": canonical,
                "value_text": value_text,
                "unit": normalize_unit(claim.get("unit")),
                "period": normalize_period(claim.get("period")),
                "head": metric_head(str(claim.get("text") or ""), value_text),
                "text": str(claim.get("text") or ""),
                "quote": str(claim.get("quote") or ""),
            }
        )
    return items


def _group(items: list[dict[str, Any]],
           threshold: float) -> list[list[dict[str, Any]]]:
    """Union-find over items that look like the same metric."""
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for i, left in enumerate(items):
        for j in range(i + 1, len(items)):
            right = items[j]
            if left["unit"] != right["unit"] or left["period"] != right["period"]:
                continue
            if head_similarity(left["head"], right["head"]) < threshold:
                continue
            union(i, j)

    buckets: dict[int, list[dict[str, Any]]] = {}
    for index, item in enumerate(items):
        buckets.setdefault(find(index), []).append(item)
    return [bucket for bucket in buckets.values() if len(bucket) > 1]


def _spread(values: Iterable[str]) -> float:
    numeric: list[float] = []
    for value in values:
        try:
            numeric.append(float(value))
        except (TypeError, ValueError):
            continue
    if len(numeric) < 2:
        return 0.0
    high, low = max(numeric), min(numeric)
    if high == 0:
        return 0.0
    return (high - low) / abs(high)


def detect_conflicts(claims: Iterable[dict[str, Any]],
                     threshold: float = CONFLICT_THRESHOLD) -> dict[str, Any]:
    """Return possible cross-source numeric conflicts and loose same-period groups."""
    items = _collect_items(claims)
    groups = _group(items, float(threshold))

    conflicts: list[dict[str, Any]] = []
    loose: list[dict[str, Any]] = []

    def describe(group: list[dict[str, Any]]) -> dict[str, Any]:
        ordered = sorted(group, key=lambda item: str(item["claim_id"]))
        spread = _spread(item["value"] for item in ordered)
        return {
            "unit": ordered[0]["unit"],
            "period": ordered[0]["period"],
            "metric_head": ordered[0]["head"],
            "spread": round(spread, 4),
            "values": [
                {
                    "claim_id": item["claim_id"],
                    "source_id": item["source_id"],
                    "value": item["value_text"],
                    "text": item["text"],
                    "quote": item["quote"][:200],
                }
                for item in ordered
            ],
        }

    for group in groups:
        values = {item["value"] for item in group}
        sources = {item["source_id"] for item in group if item["source_id"]}
        if len(values) < 2 or len(sources) < 2:
            continue
        entry = describe(group)
        if entry["spread"] < MIN_SPREAD:
            continue
        entry["kind"] = "same_metric_conflict"
        entry["confidence"] = "high" if entry["spread"] >= 0.05 else "medium"
        entry["note"] = (
            "同单位、同期间、指标名称高度相似，但不同来源给出不同数值；"
            "多半是统计口径不同，报告必须并列说明，不得相加、取平均或只留一个。"
        )
        conflicts.append(entry)

    # Loose groups: same unit and same period, *any* metric.  These are not
    # conflicts; they are the list a human needs in order to see that a report
    # quotes several different numbers for the same period and unit (口径分裂).
    conflict_ids = {
        value["claim_id"] for conflict in conflicts for value in conflict["values"]
    }
    by_unit_period: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        if item["claim_id"] in conflict_ids:
            continue
        if not item["unit"] or not item["period"]:
            continue
        by_unit_period.setdefault((item["unit"], item["period"]), []).append(item)
    loose: list[dict[str, Any]] = []
    for (unit, period), bucket in sorted(by_unit_period.items()):
        values = {item["value"] for item in bucket}
        sources = {item["source_id"] for item in bucket if item["source_id"]}
        if len(values) < 2 or len(sources) < 2:
            continue
        ordered = sorted(bucket, key=lambda item: str(item["claim_id"]))
        entry = describe(ordered)
        entry["kind"] = "same_period_same_unit"
        entry["confidence"] = "low"
        entry["note"] = (
            "同单位同期间出现多个不同数值但指标不同；请确认它们不是同一指标，"
            "或说明口径差异。这些数字不能相加，也不能互相替代。"
        )
        entry["truncated"] = max(0, len(ordered) - 6)
        entry["values"] = entry["values"][:6]
        loose.append(entry)

    conflicts.sort(key=lambda item: (-item["spread"], item["metric_head"]))
    loose.sort(key=lambda item: (-item["spread"], item["metric_head"]))
    return {
        "count": len(conflicts),
        "conflicts": conflicts,
        "loose_count": len(loose),
        "loose_groups": loose,
    }


def render_markdown(result: dict[str, Any]) -> str:
    lines = ["# 跨来源数值冲突", ""]
    conflicts = result.get("conflicts") or []
    loose = result.get("loose_groups") or []
    if not conflicts and not loose:
        lines.append("未发现同口径下不同来源互相矛盾的数值。这不等于没有口径问题：")
        lines.append("可能只是没有抓取到能互相印证的第二个来源。")
        lines.append("")
        return "\n".join(lines)

    if conflicts:
        lines.append(f"## 高置信冲突（{len(conflicts)} 组）")
        lines.append("")
        lines.append("同单位、同期间、指标名称高度相似，数值却不同。")
        lines.append("")
        for index, conflict in enumerate(conflicts, start=1):
            lines.append(
                f"### {index}. {conflict['metric_head'] or '指标未命名'}"
                f"（{conflict['period'] or '期间未知'}，{conflict['unit'] or '单位未知'}，"
                f"差异 {conflict['spread'] * 100:.1f}%）"
            )
            lines.append("")
            lines.append("| Claim | 来源 | 数值 | 原句 |")
            lines.append("|---|---|---|---|")
            for value in conflict["values"]:
                text = str(value.get("text") or "").replace("|", "\\|")
                lines.append(
                    f"| {value['claim_id']} | {value['source_id']} | {value['value']} | {text[:120]} |"
                )
            lines.append("")
            lines.append(f"> {conflict['note']}")
            lines.append("")

    if loose:
        lines.append(f"## 同期间不同指标（{len(loose)} 组，需要确认口径）")
        lines.append("")
        for index, group in enumerate(loose, start=1):
            values = "；".join(
                f"{item['value']}（{item['source_id']}）" for item in group["values"]
            )
            lines.append(
                f"{index}. {group['period']} / {group['unit']}：{values}"
            )
        lines.append("")
        lines.append("> 这些数值单位与期间相同但指标不同，不能相加，也不能互相替代。")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Detect cross-source numeric conflicts.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--claims", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    import workspace  # noqa: E402

    run_dir = workspace.find_run(args.run)
    claims_path = Path(args.claims) if args.claims else None
    if claims_path is None:
        for candidate in (
            run_dir / "claims" / "claims.llm-verified.jsonl",
            run_dir / "claims" / "claims.verified.jsonl",
            run_dir / "claims" / "claims.jsonl",
        ):
            if candidate.exists():
                claims_path = candidate
                break
    if claims_path is None or not claims_path.exists():
        raise SystemExit("no claim ledger found in the run")
    result = detect_conflicts(util.read_jsonl(claims_path))
    out = run_dir / "outputs" / "conflicts.json"
    util.write_json(out, result)
    (run_dir / "outputs" / "conflicts.md").write_text(render_markdown(result), encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"conflicts: {result['count']} (loose: {result['loose_count']}) -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
