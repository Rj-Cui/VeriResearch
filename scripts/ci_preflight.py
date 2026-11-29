"""Local CI preflight: validate the gate templates and simulate the workflow.

A real GitHub Actions run needs a remote + credentials; this preflight executes
the same decision path locally (artifacts -> gate -> host JSON) so the first real
run is a no-surprises step.  Exit codes: 0 = ready, 1 = check failed, 2 = cannot.

Run: ``python scripts/ci_preflight.py [--json]`` or ``vr ci-preflight``.
"""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile

import ui
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "audit-gate" / "action.yml"
WORKFLOW = ROOT / "examples" / "ci" / "audit-gate.yml"
PRECOMMIT = ROOT / ".pre-commit-hooks.yaml"
REQUIRED = [ACTION, WORKFLOW, PRECOMMIT, ROOT / "docs" / "CI-GATE.md",
            ROOT / "config" / "gates" / "research.json",
            ROOT / "config" / "gates" / "due-diligence.json",
            ROOT / "config" / "gates" / "compliance.json",
            ROOT / "scripts" / "gate.py"]


def check_artifacts(root: Path) -> dict[str, Any]:
    failures: list[str] = []
    if not ACTION.is_file():
        failures.append(f"missing {ACTION.relative_to(root)}")
    else:
        text = ACTION.read_text(encoding="utf-8")
        failures.extend(check_action_text(text))
    if not WORKFLOW.is_file():
        failures.append(f"missing {WORKFLOW.relative_to(root)}")
    else:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for needle in ("audit-gate", "vr audit", "vr gate", "upload-artifact"):
            if needle not in workflow:
                failures.append(f"workflow missing {needle!r}")
    for path in REQUIRED:
        if path.is_file() and path.suffix == ".json":
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                failures.append(f"invalid JSON {path.name}: {exc}")
    for path in REQUIRED[1:]:
        if not path.is_file():
            failures.append(f"missing {path.relative_to(root)}")
    return {"ok": not failures, "failures": failures}


def check_action_text(text: str) -> list[str]:
    """Structural checks for the composite action (no YAML dependency)."""
    failures: list[str] = []
    for needle in ("using: composite", "steps:", "GITHUB_OUTPUT", "run-dir"):
        if needle not in text:
            failures.append(f"action.yml missing {needle!r}")
    if "python scripts/gate.py" not in text:
        failures.append("action.yml does not call scripts/gate.py")
    return failures


def _run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def simulate_gate(root: Path) -> dict[str, Any]:
    """Exercise baseline -> incremental pass -> new-problem block -> host JSON."""
    run_source = root / "runs" / "20261124-223126-audit-bad-report"
    case_dir = root / "bench" / "real" / "cases" / "py313-03"
    with tempfile.TemporaryDirectory(prefix="vr-preflight-") as tmp:
        work = Path(tmp)
        if run_source.is_dir():
            run = work / "run"
            import shutil
            shutil.copytree(run_source, run)
        else:
            # CI has no runs/ (gitignored): build a run from the frozen bench case.
            import bench_real
            import config as config_mod
            import util as util_mod
            case = bench_real.load_case(case_dir)
            bench_real.run_case(case, config_mod.load_defaults(), workdir=work / "fixture")
            run = (work / "fixture") / util_mod.slugify(str(case.get("case_id")))
        baseline = work / "baseline.json"
        gate = root / "scripts" / "gate.py"
        code, out = _run([str(gate), "--run", str(run), "--write-baseline", str(baseline),
                          "--mode", "warn"])
        if code != 0 or not baseline.is_file():
            return {"ok": False, "error": f"write-baseline failed: {out[:200]}"}
        code, out = _run([str(gate), "--run", str(run), "--baseline", str(baseline)])
        clean_pass = code == 0
        # add one new contradicted claim -> must block
        ledger = run / "claims" / "claims.verified.jsonl"
        with io.open(ledger, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "claim_id": "c-new", "text": "新注入的错误断言 123 亿元",
                "verdict": "contradicted", "evidence_level": None,
                "source_id": "s1", "quote": "q",
            }, ensure_ascii=False) + "\n")
        code, out = _run([str(gate), "--run", str(run), "--baseline", str(baseline)])
        new_problem_blocks = code == 1 and "new problem" in out
        code, out = _run([str(gate), "--run", str(run), "--mode", "host"])
        host_json_ok = False
        try:
            payload = json.loads([line for line in out.splitlines() if line.strip()][-1])
            host_json_ok = "allow_publish" in payload and payload["allow_publish"] is False
        except (json.JSONDecodeError, IndexError):
            host_json_ok = False
        artifacts = all((run / path).exists() for path in ("outputs/audit.json", "claims/claims.verified.jsonl"))
        return {
            "ok": clean_pass and new_problem_blocks and host_json_ok and artifacts,
            "clean_pass": clean_pass,
            "new_problem_blocks": new_problem_blocks,
            "host_json_ok": host_json_ok,
            "artifacts": artifacts,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local CI preflight for the release gate.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--skip-simulation", action="store_true")
    args = parser.parse_args(argv)
    report: dict[str, Any] = {"artifacts": check_artifacts(ROOT)}
    if not args.skip_simulation:
        report["simulation"] = simulate_gate(ROOT)
    ok = report["artifacts"]["ok"] and (args.skip_simulation or report["simulation"].get("ok"))
    if args.json:
        ui.data({**report, "ok": ok}, indent=1)
    else:
        ui.out(f"[ci-preflight] artifacts: {'OK' if report['artifacts']['ok'] else 'FAIL'}")
        for failure in report["artifacts"]["failures"]:
            ui.out(f"[ci-preflight]   - {failure}")
        if not args.skip_simulation:
            sim = report["simulation"]
            ui.out(f"[ci-preflight] simulation: {'OK' if sim.get('ok') else 'FAIL'} "
                  f"(clean_pass={sim.get('clean_pass')} new_problem_blocks={sim.get('new_problem_blocks')} "
                  f"host_json_ok={sim.get('host_json_ok')})")
        ui.out(f"[ci-preflight] {'READY' if ok else 'NOT READY'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
