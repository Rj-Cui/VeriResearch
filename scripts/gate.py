"""Release gate: absolute thresholds + incremental baseline for CI / host agents.

Why this exists
---------------
`vr audit` answers "is this report defensible?".  A *gate* answers the CI/host
question "may this change ship?" -- which is a different question, because a
repository with legacy problems would otherwise be blocked forever.  The gate
therefore supports:

* **profiles** (research / due-diligence / compliance) with absolute thresholds;
* **incremental baseline**: only *new* or *worsened* claims block; unchanged
  problems and resolved problems are reported but not fatal;
* **host mode**: one JSON line a host agent can branch on before publishing;
* **markdown** output for a PR comment.

Exit codes: 0 = may ship, 1 = blocked, 2 = cannot evaluate (data problem).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import util

ROOT = Path(__file__).resolve().parents[1]
GATE_SCHEMA = "veriresearch.gate.v1"
BASELINE_SCHEMA = "veriresearch.gate-baseline.v1"
DEFAULT_PROFILE = "research"

# Unsupported-ness ranking: higher is worse.  "inference" claims are exempt.
SEVERITY = {
    "supported": 0,
    "inference": 0,
    "partially_supported": 1,
    "stale": 1,
    "not_found": 2,
    "contradicted": 2,
}
LEVEL_RANK = {"V1": 1, "V2": 2, "V3": 3}

PROFILE_DEFAULTS: dict[str, dict[str, Any]] = {
    "research": {
        "mode": "block",
        "block_on_conflict": True,
        "require_cited": True,
        "min_evidence_level": "V2",
        "max_unsafe_ratio": 0.30,
        "max_uncited": 0,
    },
    "due-diligence": {
        "mode": "block",
        "block_on_conflict": True,
        "require_cited": True,
        "min_evidence_level": "V2",
        "max_unsafe_ratio": 0.15,
        "max_uncited": 0,
    },
    "compliance": {
        "mode": "block",
        "block_on_conflict": True,
        "require_cited": True,
        "min_evidence_level": "V2",
        "max_unsafe_ratio": 0.0,
        "max_uncited": 0,
    },
}

_CITATION_RE = re.compile(r"\[[^\]]*\]")


def normalise_text(text: Any) -> str:
    """Whitespace/citation-insensitive form used for cross-run claim matching."""
    return _CITATION_RE.sub("", str(text or "")).replace(" ", "").replace("\u3000", "")


def fingerprint(text: Any) -> str:
    return util.sha256_bytes(normalise_text(text).encode("utf-8"))


def severity(claim: dict[str, Any]) -> int:
    return SEVERITY.get(str(claim.get("verdict") or ""), 2)


def level_rank(claim: dict[str, Any]) -> int:
    return LEVEL_RANK.get(str(claim.get("evidence_level") or ""), 0)


def load_profile(name: str) -> dict[str, Any]:
    """Profile from ``config/gates/<name>.json`` with built-in defaults."""
    profile = dict(PROFILE_DEFAULTS.get(name) or PROFILE_DEFAULTS[DEFAULT_PROFILE])
    path = ROOT / "config" / "gates" / f"{name}.json"
    if path.is_file():
        try:
            loaded = util.read_json(path)
        except ValueError as exc:  # corrupted profile: fail closed
            raise SystemExit(f"invalid gate profile {path}: {exc}") from exc
        if isinstance(loaded, dict):
            profile.update(loaded)
    return profile


def load_run(run_dir: str | Path) -> dict[str, Any]:
    """Collect the gate-relevant facts of a finished audit run."""
    run_dir = Path(run_dir)
    ledger = run_dir / "claims" / "claims.verified.jsonl"
    if not ledger.is_file():
        ledger = run_dir / "claims" / "claims.jsonl"
    if not ledger.is_file():
        raise SystemExit(f"claims ledger not found under {run_dir}")
    claims = [row for row in util.read_jsonl(ledger) if isinstance(row, dict)]
    audit_path = run_dir / "outputs" / "audit.json"
    summary: dict[str, Any] = {}
    if audit_path.is_file():
        try:
            summary = util.read_json(audit_path) or {}
        except ValueError as exc:
            raise SystemExit(f"invalid audit summary {audit_path}: {exc}") from exc
    uncited = list(summary.get("uncited_claims") or [])
    if not uncited:
        uncited = [
            str(row.get("claim_id") or "")
            for row in claims
            if not row.get("source_id") and str(row.get("verdict")) != "inference"
        ]
    conflicts = summary.get("conflicts")
    if not isinstance(conflicts, int):
        conflicts = 0
    return {
        "run_id": run_dir.name,
        "run_dir": str(run_dir),
        "claims": claims,
        "uncited": [item for item in uncited if item],
        "conflicts": conflicts,
        "summary": summary,
    }


def build_baseline(run: dict[str, Any], profile_name: str) -> dict[str, Any]:
    """Compact, commit-friendly baseline (fingerprints + verdicts)."""
    claims = []
    for row in run["claims"]:
        text = str(row.get("text") or "")
        claims.append({
            "fingerprint": fingerprint(text),
            "claim_id": str(row.get("claim_id") or ""),
            "text": text,
            "verdict": str(row.get("verdict") or ""),
            "evidence_level": str(row.get("evidence_level") or ""),
            "source_id": str(row.get("source_id") or ""),
        })
    return {
        "schema": BASELINE_SCHEMA,
        "run_id": run["run_id"],
        "created_at": util.now_iso(),
        "profile": profile_name,
        "claims": claims,
        "counts": dict(run.get("summary", {}).get("counts") or {}),
        "uncited": run["uncited"],
        "conflicts": run["conflicts"],
    }


def load_baseline(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if path.is_dir():
        run = load_run(path)
        data = build_baseline(run, DEFAULT_PROFILE)
        data["run_id"] = run["run_id"]
        return data
    if not path.is_file():
        raise SystemExit(f"baseline not found: {path}")
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid baseline JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"invalid baseline {path}: expected a JSON object")
    if data.get("schema") != BASELINE_SCHEMA:
        if data.get("claims") and isinstance(data.get("claims"), list):
            # tolerate a raw audit.json-style dump: rebuild from its claims
            raise SystemExit(
                f"unsupported baseline schema {data.get('schema')!r}; "
                f"re-create it with `vr gate --write-baseline`"
            )
        raise SystemExit(f"invalid baseline {path}: missing claims[]")
    return data


def _match(current: list[dict[str, Any]],
           baseline_claims: list[dict[str, Any]]) -> tuple[list[tuple[dict, dict]], list[dict], list[dict]]:
    """Match current claims to baseline claims (fingerprint, then fuzzy text)."""
    by_fp: dict[str, dict[str, Any]] = {}
    for row in baseline_claims:
        by_fp[str(row.get("fingerprint") or "")] = row
    matched: list[tuple[dict, dict]] = []
    new_claims: list[dict] = []
    used: set[int] = set()
    for row in current:
        fp = fingerprint(row.get("text"))
        prior = by_fp.get(fp)
        if prior is not None and id(prior) not in used:
            matched.append((row, prior))
            used.add(id(prior))
            continue
        best = None
        best_score = 0.0
        current_text = normalise_text(row.get("text"))
        for prior in baseline_claims:
            if id(prior) in used:
                continue
            score = SequenceMatcher(
                None, current_text, normalise_text(prior.get("text"))
            ).ratio()
            if score > best_score:
                best, best_score = prior, score
        if best is not None and best_score >= 0.9:
            matched.append((row, best))
            used.add(id(best))
        else:
            new_claims.append(row)
    resolved = [
        prior for prior in baseline_claims
        if id(prior) not in used and severity(prior) > 0
    ]
    return matched, new_claims, resolved


def evaluate(run: dict[str, Any], profile: dict[str, Any], profile_name: str,
             baseline: dict[str, Any] | None = None,
             *, strict: bool = False) -> dict[str, Any]:
    """Compute the gate decision (pure; no printing)."""
    claims = run["claims"]
    total = len(claims)
    unsafe = [row for row in claims if severity(row) > 0]
    unsupported_ratio = (len(unsafe) / total) if total else 0.0
    min_rank = LEVEL_RANK.get(str(profile.get("min_evidence_level") or "V2"), 2)
    below_level = [
        row for row in claims
        if str(row.get("verdict")) == "supported" and level_rank(row) < min_rank
    ]
    uncited = list(run["uncited"])
    conflicts = int(run["conflicts"])
    max_unsafe = float(profile.get("max_unsafe_ratio", 0.30))

    blocking: list[str] = []
    warnings: list[str] = []
    new_problems: list[dict] = []
    regressions: list[dict] = []
    resolved: list[dict] = []
    unchanged: list[dict] = []
    inherited: list[str] = []

    incremental = baseline is not None
    if incremental and not strict:
        matched, new_claims, resolved_rows = _match(claims, list(baseline.get("claims") or []))
        for row in new_claims:
            if severity(row) > 0:
                new_problems.append(row)
        for current, prior in matched:
            if severity(current) > severity(prior):
                regressions.append({"current": current, "prior": prior})
            elif severity(current) == severity(prior) and severity(current) > 0:
                unchanged.append(current)
            elif severity(prior) > 0 and severity(current) == 0:
                resolved.append(current)
            if (
                severity(current) == 0
                and severity(prior) == 0
                and level_rank(current) < level_rank(prior)
            ):
                warnings.append(
                    f"evidence level dropped for {current.get('claim_id')}: "
                    f"{prior.get('evidence_level') or '-'} -> {current.get('evidence_level') or '-'}"
                )
        resolved.extend(row for row in resolved_rows if severity(row) > 0)
        for row in new_problems:
            blocking.append(f"new problem: {row.get('claim_id')} {row.get('verdict')}")
        for pair in regressions:
            current, prior = pair["current"], pair["prior"]
            blocking.append(
                f"regressed: {current.get('claim_id')} "
                f"{prior.get('verdict')} -> {current.get('verdict')}"
            )
        baseline_uncited = set(str(item) for item in (baseline.get("uncited") or []))
        new_uncited = [item for item in uncited if item not in baseline_uncited]
        if profile.get("require_cited") and new_uncited:
            blocking.append(f"new uncited claims: {', '.join(new_uncited[:8])}")
        if conflicts > int(baseline.get("conflicts") or 0) and profile.get("block_on_conflict"):
            blocking.append(
                f"cross-source conflicts increased: {baseline.get('conflicts') or 0} -> {conflicts}"
            )
        # Absolute thresholds become inherited warnings in incremental mode.
        if unsupported_ratio > max_unsafe:
            inherited.append(
                f"unsupported ratio {unsupported_ratio:.1%} > {max_unsafe:.0%} (inherited)"
            )
        if below_level:
            inherited.append(f"{len(below_level)} supported claims below {profile.get('min_evidence_level')} (inherited)")
        if conflicts and profile.get("block_on_conflict") and conflicts <= int(
            baseline.get("conflicts") or 0
        ):
            inherited.append(f"existing cross-source conflicts: {conflicts} (inherited)")
        if uncited and not new_uncited and profile.get("require_cited"):
            inherited.append(f"existing uncited claims: {len(uncited)} (inherited)")
        warnings.extend(inherited)
    else:
        if conflicts and profile.get("block_on_conflict"):
            blocking.append(f"cross-source conflicts: {conflicts}")
        if profile.get("require_cited") and len(uncited) > int(profile.get("max_uncited", 0)):
            blocking.append(f"uncited claims: {len(uncited)}")
        if unsupported_ratio > max_unsafe:
            blocking.append(
                f"unsupported ratio {unsupported_ratio:.1%} > {max_unsafe:.0%}"
            )
        if below_level:
            blocking.append(
                f"{len(below_level)} supported claims below {profile.get('min_evidence_level')}"
            )

    ok = not blocking
    return {
        "schema": GATE_SCHEMA,
        "profile": profile_name,
        "mode": str(profile.get("mode") or "block"),
        "incremental": incremental,
        "strict": bool(strict),
        "ok": ok,
        "blocking": blocking,
        "warnings": warnings,
        "stats": {
            "claims": total,
            "unsafe": len(unsafe),
            "unsupported_ratio": round(unsupported_ratio, 4),
            "uncited": len(uncited),
            "conflicts": conflicts,
            "below_evidence_level": len(below_level),
        },
        "new_problems": new_problems,
        "regressions": [pair["current"] for pair in regressions],
        "resolved": resolved,
        "unchanged_problems": unchanged,
    }


def render_markdown(result: dict[str, Any]) -> str:
    stats = result["stats"]
    icon = "✅" if result["ok"] else "❌"
    lines = [
        f"### {icon} VeriResearch gate — {result['profile']}"
        + (" (incremental)" if result["incremental"] else ""),
        "",
        f"- claims {stats['claims']} · unsafe {stats['unsafe']} "
        f"({stats['unsupported_ratio']:.1%}) · uncited {stats['uncited']} · "
        f"conflicts {stats['conflicts']} · below-level {stats['below_evidence_level']}",
    ]
    if result["blocking"]:
        lines.append("")
        lines.append("**Blocking**")
        lines.extend(f"- {reason}" for reason in result["blocking"])
    if result["warnings"]:
        lines.append("")
        lines.append("**Warnings**")
        lines.extend(f"- {reason}" for reason in result["warnings"])
    if result["resolved"]:
        lines.append("")
        lines.append(f"**Resolved since baseline:** {len(result['resolved'])}")
    return "\n".join(lines) + "\n"


def _run_dir_from_args(args: argparse.Namespace) -> Path:
    if args.run:
        return Path(args.run)
    if args.json_input:
        raise SystemExit("--run is required for gate evaluation")
    raise SystemExit("--run is required")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VeriResearch release gate (CI/host).")
    parser.add_argument("--run", help="audited run directory")
    parser.add_argument("--baseline", help="baseline file (or previous run directory)")
    parser.add_argument("--write-baseline", dest="write_baseline",
                        help="write/refresh the compact baseline after evaluating")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help="research | due-diligence | compliance (config/gates/*.json)")
    parser.add_argument("--strict", action="store_true",
                        help="enforce absolute thresholds even with a baseline")
    parser.add_argument("--mode", choices=("block", "warn", "host"), default=None,
                        help="warn: never fail; host: single JSON line for agents")
    parser.add_argument("--json", action="store_true", help="machine-readable result on stdout")
    parser.add_argument("--markdown", action="store_true", help="PR-comment markdown on stdout")
    args = parser.parse_args(argv)

    try:
        run = load_run(_run_dir_from_args(args))
        profile = load_profile(args.profile)
        if args.mode:
            profile["mode"] = args.mode
        baseline = load_baseline(args.baseline) if args.baseline else None
        result = evaluate(run, profile, args.profile, baseline, strict=args.strict)
    except SystemExit as exc:
        # Missing/corrupt inputs are "cannot evaluate" (rc 2), never a silent pass.
        print(f"[gate] cannot evaluate: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"[gate] cannot evaluate: {exc}", file=sys.stderr)
        return 2

    if args.write_baseline:
        baseline_path = Path(args.write_baseline)
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        util.write_json(baseline_path, build_baseline(run, args.profile))
        print(f"[gate] baseline written: {baseline_path}", file=sys.stderr)

    mode = result["mode"]
    allow = bool(result["ok"]) or mode == "warn"
    if mode == "host":
        payload = {
            "allow_publish": bool(result["ok"]),
            "mode": "host",
            "profile": result["profile"],
            "blocking": result["blocking"],
            "stats": result["stats"],
            "evidence_hint": f"vr evidence export --run {run['run_id']} --out pack.zip",
        }
        print(json.dumps(payload, ensure_ascii=False))
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.markdown:
        print(render_markdown(result), end="")
    else:
        state = "PASS" if result["ok"] else ("WARN" if mode == "warn" else "BLOCK")
        print(f"[gate] {state} profile={result['profile']} "
              f"incremental={result['incremental']} strict={result['strict']}")
        stats = result["stats"]
        print(f"[gate] claims={stats['claims']} unsafe={stats['unsafe']} "
              f"ratio={stats['unsupported_ratio']:.1%} uncited={stats['uncited']} "
              f"conflicts={stats['conflicts']} below_level={stats['below_evidence_level']}")
        for reason in result["blocking"]:
            print(f"[gate] BLOCKING: {reason}")
        for reason in result["warnings"]:
            print(f"[gate] warning: {reason}")
        if result["resolved"]:
            print(f"[gate] resolved since baseline: {len(result['resolved'])}")
    if mode == "warn":
        return 0
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
