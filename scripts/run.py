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


def _cli_root(args):
    """``--root`` from an argparse namespace (tolerates hand-built namespaces)."""
    return getattr(args, "root", None)


def _int_setting(value, default: int) -> int:
    """Coerce a config/CLI value to int, falling back to ``default``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fetch_options(args, cfg: dict) -> dict:
    """Fetch knobs: explicit CLI wins, otherwise ``config`` supplies defaults.

    ``fetch.retries`` / ``fetch.per_domain`` and the top-level ``max_parallel``
    used to be dead config keys (the argparse defaults silently overrode them).
    Their CLI defaults are now ``None`` so ``config/local.json`` can drive them.
    """
    cfg = cfg or {}
    fetch_cfg = cfg.get("fetch") or {}
    max_parallel = args.max_parallel
    if max_parallel is None:
        max_parallel = _int_setting(cfg.get("max_parallel"), 4)
    per_domain = args.per_domain
    if per_domain is None:
        per_domain = _int_setting(fetch_cfg.get("per_domain"), 2)
    retries = args.retries
    if retries is None:
        retries = _int_setting(fetch_cfg.get("retries"), 1)
    return {
        "max_parallel": max(1, int(max_parallel)),
        "per_domain": max(1, int(per_domain)),
        "retries": max(0, int(retries)),
    }


def _apply_verification_level(args, cfg: dict) -> None:
    """V1 means deterministic-only: force ``--llm none`` (V2/V3 unchanged).

    Implemented at the CLI entry point because ``audit.resolve_llm`` lives in a
    module this fix round does not own; the behaviour is the same one
    ``resolve_llm`` would implement (skip the independent LLM pass).
    """
    if config_mod.llm_pass_allowed(cfg):
        return
    if getattr(args, "llm_mode", None) == "none":
        return
    args.llm_mode = "none"
    print(
        "[config] verification.level=V1：跳过独立 LLM 复核（仅确定性核查）；"
        "如需 LLM 复核请把 verification.level 设为 V2/V3",
        file=sys.stderr,
    )


def cmd_init(args) -> int:
    cfg = config_mod.resolve(_cli_root(args))
    root = storage.resolve_output_root(_cli_root(args), cfg, ask=not args.no_ask)
    brief = None
    if args.brief:
        brief = Path(args.brief).read_text(encoding="utf-8")
    run_dir = workspace.create_run(root, args.slug, cfg, project=args.project, brief=brief)
    print(json.dumps({"run": str(run_dir)}, ensure_ascii=False, indent=2))
    return 0


def cmd_discover(args) -> int:
    run_dir = workspace.find_run(args.run, root=_cli_root(args))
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
    cfg = config_mod.resolve(_cli_root(args))
    run_dir = workspace.find_run(args.run, root=_cli_root(args))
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
    options = _fetch_options(args, cfg)
    results = fetch_mod.fetch_urls(
        run_dir, rows, cfg,
        max_parallel=options["max_parallel"],
        per_domain=options["per_domain"],
        retries=options["retries"],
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
    cfg = config_mod.resolve(_cli_root(args))
    run_dir = workspace.find_run(args.run, root=_cli_root(args))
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
    run_dir = workspace.find_run(args.run, root=_cli_root(args))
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
    run_dir = workspace.find_run(args.run, root=_cli_root(args))
    cfg = config_mod.resolve(_cli_root(args))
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
    # Gate on the same ledger the report rendered (report.py owns that choice and
    # the stale-V3 fallback), so ``vr report`` and ``python scripts/report.py``
    # cannot disagree about the exit code.
    rendered_claims, _has_llm, _stale = report_mod._load_claims(run_dir)
    gate = report_mod._gate_summary(rendered_claims)
    print(json.dumps(
        {"unsafe": gate["unsafe"], "counts": counts, "gate": gate},
        ensure_ascii=False, indent=2,
    ))
    return int(gate["rc"])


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
    """Delegate to the single audit implementation in ``audit.py``.

    Keeping a second copy of the audit flow here is how the two entry points
    ended up disagreeing on the exit code; now they share one function.
    """
    import audit as audit_mod  # noqa: E402 - keeps the research pipeline importable without it

    _apply_verification_level(args, config_mod.resolve(_cli_root(args)))
    try:
        return audit_mod.run_audit_command(args)
    except audit_mod.CannotAudit as exc:
        print(f"[audit] {exc}", file=sys.stderr)
        return 2


def cmd_run(args) -> int:
    if not args.query and not args.urls:
        raise SystemExit("provide --query or --urls")
    cfg = config_mod.resolve(_cli_root(args))
    root = storage.resolve_output_root(_cli_root(args), cfg, ask=not args.no_ask)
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
    options = _fetch_options(args, cfg)
    sources = fetch_mod.fetch_urls(
        run_dir, rows, cfg,
        max_parallel=options["max_parallel"],
        per_domain=options["per_domain"],
        retries=options["retries"],
        agent_command=args.agent_command,
    )
    ok = sum(1 for row in sources if row.get("snapshot_path"))

    summary = {
        "run": str(run_dir),
        "urls": len(rows),
        "fetched": ok,
        "failed": len(rows) - ok,
    }
    # Partial failure is not success: a missing source silently turns into
    # not_found claims later, so the exit code and the manifest must both say so.
    exit_code = 0 if (ok and ok == len(rows)) else 1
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
    elif ok < len(rows) or (verification is not None and verification.get("failed", 0)):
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


def _root_parent() -> argparse.ArgumentParser:
    """Shared ``--root`` option, inherited by every run subcommand."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--root", default=None, metavar="DIR",
        help=(
            "输出根目录：写盘命令用它创建 run，读 run 的命令优先在此查找。"
            "未显式给定时按 --root > 环境变量 > config/local.json > 仓库 runs/ "
            "> last_root > home 的顺序解析。"
        ),
    )
    return parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VeriResearch CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    root_parent = _root_parent()

    init = sub.add_parser("init", help="Create a run folder.", parents=[root_parent])
    init.add_argument("--slug", required=True)
    init.add_argument("--project", default=None)
    init.add_argument("--brief", default=None)
    init.add_argument("--no-ask", action="store_true", help="Do not prompt for the output folder.")
    init.set_defaults(func=cmd_init)

    discover = sub.add_parser("discover", help="Find source URLs.", parents=[root_parent])
    discover.add_argument("--run", required=True)
    discover.add_argument("--query", default=None)
    discover.add_argument("--manual", default=None)
    discover.add_argument("--out", default=None)
    discover.add_argument("--max", type=int, default=10)
    discover.add_argument("--timeout", type=int, default=30)
    discover.set_defaults(func=cmd_discover)

    fetch = sub.add_parser("fetch", help="Fetch URLs and save snapshots.", parents=[root_parent])
    fetch.add_argument("--run", required=True)
    fetch.add_argument("--urls", default=None)
    fetch.add_argument("--url", action="append", default=[])
    fetch.add_argument(
        "--max-parallel", "--workers", dest="max_parallel", type=int, default=None,
        help="并发 worker 上限（未给时取 config 顶层 max_parallel，默认 4）。",
    )
    fetch.add_argument(
        "--per-domain", type=int, default=None,
        help="单域名并发上限（未给时取 config fetch.per_domain，默认 2）。",
    )
    fetch.add_argument(
        "--retries", type=int, default=None,
        help="每个 URL 的重试次数（未给时取 config fetch.retries，默认 1）。",
    )
    fetch.add_argument("--agent-command", default=None)
    fetch.set_defaults(func=cmd_fetch)

    verify = sub.add_parser("verify", help="Verify claims against snapshots.", parents=[root_parent])
    verify.add_argument("--run", required=True)
    verify.add_argument("--claims", default=None)
    verify.add_argument("--report", default=None)
    verify.set_defaults(func=cmd_verify)

    report = sub.add_parser("report", help="Render report skeleton.", parents=[root_parent])
    report.add_argument("--run", required=True)
    report.add_argument("--title", required=True)
    report.add_argument("--narrative", default=None, help="Optional narrative Markdown written by the host agent.")
    report.set_defaults(func=cmd_report)

    status = sub.add_parser("status", help="Show run status, claim counts, and coverage.", parents=[root_parent])
    status.add_argument("--run", required=True)
    status.set_defaults(func=cmd_status)

    audit = sub.add_parser(
        "audit", help="Audit an existing report: report -> claim ledger -> evidence pack.",
        parents=[root_parent],
    )
    audit.add_argument("--report", required=True, help="Report to audit (.md/.txt/.html/.docx/.pdf).")
    audit.add_argument("--run", default=None, help="Existing run directory to reuse.")
    audit.add_argument("--urls", default=None, help="Extra URL list file.")
    audit.add_argument("--title", default=None)
    audit.add_argument("--no-fetch", action="store_true",
                       help="Only use snapshots already present in the run.")
    audit.add_argument("--max-sources", type=int, default=30)
    audit.add_argument("--ledger", default=None,
                       help="Existing claim ledger; resolves [cN] markers to its source ids.")
    audit.add_argument("--in-place", dest="in_place", action="store_true",
                       help="Allow overwriting a research run's verification artefacts.")
    audit.add_argument("--llm", dest="llm_mode", default="auto",
                       choices=["auto", "none", "command", "openai", "host"],
                       help="Independent LLM pass (V3): auto/none/command/openai/host. "
                            "config verification.level=V1 forces none.")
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

    run = sub.add_parser("run", help="Run discover -> fetch -> verify -> report.", parents=[root_parent])
    run.add_argument("--slug", default=None)
    run.add_argument("--query", default=None)
    run.add_argument("--urls", default=None)
    run.add_argument("--claims", default=None)
    run.add_argument("--brief", default=None)
    run.add_argument("--title", default=None)
    run.add_argument("--narrative", default=None, help="Optional narrative Markdown written by the host agent.")
    run.add_argument("--project", default=None)
    run.add_argument("--max", type=int, default=10)
    run.add_argument(
        "--max-parallel", "--workers", dest="max_parallel", type=int, default=None,
        help="并发 worker 上限（未给时取 config 顶层 max_parallel，默认 4）。",
    )
    run.add_argument(
        "--per-domain", type=int, default=None,
        help="单域名并发上限（未给时取 config fetch.per_domain，默认 2）。",
    )
    run.add_argument(
        "--retries", type=int, default=None,
        help="每个 URL 的重试次数（未给时取 config fetch.retries，默认 1）。",
    )
    run.add_argument("--agent-command", default=None)
    run.add_argument("--timeout", type=int, default=30)
    run.add_argument("--no-ask", action="store_true", help="Do not prompt for the output folder.")
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    util.ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
