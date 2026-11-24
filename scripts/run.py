"""VeriResearch CLI: init, discover, fetch, verify, report, run."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claims as claims_mod  # noqa: E402
import config as config_mod  # noqa: E402
import discover as discover_mod  # noqa: E402
import fetch as fetch_mod  # noqa: E402
import report as report_mod  # noqa: E402
import storage  # noqa: E402
import util  # noqa: E402
import verify as verify_mod  # noqa: E402
import workspace  # noqa: E402


def _read_urls(path: str | Path) -> list[dict]:
    """Read a URL list: JSON, JSONL, or ``title<TAB>url`` / url-per-line text."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith(("{", "[")):
        try:
            data = util.read_json(path, default=[])
        except Exception:  # noqa: BLE001 - JSONL is a legitimate input too
            data = None
        if isinstance(data, dict):
            data = data.get("urls", [])
        if isinstance(data, list) and data:
            rows = []
            for item in data:
                if isinstance(item, str):
                    rows.append({"title": "", "url": item})
                elif isinstance(item, dict) and item.get("url"):
                    rows.append({"title": str(item.get("title") or ""), "url": str(item["url"])})
            if rows:
                return rows
        # JSONL: one JSON object per line
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("url"):
                rows.append({"title": str(item.get("title") or ""), "url": str(item["url"])})
        if rows:
            return rows
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            title, url = line.split("\t", 1)
        else:
            title, url = "", line
        if url.startswith(("http://", "https://")):
            rows.append({"title": title.strip(), "url": url.strip()})
    return rows


def _write_urls(run_dir: Path, rows: list[dict]) -> Path:
    out = run_dir / "urls.json"
    util.write_json(out, {"urls": rows})
    return out


def cmd_init(args) -> int:
    cfg = config_mod.resolve()
    root = storage.resolve_output_root(args.root, cfg, ask=not args.no_ask)
    brief = None
    if args.brief:
        brief = Path(args.brief).read_text(encoding="utf-8")
    run_dir = workspace.create_run(root, args.slug, cfg, project=args.project, brief=brief)
    print(json.dumps({"run": str(run_dir)}, ensure_ascii=False, indent=2))
    return 0


def cmd_discover(args) -> int:
    run_dir = workspace.find_run(args.run)
    results: list[dict] = []
    info: dict = {"engine": None, "relevance": None}
    if args.manual:
        results = discover_mod.manual_urls(args.manual)
        info["engine"] = "manual"
    elif args.query:
        info = discover_mod.search(args.query, max_results=args.max, timeout=args.timeout)
        for error in info.get("errors") or []:
            print(error, file=sys.stderr)
        results = info["urls"]
        if not results:
            print("search failed; use --manual with a URL list", file=sys.stderr)
            return 2
        if info.get("weak"):
            print(
                "search returned results that do not match the query "
                f"(relevance={info['relevance']}, engine={info['engine']}).\n"
                "Refusing to present them as a source list; use --manual with URLs you trust.",
                file=sys.stderr,
            )
            out = Path(args.out) if args.out else run_dir / "urls.json"
            if not out.is_absolute():
                out = run_dir / out
            util.write_json(out, {
                "query": args.query,
                "engine": info["engine"],
                "relevance": info["relevance"],
                "weak": True,
                "urls": results,
            })
            return 2
    else:
        raise SystemExit("provide --query or --manual")
    out = Path(args.out) if args.out else run_dir / "urls.json"
    if not out.is_absolute():
        out = run_dir / out
    util.write_json(out, {
        "query": args.query or "",
        "engine": info.get("engine"),
        "relevance": info.get("relevance"),
        "urls": results,
    })
    workspace.update_manifest(
        run_dir, status="discovered", discovered_at=util.now_iso()
    )
    print(json.dumps({
        "out": str(out),
        "count": len(results),
        "engine": info.get("engine"),
        "relevance": info.get("relevance"),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_fetch(args) -> int:
    cfg = config_mod.resolve()
    run_dir = workspace.find_run(args.run)
    if args.urls:
        if not Path(args.urls).exists():
            raise SystemExit(f"urls file not found: {args.urls}")
        rows = _read_urls(args.urls)
        if not rows:
            raise SystemExit(f"no usable URL found in {args.urls}")
    else:
        rows = [{"url": url} for url in args.url]
        if not rows:
            raise SystemExit("provide --urls or at least one --url")
    results = fetch_mod.fetch_urls(
        run_dir, rows, cfg,
        max_parallel=args.max_parallel,
        per_domain=args.per_domain,
        retries=args.retries,
        agent_command=args.agent_command,
    )
    ok = sum(1 for row in results if row.get("snapshot_path"))
    failed = len(results) - ok
    workspace.update_manifest(
        run_dir,
        status="fetched" if ok else "fetch_failed",
        fetched_at=util.now_iso(),
        sources_ok=ok,
        sources_failed=failed,
    )
    print(json.dumps({
        "run": str(run_dir),
        "requested": len(results),
        "ok": ok,
        "failed": failed,
        "sources": str(run_dir / "sources.jsonl"),
    }, ensure_ascii=False, indent=2))
    if failed:
        print(
            f"[fetch] {failed} source(s) failed; the evidence pack is incomplete. "
            "Check sources.jsonl notes, or pass --agent-command for login/JS pages.",
            file=sys.stderr,
        )
    # Partial failure must not look like success: a missing source silently
    # turns into not_found claims later.
    return 0 if ok and not failed else 1


def cmd_verify(args) -> int:
    cfg = config_mod.resolve()
    run_dir = workspace.find_run(args.run)
    if args.claims:
        src = Path(args.claims)
        if not src.exists():
            raise SystemExit(f"claims file not found: {src}")
        dest = run_dir / "claims" / "claims.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            rows = claims_mod.load_claims(src)
        except ValueError as exc:
            raise SystemExit(f"invalid claim ledger {src}: {exc}") from exc
        claims_mod.write_claims(dest, claims_mod.normalize_claims(rows))
    summary = verify_mod.verify_all(run_dir, cfg, report_path=args.report)
    workspace.update_manifest(
        run_dir,
        status="verified",
        verified_at=util.now_iso(),
        claim_counts=summary.get("counts"),
        verification_failed=summary.get("failed", 0),
        verification_unsafe=summary.get("unsafe", summary.get("failed", 0)),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    unsafe = int(summary.get("unsafe", summary.get("failed", 0)) or 0)
    return 0 if unsafe == 0 else 1


def cmd_status(args) -> int:
    run_dir = workspace.find_run(args.run)
    manifest = util.read_json(run_dir / "manifest.json", default={}) or {}
    claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
    sources = util.read_jsonl(run_dir / "sources.jsonl")
    verification = util.read_json(
        run_dir / "outputs" / "verification.json", default={}
    ) or {}
    counts = verification.get("counts") or {}
    failed = verification.get("failed")
    if failed is None:
        failed = int(counts.get("not_found", 0)) + int(counts.get("contradicted", 0))
    print(json.dumps({
        "run": str(run_dir),
        "status": manifest.get("status"),
        "claims": len(claims),
        "sources": len(sources),
        "verification": {
            "counts": counts,
            "failed": failed,
            "coverage": verification.get("coverage"),
        },
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_report(args) -> int:
    run_dir = workspace.find_run(args.run)
    cfg = config_mod.resolve()
    coverage = None
    # Refresh the deterministic ledger first so the report can show current
    # evidence levels even for runs created before this version.
    try:
        verify_mod.verify_all(run_dir, cfg)
    except SystemExit:
        pass
    out = report_mod.render(run_dir, args.title, args.narrative)
    try:
        summary = verify_mod.verify_all(run_dir, cfg)
        coverage = summary.get("coverage")
        workspace.update_manifest(
            run_dir,
            status="completed",
            finished_at=util.now_iso(),
            claim_counts=summary.get("counts"),
            verification_failed=summary.get("failed", 0),
        )
    except SystemExit:
        workspace.update_manifest(
            run_dir, status="completed", finished_at=util.now_iso()
        )
    _write_self_check(run_dir, out, min_chars=200)
    print(json.dumps(
        {"report": str(out), "coverage": coverage},
        ensure_ascii=False,
        indent=2,
    ))
    verification = util.read_json(run_dir / "outputs" / "verification.json", default={}) or {}
    counts = verification.get("counts") or {}
    unsafe = verification.get("unsafe")
    if unsafe is None:
        unsafe = sum(
            int(counts.get(key, 0))
            for key in (
                "not_found", "contradicted", "partially_supported", "stale", "ambiguous",
            )
        )
    print(json.dumps({"unsafe": unsafe, "counts": counts}, ensure_ascii=False, indent=2))
    return 0 if int(unsafe) == 0 else 1


def _write_self_check(run_dir: Path, path: Path, min_chars: int = 100) -> None:
    """Deterministic self-check of a generated file, recorded in self-check/.

    `checks.py` existed but was never wired to the pipeline; a product about
    verifiable output should at least check its own artefacts.
    """
    try:
        import checks as checks_mod
        result = checks_mod.check_file(
            path,
            {"format": "markdown", "heading_level": 1, "min_chars": int(min_chars)},
            within=run_dir,
        )
        util.write_json(run_dir / "self-check" / f"{path.stem}-check.json", result)
    except Exception as exc:  # noqa: BLE001 - self-check must never break the run
        print(f"[self-check] skipped: {type(exc).__name__}: {exc}", file=sys.stderr)


def cmd_audit(args) -> int:
    import audit as audit_mod  # noqa: E402 - keeps the research pipeline importable without it

    cfg = config_mod.resolve()
    report_path = Path(args.report)
    if not report_path.exists():
        raise SystemExit(f"report not found: {report_path}")
    if args.run:
        run_dir = workspace.find_run(args.run)
    else:
        root = storage.resolve_output_root(args.root, cfg, ask=not args.no_ask)
        slug = util.slugify(args.title or report_path.stem)
        run_dir = workspace.create_run(root, f"audit-{slug}", cfg)
    urls = audit_mod._read_url_file(Path(args.urls)) if args.urls else []
    summary = audit_mod.audit_report(
        report_path, run_dir, cfg,
        urls=urls,
        allow_fetch=not args.no_fetch,
        title=args.title,
        max_sources=args.max_sources,
        ledger_path=args.ledger,
        llm_mode=args.llm_mode,
        llm_provider=args.llm_provider,
        llm_command=args.llm_command,
        llm_model=args.llm_model,
        verdicts=args.verdicts,
        only_unsafe=args.only_unsafe,
    )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"audit: {summary.get('audit_path')}")
        print(
            f"claims {summary.get('claims')} / passed {summary.get('passed')}"
            f" / weak {summary.get('weak')} / failed {summary.get('failed')}"
            f" / uncited {len(summary.get('uncited_claims') or [])}"
            f" / mismatched {len(summary.get('citation_mismatches') or [])}"
            f" / conflicts {summary.get('conflicts')}"
            f" / same-period groups {summary.get('same_period_groups')}"
        )
    findings = bool(
        summary.get("failed")
        or summary.get("weak")
        or summary.get("uncited_claims")
        or summary.get("citation_mismatches")
        or summary.get("conflicts")
    )
    return 1 if findings else 0


def cmd_run(args) -> int:
    if not args.query and not args.urls:
        raise SystemExit("provide --query or --urls")
    cfg = config_mod.resolve()
    root = storage.resolve_output_root(args.root, cfg, ask=not args.no_ask)
    brief = Path(args.brief).read_text(encoding="utf-8") if args.brief else None
    slug = args.slug or util.slugify(args.title or args.query or "research")
    run_dir = workspace.create_run(root, slug, cfg, project=args.project, brief=brief)

    if args.urls:
        rows = _read_urls(args.urls)
    elif args.query:
        info = discover_mod.search(args.query, max_results=args.max, timeout=args.timeout)
        for error in info.get("errors") or []:
            print(error, file=sys.stderr)
        rows = info["urls"]
        if not rows:
            workspace.update_manifest(run_dir, status="paused")
            print("search failed; pass --urls or use discover --manual", file=sys.stderr)
            return 2
        if info.get("weak"):
            workspace.update_manifest(run_dir, status="paused")
            print(
                "search returned results that do not match the query "
                f"(relevance={info['relevance']}, engine={info['engine']}).\n"
                "Refusing to build a report on irrelevant sources; pass --urls instead.",
                file=sys.stderr,
            )
            return 2
    else:
        raise SystemExit("provide --query or --urls")

    _write_urls(run_dir, rows)
    sources = fetch_mod.fetch_urls(
        run_dir, rows, cfg,
        max_parallel=args.max_parallel,
        per_domain=args.per_domain,
        retries=args.retries,
        agent_command=args.agent_command,
    )
    ok = sum(1 for row in sources if row.get("snapshot_path"))

    summary = {
        "run": str(run_dir),
        "urls": len(rows),
        "fetched": ok,
        "failed": len(rows) - ok,
    }
    exit_code = 0 if ok else 1
    verification = None
    if args.claims:
        dest = run_dir / "claims" / "claims.jsonl"
        claim_rows = claims_mod.load_claims(args.claims)
        claims_mod.write_claims(dest, claims_mod.normalize_claims(claim_rows))
        verification = verify_mod.verify_all(run_dir, cfg)
        summary["verification"] = verification["counts"]
        if verification.get("failed", 0):
            exit_code = 1
    if args.narrative:
        shutil.copy2(args.narrative, run_dir / "outputs" / "narrative.md")
    report_mod.render(run_dir, args.title or args.query or "Research Report", args.narrative)
    if args.claims:
        # Render first, then re-run the deterministic verifier so citation
        # coverage is computed against the report that was just written.
        verification = verify_mod.verify_all(run_dir, cfg)
        summary["verification"] = verification["counts"]
        summary["coverage"] = verification.get("coverage")
        summary["verification_failed"] = verification.get("failed", 0)
        if verification.get("failed", 0):
            exit_code = 1
    status = "completed"
    if not ok:
        status = "paused"
    elif verification is not None and verification.get("failed", 0):
        status = "completed_with_issues"
    workspace.update_manifest(
        run_dir,
        status=status,
        finished_at=util.now_iso(),
        sources_ok=ok,
        sources_failed=len(rows) - ok,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VeriResearch CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="Create a run folder.")
    init.add_argument("--slug", required=True)
    init.add_argument("--root", default=None)
    init.add_argument("--project", default=None)
    init.add_argument("--brief", default=None)
    init.add_argument("--no-ask", action="store_true", help="Do not prompt for the output folder.")
    init.set_defaults(func=cmd_init)

    discover = sub.add_parser("discover", help="Find source URLs.")
    discover.add_argument("--run", required=True)
    discover.add_argument("--query", default=None)
    discover.add_argument("--manual", default=None)
    discover.add_argument("--out", default=None)
    discover.add_argument("--max", type=int, default=10)
    discover.add_argument("--timeout", type=int, default=30)
    discover.set_defaults(func=cmd_discover)

    fetch = sub.add_parser("fetch", help="Fetch URLs and save snapshots.")
    fetch.add_argument("--run", required=True)
    fetch.add_argument("--urls", default=None)
    fetch.add_argument("--url", action="append", default=[])
    fetch.add_argument("--max-parallel", "--workers", dest="max_parallel", type=int, default=4)
    fetch.add_argument("--per-domain", type=int, default=2)
    fetch.add_argument("--retries", type=int, default=1)
    fetch.add_argument("--agent-command", default=None)
    fetch.set_defaults(func=cmd_fetch)

    verify = sub.add_parser("verify", help="Verify claims against snapshots.")
    verify.add_argument("--run", required=True)
    verify.add_argument("--claims", default=None)
    verify.add_argument("--report", default=None)
    verify.set_defaults(func=cmd_verify)

    report = sub.add_parser("report", help="Render report skeleton.")
    report.add_argument("--run", required=True)
    report.add_argument("--title", required=True)
    report.add_argument("--narrative", default=None, help="Optional narrative Markdown written by the host agent.")
    report.set_defaults(func=cmd_report)

    status = sub.add_parser("status", help="Show run status, claim counts, and coverage.")
    status.add_argument("--run", required=True)
    status.set_defaults(func=cmd_status)

    audit = sub.add_parser(
        "audit", help="Audit an existing report: report -> claim ledger -> evidence pack."
    )
    audit.add_argument("--report", required=True, help="Report to audit (.md/.txt/.html).")
    audit.add_argument("--run", default=None, help="Existing run directory to reuse.")
    audit.add_argument("--root", default=None, help="Output root for a new audit run.")
    audit.add_argument("--urls", default=None, help="Extra URL list file.")
    audit.add_argument("--title", default=None)
    audit.add_argument("--no-fetch", action="store_true",
                       help="Only use snapshots already present in the run.")
    audit.add_argument("--max-sources", type=int, default=30)
    audit.add_argument("--ledger", default=None,
                       help="Existing claim ledger; resolves [cN] markers to its source ids.")
    audit.add_argument("--llm", dest="llm_mode", default="auto",
                       choices=["auto", "none", "command", "openai", "host"],
                       help="Independent LLM pass (V3): auto/none/command/openai/host.")
    audit.add_argument("--verdicts", default=None,
                       help="Host-agent verdicts JSONL to merge as the V3 pass.")
    audit.add_argument("--only-unsafe", action="store_true",
                       help="Host pack: only the uncertain claims (cheaper).")
    audit.add_argument("--llm-provider", default=None, choices=["command", "openai"])
    audit.add_argument("--llm-command", default=None,
                       help="Verifier CLI; the prompt is sent on stdin.")
    audit.add_argument("--llm-model", default=None)
    audit.add_argument("--json", action="store_true")
    audit.add_argument("--no-ask", action="store_true")
    audit.set_defaults(func=cmd_audit)

    run = sub.add_parser("run", help="Run discover -> fetch -> verify -> report.")
    run.add_argument("--slug", default=None)
    run.add_argument("--root", default=None)
    run.add_argument("--query", default=None)
    run.add_argument("--urls", default=None)
    run.add_argument("--claims", default=None)
    run.add_argument("--brief", default=None)
    run.add_argument("--title", default=None)
    run.add_argument("--narrative", default=None, help="Optional narrative Markdown written by the host agent.")
    run.add_argument("--project", default=None)
    run.add_argument("--max", type=int, default=10)
    run.add_argument("--max-parallel", "--workers", dest="max_parallel", type=int, default=4)
    run.add_argument("--per-domain", type=int, default=2)
    run.add_argument("--retries", type=int, default=1)
    run.add_argument("--agent-command", default=None)
    run.add_argument("--timeout", type=int, default=30)
    run.add_argument("--no-ask", action="store_true", help="Do not prompt for the output folder.")
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
