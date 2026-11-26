"""Offline, reproducible benchmark for the report audit engine.

Every case ships its own sources + snapshots + report, so the benchmark needs no
network and gives the same score on any machine.  It answers the two questions
the product makes claims about:

* **recall** — of the errors we deliberately planted (fabricated number, wrong
  citation, reversed direction, unit/period mismatch, uncited claim, conflict),
  how many does the audit actually find?
* **false-alarm rate** — of the correct claims (controls), how many does it
  wrongly flag?

Exit code is non-zero when the measured numbers fall below the thresholds **or**
when the measured denominators disagree with the frozen ``meta`` block in
``cases.json`` (so relabeling an expectation cannot silently move it between the
recall and false-alarm denominators).  This can gate CI.

Usage::

    python scripts/bench.py
    python scripts/bench.py --case market-three-scopes --verbose
    python scripts/bench.py --write bench/RESULTS.md
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit as audit_mod  # noqa: E402
import config as config_mod  # noqa: E402
import util  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "bench" / "cases.json"
DEFAULT_MIN_RECALL = 0.9
DEFAULT_MAX_FALSE_ALARM = 0.1


def load_case_file(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return ``(meta, cases)`` from a case file; ``meta`` may be empty."""
    data = util.read_json(path, default=None)
    if not data or "cases" not in data:
        raise SystemExit(f"invalid bench case file: {path}")
    meta = data.get("meta")
    return (dict(meta) if isinstance(meta, dict) else {}), list(data["cases"])


def load_cases(path: Path) -> list[dict[str, Any]]:
    return load_case_file(path)[1]


def build_run(root: Path, case: dict[str, Any]) -> tuple[Path, Path]:
    """Materialise a self-contained run directory for one case."""
    run_dir = root / case["id"]
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    rows = []
    for source_id, source in case["sources"].items():
        text = str(source.get("text") or "")
        rel = f"snapshots/{source_id}.md"
        # write bytes so the sha256 of the file matches the recorded hash
        (run_dir / rel).write_bytes(text.encode("utf-8"))
        rows.append(
            {
                "source_id": source_id,
                "url": source.get("url"),
                "final_url": source.get("url"),
                "fetched_at": util.now_iso(),
                "status": 200,
                "status_source": "http",
                "content_hash": util.sha256_bytes(text.encode("utf-8")),
                "snapshot_path": rel,
                "title": source.get("title") or source_id,
                "publisher": source.get("publisher"),
                # Relative to the run, never a frozen calendar date: a hardcoded
                # date goes stale once the freshness window (18 months) passes
                # and turns the benchmark red for reasons unrelated to code.
                # A case may opt out of the freshness check with an explicit null.
                "published_at": source.get("published_at", util.now_iso()),
                "method": "bench",
            }
        )
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(run_dir / "manifest.json", {"run_id": case["id"], "status": "running"})
    report_path = run_dir / "report.md"
    report_path.write_bytes(case["report"].encode("utf-8"))
    return run_dir, report_path


def _find_claim(claims: list[dict[str, Any]], needle: str) -> dict[str, Any] | None:
    for claim in claims:
        if needle in str(claim.get("text") or ""):
            return claim
    return None


def evaluate_case(case: dict[str, Any], claims: list[dict[str, Any]],
                  summary: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(kind: str, label: str, expected: Any, actual: Any, ok: bool,
            why: str = "") -> None:
        checks.append(
            {
                "kind": kind,
                "label": label,
                "expected": expected,
                "actual": actual,
                "ok": ok,
                "why": why,
            }
        )

    detection_total = detection_ok = 0
    control_total = control_ok = 0

    for expectation in case.get("expect") or []:
        allowed = expectation["verdict"]
        if isinstance(allowed, str):
            allowed = [allowed]
        claim = _find_claim(claims, expectation["contains"])
        actual = str(claim.get("verdict")) if claim else None
        check_ok = actual in allowed
        is_control = "supported" in allowed
        if is_control:
            # A control only counts as passed when the claim is *fully*
            # supported.  The case file may tolerate a degraded verdict
            # (cross-language), but the project's own definition of a false
            # alarm is "a correct claim judged unsafe", so partially_supported /
            # stale / ambiguous / not_found / missing all count as a miss here.
            control_total += 1
            control_ok += int(actual == "supported")
            kind = "control"
        else:
            # Injected errors accept any of the unsafe verdicts listed by the
            # case (e.g. not_found or partially_supported).
            detection_total += 1
            detection_ok += int(check_ok)
            kind = "detect"
        add(kind, expectation["contains"], allowed, actual, check_ok,
            expectation.get("why", ""))

    for expectation in case.get("expect_flags") or []:
        claim = _find_claim(claims, expectation["contains"])
        flag = expectation["flag"]
        actual = bool((claim or {}).get("audit", {}).get(flag))
        add("flag", f"{expectation['contains']} :: {flag}", True, actual, actual)

    for needle in case.get("expect_absent") or []:
        found = _find_claim(claims, needle)
        add("absent", needle, "no claim", bool(found), found is None)

    if "expect_conflicts" in case:
        expected = int(case["expect_conflicts"])
        actual = int(summary.get("conflicts") or 0)
        add("conflict", "conflict count", expected, actual, actual == expected)

    minimum = case.get("expect_claim_count_min")
    if minimum is not None:
        actual = len(claims)
        add("count", "claim count >=", minimum, actual, actual >= int(minimum))
    maximum = case.get("expect_claim_count_max")
    if maximum is not None:
        actual = len(claims)
        add("count", "claim count <=", maximum, actual, actual <= int(maximum))

    failed = [check for check in checks if not check["ok"]]
    return {
        "id": case["id"],
        "title": case.get("title", ""),
        "claims": len(claims),
        "checks": checks,
        "failed": failed,
        "detection_total": detection_total,
        "detection_ok": detection_ok,
        "control_total": control_total,
        "control_ok": control_ok,
        "conflicts": summary.get("conflicts", 0),
        "same_period_groups": summary.get("same_period_groups", 0),
    }


def run_benchmark(cases: list[dict[str, Any]], verbose: bool = False) -> dict[str, Any]:
    cfg = config_mod.load_defaults()
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="vr-bench-") as tmp:
        root = Path(tmp)
        for case in cases:
            run_dir, report_path = build_run(root, case)
            try:
                summary = audit_mod.audit_report(
                    report_path, run_dir, cfg, allow_fetch=False, title=case["id"]
                )
            except SystemExit as exc:  # pragma: no cover - operational failure
                results.append(
                    {
                        "id": case["id"],
                        "title": case.get("title", ""),
                        "error": str(exc),
                        "checks": [],
                        "failed": [{"label": "audit failed", "actual": str(exc)}],
                        "detection_total": 0,
                        "detection_ok": 0,
                        "control_total": 0,
                        "control_ok": 0,
                        "claims": 0,
                        "conflicts": 0,
                        "same_period_groups": 0,
                    }
                )
                continue
            claims = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
            evaluated = evaluate_case(case, claims, summary)
            evaluated["informational"] = bool(case.get("informational"))
            results.append(evaluated)
            if verbose:
                _print_case(results[-1])

    core = [item for item in results if not item.get("informational")]
    known = [item for item in results if item.get("informational")]
    detection_total = sum(item["detection_total"] for item in core)
    detection_ok = sum(item["detection_ok"] for item in core)
    control_total = sum(item["control_total"] for item in core)
    control_ok = sum(item["control_ok"] for item in core)
    total_checks = sum(len(item["checks"]) for item in core)
    failed_checks = sum(len(item["failed"]) for item in core)
    return {
        "cases": results,
        "core_cases": core,
        "known_limit_cases": known,
        "case_count": len(results),
        "checks": total_checks,
        "failed_checks": failed_checks,
        "detection_total": detection_total,
        "detection_ok": detection_ok,
        "recall": round(detection_ok / detection_total, 4) if detection_total else 1.0,
        "control_total": control_total,
        "control_ok": control_ok,
        "false_alarm": round(1 - control_ok / control_total, 4) if control_total else 0.0,
    }


META_KEYS = (
    "core_cases",
    "known_limit_cases",
    "checks",
    "recall_denominator",
    "false_alarm_denominator",
    "known_limit_denominator",
)


def measure_meta(result: dict[str, Any]) -> dict[str, int]:
    """Measure the counts that the ``meta`` block in ``cases.json`` freezes."""
    known = result.get("known_limit_cases") or []
    return {
        "core_cases": len(result.get("core_cases") or []),
        "known_limit_cases": len(known),
        "checks": int(result.get("checks") or 0),
        "recall_denominator": int(result.get("detection_total") or 0),
        "false_alarm_denominator": int(result.get("control_total") or 0),
        "known_limit_denominator": sum(len(case.get("checks") or []) for case in known),
    }


def meta_differences(meta: dict[str, Any], measured: dict[str, int]) -> list[str]:
    """Return human-readable differences between the declared ledger and reality."""
    differences: list[str] = []
    for key in META_KEYS:
        if key not in meta:
            differences.append(
                f"{key}: missing from cases.json meta (measured {measured[key]})"
            )
        elif meta[key] != measured[key]:
            differences.append(
                f"{key}: cases.json meta={meta[key]!r} but measured={measured[key]!r}"
            )
    return differences


def _print_case(result: dict[str, Any]) -> None:
    print(f"\n[{result['id']}] {result.get('title', '')} — claims={result['claims']}")
    for check in result["checks"]:
        mark = "ok  " if check["ok"] else "FAIL"
        print(
            f"  {mark} {check['kind']:<7} {str(check['label'])[:44]:<46} "
            f"expected={check['expected']} actual={check['actual']}"
        )


def render_markdown(result: dict[str, Any]) -> str:
    lines = ["# 审计基准结果", ""]
    lines.append(
        f"- 核心用例：{len(result.get('core_cases') or [])} 个，检查项 {result['checks']} 个，"
        f"失败 {result['failed_checks']} 个（对照误报见下，按严格 supported 口径另计）"
    )
    lines.append(
        f"- **注入错误检出率（recall）：{result['recall'] * 100:.1f}%** "
        f"（{result['detection_ok']}/{result['detection_total']}）"
    )
    lines.append(
        f"- **误报率（false alarm）：{result['false_alarm'] * 100:.2f}%** "
        f"（{result['control_total'] - result['control_ok']}/{result['control_total']} 个对照未判为 supported）"
    )
    lines.append("")
    lines.append(
        "> 对照计入误报的判据：只有判定为 `supported` 才算通过；`partially_supported`、"
        "`stale`、`ambiguous`、`not_found` 均按项目定义计为「正确引用被误判」。"
    )
    lines.append("")
    lines.append("| 用例 | claims | 检出/注入 | 对照 supported | 冲突 | 失败检查 |")
    lines.append("|---|---|---|---|---|---|")
    for case in result.get("core_cases") or result["cases"]:
        if case.get("informational"):
            continue
        detect = f"{case['detection_ok']}/{case['detection_total']}"
        control = f"{case['control_ok']}/{case['control_total']}"
        failed = "无" if not case["failed"] else "；".join(
            str(item.get("label")) for item in case["failed"]
        )
        lines.append(
            f"| {case['id']} | {case['claims']} | {detect} | {control} | "
            f"{case['conflicts']} | {failed} |"
        )
    lines.append("")
    failures = [
        (case["id"], check)
        for case in (result.get("core_cases") or result["cases"])
        for check in case["failed"]
    ]
    if failures:
        lines.append("## 失败明细（核心用例）")
        lines.append("")
        lines.append("| 用例 | 检查 | 期望 | 实际 |")
        lines.append("|---|---|---|---|")
        for case_id, check in failures:
            lines.append(
                f"| {case_id} | {check.get('kind')}: {str(check.get('label'))[:40]} | "
                f"{check.get('expected')} | {check.get('actual')} |"
            )
        lines.append("")

    known = result.get("known_limit_cases") or []
    if known:
        hits = sum(
            1 for case in known for check in case["checks"] if check["ok"]
        )
        total = sum(len(case["checks"]) for case in known)
        lines.append("## 已知能力边界（不计入上面的 recall / 误报率）")
        lines.append("")
        lines.append(
            f"这些用例是确定性核查**按设计做不好**的场景，用来量化边界而不是粉饰："
            f"{hits}/{total} 达到期望。"
        )
        lines.append("")
        lines.append("| 用例 | 期望 | 实际 | 是否达到 |")
        lines.append("|---|---|---|---|")
        for case in known:
            for check in case["checks"]:
                lines.append(
                    f"| {case['id']} | {check.get('expected')} | {check.get('actual')} | "
                    f"{'是' if check['ok'] else '**否（已知边界）**'} |"
                )
        lines.append("")
        lines.append("> 这些缺口需要独立 LLM 语义复核（V3）或人工判定，不能靠阈值调参解决。")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline audit benchmark.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--case", action="append", default=None,
                        help="Run only these case ids (can repeat).")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--write", default=None, help="Write the markdown report here.")
    parser.add_argument("--min-recall", type=float, default=DEFAULT_MIN_RECALL)
    parser.add_argument("--max-false-alarm", type=float, default=DEFAULT_MAX_FALSE_ALARM)
    args = parser.parse_args(argv)

    meta, cases = load_case_file(Path(args.cases))
    if args.case:
        wanted = set(args.case)
        cases = [case for case in cases if case["id"] in wanted]
        if not cases:
            raise SystemExit(f"no case matched: {sorted(wanted)}")

    result = run_benchmark(cases, verbose=args.verbose)
    markdown = render_markdown(result)
    if args.write:
        target = Path(args.write)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(markdown)

    exit_code = 0
    breach = []
    if result["recall"] < args.min_recall:
        breach.append(f"recall {result['recall']:.3f} < {args.min_recall}")
    if result["false_alarm"] > args.max_false_alarm:
        breach.append(f"false alarm {result['false_alarm']:.3f} > {args.max_false_alarm}")
    if breach:
        print("\nBENCH FAILED: " + "; ".join(breach), file=sys.stderr)
        exit_code = 1

    # A subset run (--case) intentionally does not match the whole-file ledger.
    if not args.case:
        measured = measure_meta(result)
        differences = meta_differences(meta, measured)
        if differences:
            print(
                "\nBENCH META MISMATCH: cases.json denominators no longer match "
                "what was measured.",
                file=sys.stderr,
            )
            for item in differences:
                print(f"  - {item}", file=sys.stderr)
            print(
                "Relabeling an expectation or adding/removing a case must update "
                "meta deliberately; the gate fails until it does.",
                file=sys.stderr,
            )
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
