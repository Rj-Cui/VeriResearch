"""Real-report benchmark (dev split): score the audit engine against human labels.

``bench/cases.json`` (``scripts/bench.py``) is a *self-authored* offline benchmark:
the same person writes the report, plants the errors, and writes the expected
verdicts.  This module is the other half of the story, defined by
``bench/real/spec.md``: a small dev split of real reports written to look like
real AI reports, audited offline against frozen real-page snapshots, and judged
by *independent* sentence-level labels (``labels/gold.jsonl``, plus the two
raw annotator files for kappa).

Pipeline per case::

    load_case()  -> validate case.json / report.md / sources.jsonl / snapshots
                    (content_hash recomputed from the bytes on disk)
    run_case()   -> copy the frozen snapshots into a temp run, anchor the
                    manifest (run_id / snapshot_hashes / sources_sha256), run
                    audit.audit_report(..., allow_fetch=False, llm_mode="none"),
                    verify the evidence pack anchor, return claims + summary
    score()      -> one-to-one label<->claim matching, then the spec §4 metrics

Deliberately no network: every check is reproducible from the frozen bytes, and
``run_case`` proves it by verifying the run folder with ``evidence.verify_pack``.

Exit codes for the CLI: ``0`` ok, ``1`` gate breached, ``2`` data missing/corrupt.

Usage::

    python scripts/bench_real.py --cases-dir bench/real/cases --labels gold
    python scripts/bench_real.py --labels gold --json --min-unsafe-recall 0.8
    python scripts/bench_real.py --labels gold --verbose --max-false-alarm 0.15

The numbers are **dev split only** and must always be quoted with the effect
boundaries in ``bench/real/README.md`` §5 — see ``EFFECT_BOUNDARY`` below.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit as audit_mod  # noqa: E402
import config as config_mod  # noqa: E402
import evidence as evidence_mod  # noqa: E402
import util  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES_DIR = ROOT / "bench" / "real" / "cases"

LABEL_MODES = ("gold", "labeler-a", "labeler-b")
# Optional label field ``claim_category``: it groups the label-level metrics so a
# reviewer can see *which kind* of claim the engine gets wrong (numbers vs
# periods vs directions ...).  Missing categories fall into "uncategorized".
CATEGORY_ORDER = (
    "number",
    "period",
    "direction",
    "citation",
    "scope",
    "statement",
    "uncategorized",
)
UNCATEGORIZED = "uncategorized"
# Verdict classes allowed in a gold label.  Matches bench/real/spec.md §2;
# ``inference`` is recorded for coverage statistics but is not scored.
LABEL_VERDICTS = (
    "supported",
    "partially_supported",
    "contradicted",
    "not_found",
    "stale",
    "inference",
)
DEFECT_VERDICTS = tuple(v for v in LABEL_VERDICTS if v not in ("supported", "inference"))
# Canonical ordering for per-class tables / confusion matrices.
VERDICT_ORDER = (
    "supported",
    "partially_supported",
    "contradicted",
    "not_found",
    "stale",
    "ambiguous",
)
UNMATCHED = "<unmatched>"
MATCH_THRESHOLD = 0.90

EFFECT_BOUNDARY = (
    "dev split，不是公开榜单：6 份报告 / 约 40 条标注，95% CI 很宽。",
    "报告由本会话模型按真实 AI 报告风格撰写，存在作者-模型同源偏差。",
    "标注者是 AI（双人独立 + 裁决），不是人类专家；kappa 只说明内部一致性。",
    "快照冻结于 2026-11；复验以快照 sha256 为准，来源网站随时会改。",
    "未覆盖：stale、V3 语义层、跨语言大段引用、PDF/docx 报告。",
)


class BenchDataError(Exception):
    """The benchmark data is missing or corrupt (CLI exit code 2)."""


# ---------------------------------------------------------------------------
# Sentence normalisation + one-to-one matching
# ---------------------------------------------------------------------------

# ``[1]`` / ``[1,2]`` / ``[1-3]`` / ``【1】`` citation markers.  Reports also use
# markdown links ``[text](url)``; the label protocol only removes ``[n]``, so
# that is all we remove here (the audit already strips richer citation syntax
# from the claim text).
_CITATION_RE = re.compile(
    r"[\[【]\s*\^?[0-9]{1,3}(?:\s*[,，、;；\-–~]\s*\^?[0-9]{1,3})*\s*[\]】]"
)
_WS_RE = re.compile(r"\s+")
_EDGE_PUNCT = (
    " \t\r\n\u3000，,、；;：:。.！!？?…—-–~`\"'“”‘’()（）[]【】{}<>《》"
)


def normalize_sentence(text: Any) -> str:
    """Normalise a sentence for label<->claim matching.

    Removes ``[n]`` citation markers, collapses all whitespace, and strips
    leading/trailing punctuation.  Case is preserved (the labelling protocol
    says ``sentence`` must match the report text), so English matches are
    case-sensitive by design.
    """
    cleaned = _CITATION_RE.sub("", str(text or ""))
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned.strip(_EDGE_PUNCT)


def _claim_text(claim: dict[str, Any]) -> str:
    # Audit claims carry ``text``; a raw sentence row would carry ``sentence``.
    return str(claim.get("text") or claim.get("sentence") or "")


def _label_id(label: dict[str, Any], index: int) -> str:
    return str(label.get("label_id") or f"label-{index + 1}")


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def match_labels_detailed(claims: list[dict[str, Any]],
                          labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One-to-one matching with the order required by the label protocol.

    Stage 0 exact, stage 1 containment, stage 2 fuzzy ``ratio >= 0.90``.  Within
    a stage the highest difflib score wins; every claim and every label is used
    at most once.  Returns records with ``label_index`` / ``claim_index`` (plus
    the matched ``label`` / ``claim``) sorted by label order.
    """
    claim_norms = [normalize_sentence(_claim_text(claim)) for claim in claims]
    candidates: list[tuple[int, float, int, int]] = []
    for label_index, label in enumerate(labels):
        label_norm = normalize_sentence(label.get("sentence"))
        if not label_norm:
            continue
        for claim_index, claim_norm in enumerate(claim_norms):
            if not claim_norm:
                continue
            score = _ratio(label_norm, claim_norm)
            if label_norm == claim_norm:
                stage = 0
            elif label_norm in claim_norm or claim_norm in label_norm:
                stage = 1
            elif score >= MATCH_THRESHOLD:
                stage = 2
            else:
                continue
            candidates.append((stage, score, label_index, claim_index))

    # Prefer exact > containment > fuzzy; inside a stage prefer the highest
    # similarity (difflib), then stable ids so the result is deterministic.
    candidates.sort(
        key=lambda item: (
            item[0],
            -item[1],
            _label_id(labels[item[2]], item[2]),
            str(claims[item[3]].get("claim_id") or ""),
        )
    )
    used_labels: set[int] = set()
    used_claims: set[int] = set()
    matched: list[dict[str, Any]] = []
    stage_names = {0: "exact", 1: "contains", 2: "fuzzy"}
    for stage, score, label_index, claim_index in candidates:
        if label_index in used_labels or claim_index in used_claims:
            continue
        used_labels.add(label_index)
        used_claims.add(claim_index)
        matched.append(
            {
                "label_index": label_index,
                "claim_index": claim_index,
                "label": labels[label_index],
                "claim": claims[claim_index],
                "method": stage_names[stage],
                "stage": stage,
                "score": round(float(score), 4),
            }
        )
    matched.sort(key=lambda item: item["label_index"])
    return matched


def match_labels(claims: list[dict[str, Any]],
                 labels: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return ``{label_id: claim}`` for the one-to-one matching."""
    matched: dict[str, dict[str, Any]] = {}
    for record in match_labels_detailed(claims, labels):
        matched[_label_id(record["label"], record["label_index"])] = record["claim"]
    return matched


# ---------------------------------------------------------------------------
# Case loading / validation
# ---------------------------------------------------------------------------

_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _normalise_hash(value: Any) -> str | None:
    """Normalise ``sha256:<hex>`` / ``<hex>`` to canonical lowercase form."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.lower().startswith("sha256:"):
        text = text[7:].strip()
    text = text.lower()
    if not _HEX_RE.match(text):
        return None
    return "sha256:" + text


def _normalise_snapshot_bytes(data: bytes) -> bytes:
    """Normalise newlines so a frozen snapshot hashes the same in any checkout.

    Git rewrites CRLF to LF (or back) when a dataset file is applied on another
    machine; hashing raw bytes then made the same logical snapshot fail its own
    recorded ``content_hash`` (hit when the patch was applied to the real repo).
    Snapshot *content* is newline-agnostic, so the dataset hashes and
    materialises LF-normalised bytes everywhere.
    """
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _read_jsonl_strict(path: Path, label: str) -> list[dict[str, Any]]:
    """Read JSON lines with file/line context in every error message."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise BenchDataError(f"{label} 无法读取: {exc}") from exc
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise BenchDataError(f"{label} 第 {number} 行不是合法 JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise BenchDataError(f"{label} 第 {number} 行不是 JSON 对象")
        rows.append(row)
    return rows


def _snapshot_rel(row: dict[str, Any], label: str) -> str:
    """Validate that ``snapshot_path`` is a plain path inside ``snapshots/``."""
    raw = str(row.get("snapshot_path") or "").strip()
    if not raw:
        raise BenchDataError(f"{label}: 缺少 snapshot_path")
    candidate = Path(raw)
    if candidate.is_absolute() or raw.startswith("/"):
        raise BenchDataError(f"{label}: snapshot_path 不能是绝对路径: {raw!r}")
    parts = candidate.parts
    if not parts or parts[0] != "snapshots" or ".." in parts:
        raise BenchDataError(
            f"{label}: snapshot_path 必须在 snapshots/ 下（且不能含 ../）: {raw!r}"
        )
    return "/".join(parts)


def load_case(case_dir: Path) -> dict[str, Any]:
    """Validate one ``bench/real/cases/<case_id>/`` directory and load it.

    Required files: ``case.json``, ``report.md``, ``sources.jsonl`` and the
    snapshot bytes referenced by every ledger row.  The recorded
    ``content_hash`` is **recomputed from the bytes on disk** (this is the
    Windows newline trap: the hash covers written bytes, not text re-encoded
    with ``\\n``).  Every structural problem raises :class:`BenchDataError`.

    Labels are *not* required here: a case without ``labels/<mode>.jsonl`` is
    skipped by :func:`score` with a warning, because datasets are generated in
    stages and a labeler file may legitimately be absent.
    """
    case_dir = Path(case_dir)
    if not case_dir.is_dir():
        raise BenchDataError(f"case 目录不存在: {case_dir}")
    warnings: list[str] = []
    dir_name = case_dir.name

    case_json = case_dir / "case.json"
    if not case_json.is_file():
        raise BenchDataError(f"{dir_name}: 缺少 case.json")
    try:
        meta = util.read_json(case_json)
    except (ValueError, OSError) as exc:
        raise BenchDataError(f"{dir_name}: case.json 无法解析: {exc}") from exc
    if not isinstance(meta, dict):
        raise BenchDataError(f"{dir_name}: case.json 必须是 JSON 对象")
    case_id = str(meta.get("case_id") or dir_name).strip() or dir_name
    if meta.get("case_id") and case_id != dir_name:
        warnings.append(f"case.json case_id={case_id!r} 与目录名 {dir_name!r} 不一致")
    split = str(meta.get("split") or "").strip()
    if split != "dev":
        warnings.append(
            f"case.json split={split or '(missing)'}（本评分器只承诺 dev split 口径）"
        )
    expect_conflict = meta.get("expect_conflict")
    if expect_conflict is not None and not isinstance(expect_conflict, bool):
        raise BenchDataError(
            f"{case_id}: case.json expect_conflict 必须是 true/false，"
            f"实际是 {type(expect_conflict).__name__}"
        )

    report_path = case_dir / "report.md"
    if not report_path.is_file():
        raise BenchDataError(f"{case_id}: 缺少 report.md")
    try:
        report_bytes = report_path.read_bytes()
    except OSError as exc:
        raise BenchDataError(f"{case_id}: report.md 无法读取: {exc}") from exc
    if not report_bytes.decode("utf-8-sig", errors="replace").strip():
        raise BenchDataError(f"{case_id}: report.md 为空")

    sources_path = case_dir / "sources.jsonl"
    if not sources_path.is_file():
        raise BenchDataError(f"{case_id}: 缺少 sources.jsonl")
    try:
        sources_bytes = sources_path.read_bytes()
    except OSError as exc:
        raise BenchDataError(f"{case_id}: sources.jsonl 无法读取: {exc}") from exc
    sources = _read_jsonl_strict(sources_path, f"{case_id}/sources.jsonl")
    if not sources:
        raise BenchDataError(f"{case_id}: sources.jsonl 没有任何来源行")

    by_id: dict[str, dict[str, Any]] = {}
    snapshot_hashes: dict[str, str] = {}
    snapshot_bytes: dict[str, bytes] = {}
    referenced_paths: set[str] = set()
    for number, row in enumerate(sources, 1):
        label = f"{case_id}/sources.jsonl 第 {number} 行"
        source_id = str(row.get("source_id") or "").strip()
        if not source_id:
            raise BenchDataError(f"{label}: 缺少 source_id")
        if source_id in by_id:
            raise BenchDataError(f"{label}: source_id 重复: {source_id!r}")
        url = str(row.get("url") or row.get("final_url") or "").strip()
        if not url:
            raise BenchDataError(f"{label}: 缺少 url（报告引用无法解析到该来源）")
        rel = _snapshot_rel(row, label)
        if rel in referenced_paths:
            raise BenchDataError(f"{label}: snapshot_path 重复: {rel!r}")
        referenced_paths.add(rel)
        path = case_dir.joinpath(*rel.split("/"))
        if not path.is_file():
            raise BenchDataError(f"{label}: 快照文件不存在: {rel}")
        try:
            data = _normalise_snapshot_bytes(path.read_bytes())
        except OSError as exc:
            raise BenchDataError(f"{label}: 快照无法读取: {exc}") from exc
        canonical = _normalise_hash(row.get("content_hash"))
        if canonical is None:
            raise BenchDataError(
                f"{label}: content_hash 缺失或不是 sha256:<64 hex>: "
                f"{row.get('content_hash')!r}"
            )
        actual = util.sha256_bytes(data)
        if actual != canonical:
            raise BenchDataError(
                f"{label}: 快照 content_hash 不匹配（记录 {canonical}，实际 {actual}）"
                f" 文件 {rel}；哈希按 LF 归一后的字节计算（跨 checkout 稳定）"
            )
        by_id[source_id] = row
        snapshot_hashes[source_id] = canonical
        snapshot_bytes[source_id] = data

    # case.json repeats the provenance (URL / fetched_at / snapshot sha256).
    # Validate it against the ledger: two copies that disagree are data drift.
    meta_sources = meta.get("sources")
    if meta_sources is not None:
        if not isinstance(meta_sources, list):
            raise BenchDataError(f"{case_id}: case.json sources 必须是数组")
        seen_ids: set[str] = set()
        for number, entry in enumerate(meta_sources, 1):
            if not isinstance(entry, dict):
                raise BenchDataError(f"{case_id}: case.json sources[{number}] 不是对象")
            source_id = str(entry.get("source_id") or "").strip()
            if not source_id:
                raise BenchDataError(f"{case_id}: case.json sources[{number}] 缺少 source_id")
            if source_id not in by_id:
                raise BenchDataError(
                    f"{case_id}: case.json 引用了 sources.jsonl 里不存在的 "
                    f"source_id={source_id!r}"
                )
            if source_id in seen_ids:
                raise BenchDataError(f"{case_id}: case.json sources source_id 重复: {source_id}")
            seen_ids.add(source_id)
            ledger_row = by_id[source_id]
            url = str(entry.get("url") or "").strip()
            known_urls = {
                str(ledger_row.get("url") or "").strip(),
                str(ledger_row.get("final_url") or "").strip(),
            }
            if url and url not in known_urls:
                raise BenchDataError(
                    f"{case_id}/{source_id}: case.json url 与 sources.jsonl 不一致"
                )
            sentinel = entry.get("snapshot") or entry.get("snapshot_path")
            if sentinel and str(sentinel).strip() != str(ledger_row.get("snapshot_path")).strip():
                raise BenchDataError(
                    f"{case_id}/{source_id}: case.json snapshot 与 sources.jsonl "
                    "snapshot_path 不一致"
                )
            meta_hash = _normalise_hash(entry.get("snapshot_sha256"))
            if meta_hash and meta_hash != snapshot_hashes[source_id]:
                raise BenchDataError(
                    f"{case_id}/{source_id}: case.json snapshot_sha256 与 "
                    "sources.jsonl content_hash 不一致"
                )
        undocumented = [sid for sid in by_id if sid not in seen_ids]
        if undocumented:
            warnings.append(
                f"sources.jsonl 里的来源没有写进 case.json provenance: {undocumented}"
            )

    snapshots_root = case_dir / "snapshots"
    if snapshots_root.is_dir():
        for path in sorted(snapshots_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(case_dir).as_posix()
            if rel not in referenced_paths:
                warnings.append(
                    f"快照文件未被 sources.jsonl 引用，不会进入临时 run: {rel}"
                )

    return {
        "case_id": case_id,
        "path": case_dir,
        "case_dir": case_dir,
        "meta": meta,
        "title": str(meta.get("title") or ""),
        "domain": str(meta.get("domain") or ""),
        "language": str(meta.get("language") or ""),
        "split": split or "dev",
        "expect_conflict": expect_conflict,
        "report_path": report_path,
        "report_text": report_bytes.decode("utf-8-sig", errors="replace"),
        "report_sha256": util.sha256_bytes(report_bytes),
        "sources": sources,
        "sources_bytes": sources_bytes,
        "snapshot_hashes": snapshot_hashes,
        "snapshot_bytes": snapshot_bytes,
        "warnings": warnings,
    }


def iter_case_dirs(cases_dir: Path) -> list[Path]:
    """Sorted case directories under ``cases_dir`` (hidden dirs ignored)."""
    cases_dir = Path(cases_dir)
    if not cases_dir.is_dir():
        raise BenchDataError(f"cases 目录不存在: {cases_dir}")
    found: list[Path] = []
    for path in sorted(cases_dir.iterdir()):
        if path.name.startswith("."):
            continue
        if path.is_dir() and (path / "case.json").is_file():
            found.append(path)
    return found


# ---------------------------------------------------------------------------
# One temp run per case (offline, evidence-anchored)
# ---------------------------------------------------------------------------

def _run_sources_bytes(case: dict[str, Any]) -> bytes:
    """Ledger bytes for the temp run, with canonical ``sha256:`` hashes.

    The frozen dataset normally already uses the canonical form; in that case
    the original bytes are copied verbatim so the run mirrors the case.  Only a
    non-canonical spelling forces a rewrite, because ``verify`` compares the
    recorded string byte-for-byte against ``util.sha256_bytes``.
    """
    original = case.get("sources_bytes")
    sources = case.get("sources") or []
    canonical = all(
        str(row.get("content_hash") or "").strip() == _normalise_hash(row.get("content_hash"))
        for row in sources
    )
    if canonical and isinstance(original, (bytes, bytearray)):
        return bytes(original)
    lines = []
    for row in sources:
        row = dict(row)
        row["content_hash"] = _normalise_hash(row.get("content_hash"))
        lines.append(json.dumps(row, ensure_ascii=False) + "\n")
    return "".join(lines).encode("utf-8")


def run_case(case: dict[str, Any], config: dict[str, Any], *,
             workdir: str | Path | None = None) -> dict[str, Any]:
    """Audit one case in a throw-away, fully anchored run directory (offline).

    Copies the frozen snapshots + ``sources.jsonl`` and writes
    ``manifest.json`` with ``run_id`` / ``snapshot_hashes`` / ``sources_sha256``
    so the run passes the evidence-anchor checks; then calls
    ``audit.audit_report(..., allow_fetch=False, llm_mode="none")`` and verifies
    the run with ``evidence.verify_pack``.  An audit or anchor failure is a data
    problem and raises :class:`BenchDataError` (CLI exit code 2).

    ``workdir`` keeps the run folder for inspection; without it the temp folder
    is removed after the result has been collected.
    """
    from_case = dict(case)
    case_dir = Path(from_case.get("case_dir") or from_case.get("path") or "")
    case_id = str(from_case.get("case_id") or case_dir.name or "case")
    if not case_dir.is_dir():
        raise BenchDataError(f"{case_id}: case 目录不存在: {case_dir}")
    report_path = Path(from_case.get("report_path") or case_dir / "report.md")
    sources = list(from_case.get("sources") or [])
    if not sources or not report_path.is_file():
        raise BenchDataError(f"{case_id}: run_case 需要 load_case() 的产物")

    keep = workdir is not None
    temp_root: Path | None = None
    if keep:
        run_root = Path(workdir)
        # Safety: a caller-supplied workdir must never point at (or above) the
        # frozen dataset -- ``run_dir`` is deleted before it is recreated, and
        # bench/real/cases is read-only for this tool.  Checked BEFORE mkdir so
        # even creating the parent cannot write into the dataset.
        run_root_resolved = run_root.resolve()
        case_dir_resolved = case_dir.resolve()
        if (
            run_root_resolved == case_dir_resolved
            or run_root_resolved in case_dir_resolved.parents
            or case_dir_resolved in run_root_resolved.parents
        ):
            raise BenchDataError(
                f"{case_id}: workdir 不能指向 case 目录或其父/子目录: {run_root}"
            )
        run_root.mkdir(parents=True, exist_ok=True)
    else:
        temp_root = Path(tempfile.mkdtemp(prefix="vr-bench-real-"))
        run_root = temp_root
    run_dir = run_root / util.slugify(case_id)

    try:
        if run_dir.exists():
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True)
        sources_bytes = _run_sources_bytes(from_case)

        snapshot_hashes: dict[str, str] = {}
        for row in sources:
            source_id = str(row.get("source_id") or "").strip()
            rel = _snapshot_rel(row, f"{case_id}/sources")
            data = (from_case.get("snapshot_bytes") or {}).get(source_id)
            if data is None:
                data = _normalise_snapshot_bytes(
                    case_dir.joinpath(*rel.split("/")).read_bytes()
                )
            target = run_dir.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            # The manifest anchor must be exactly the ledger's content_hash
            # string (``util.sha256_bytes`` already returns "sha256:<hex>" --
            # never add a second prefix, or evidence reports
            # "ledger-file-changed").
            snapshot_hashes[source_id] = (
                _normalise_hash(row.get("content_hash")) or util.sha256_bytes(data)
            )

        (run_dir / "sources.jsonl").write_bytes(sources_bytes)
        manifest = {
            "schema": "veriresearch.run.v1",
            "run_id": case_id,
            "case_id": case_id,
            "bench": "real",
            "split": str(from_case.get("split") or "dev"),
            "status": "created",
            "created_at": util.now_iso(),
            "report_sha256": from_case.get("report_sha256"),
            "snapshot_hashes": snapshot_hashes,
            "sources_sha256": util.sha256_bytes(sources_bytes),
        }
        # Written BEFORE the audit; sources.jsonl is never rewritten afterwards.
        util.write_json(run_dir / "manifest.json", manifest)

        try:
            summary = audit_mod.audit_report(
                report_path, run_dir, config,
                allow_fetch=False, llm_mode="none",
            )
        except (audit_mod.CannotAudit, SystemExit) as exc:
            raise BenchDataError(f"{case_id}: 无法离线审计: {exc}") from exc
        except (OSError, ValueError) as exc:
            raise BenchDataError(f"{case_id}: 审计过程出错: {exc}") from exc

        claims = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
        conflicts = util.read_json(run_dir / "outputs" / "conflicts.json", default={}) or {}
        try:
            anchor = evidence_mod.verify_pack(run_dir)
        except evidence_mod.EvidenceError as exc:
            raise BenchDataError(f"{case_id}: 证据锚校验无法执行: {exc}") from exc
        if not anchor.get("ok"):
            raise BenchDataError(
                f"{case_id}: 临时 run 未通过证据锚校验: "
                + "; ".join(anchor.get("errors") or [])[:500]
            )

        conflict_count = int(conflicts.get("count") or 0)
        if not conflict_count:
            conflict_count = len(conflicts.get("conflicts") or [])
        return {
            "case_id": case_id,
            "split": str(from_case.get("split") or "dev"),
            "claims": claims,
            "claim_count": len(claims),
            "summary": summary,
            "verdict_counts": dict(summary.get("counts") or {}),
            "conflicts": conflicts,
            "conflict_count": conflict_count,
            "sources": len(sources),
            "evidence": {
                "ok": True,
                "root": anchor.get("root"),
                "checks": anchor.get("checks"),
            },
            "run_dir": str(run_dir) if keep else None,
        }
    finally:
        if temp_root is not None:
            shutil.rmtree(temp_root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

def labels_path(case: dict[str, Any], mode: str) -> Path:
    case_dir = Path(case.get("case_dir") or case.get("path") or "")
    return case_dir / "labels" / f"{mode}.jsonl"


def load_labels(case: dict[str, Any], mode: str) -> list[dict[str, Any]] | None:
    """Load + validate one ``labels/<mode>.jsonl``; ``None`` when absent."""
    if mode not in LABEL_MODES:
        raise BenchDataError(
            f"未知标注模式 {mode!r}（支持: {', '.join(LABEL_MODES)}）"
        )
    case_dir = Path(case.get("case_dir") or case.get("path") or "")
    case_id = str(case.get("case_id") or case_dir.name)
    path = labels_path(case, mode)
    if not path.is_file():
        return None
    rows = _read_jsonl_strict(path, f"{case_id}/labels/{mode}.jsonl")
    seen_ids: set[str] = set()
    for number, row in enumerate(rows, 1):
        label = f"{case_id}/labels/{mode}.jsonl 第 {number} 行"
        label_id = str(row.get("label_id") or "").strip()
        if not label_id:
            raise BenchDataError(f"{label}: 缺少 label_id")
        if label_id in seen_ids:
            raise BenchDataError(f"{label}: label_id 重复: {label_id!r}")
        seen_ids.add(label_id)
        sentence = str(row.get("sentence") or "").strip()
        if not sentence:
            raise BenchDataError(f"{label}: 缺少 sentence")
        expected = str(row.get("expected_verdict") or "").strip()
        if expected not in LABEL_VERDICTS:
            raise BenchDataError(
                f"{label}: expected_verdict={expected!r} 不在标注协议类别内"
                f"（{', '.join(LABEL_VERDICTS)}）"
            )
        row_case = str(row.get("case_id") or "").strip()
        if row_case and row_case != case_id:
            raise BenchDataError(
                f"{label}: case_id={row_case!r} 与 case {case_id!r} 不一致"
            )
    return rows


def _case_claims(case: dict[str, Any]) -> list[dict[str, Any]]:
    """Claims produced for the case (from ``run_case`` under ``run``/``result``)."""
    for key in ("run", "result"):
        run = case.get(key)
        if isinstance(run, dict) and isinstance(run.get("claims"), list):
            return list(run["claims"])
    if isinstance(case.get("claims"), list):
        return list(case["claims"])
    return []


def _case_conflict_count(case: dict[str, Any]) -> int:
    for key in ("run", "result"):
        run = case.get(key)
        if isinstance(run, dict):
            conflicts = run.get("conflicts")
            if isinstance(conflicts, dict):
                return int(conflicts.get("count") or len(conflicts.get("conflicts") or []))
            if isinstance(conflicts, int):
                return conflicts
            if run.get("conflict_count") is not None:
                return int(run.get("conflict_count") or 0)
    if isinstance(case.get("conflict_count"), int):
        return int(case["conflict_count"])
    return 0


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def _ratio_metric(numerator: int, denominator: int, *, empty: float) -> float:
    return round(numerator / denominator, 4) if denominator else empty


def cohen_kappa(pairs: Iterable[tuple[str, str]]) -> tuple[float | None, int]:
    """Cohen's kappa for two annotators' verdict labels (dataset quality)."""
    pairs = list(pairs)
    if not pairs:
        return None, 0
    total = len(pairs)
    observed = sum(1 for first, second in pairs if first == second) / total
    first_counts = Counter(first for first, _ in pairs)
    second_counts = Counter(second for _, second in pairs)
    expected = sum(
        (first_counts[key] / total) * (second_counts.get(key, 0) / total)
        for key in first_counts
    )
    if expected >= 1.0:
        return (1.0 if observed >= 1.0 else 0.0), total
    return round((observed - expected) / (1.0 - expected), 4), total


def _read_optional_labels(case: dict[str, Any], mode: str) -> list[dict[str, Any]] | None:
    try:
        return load_labels(case, mode)
    except BenchDataError:
        raise
    except OSError:
        return None


def _per_class(confusion: dict[str, Counter], classes: list[str]) -> dict[str, dict[str, Any]]:
    predicted_totals: Counter = Counter()
    support: dict[str, int] = {}
    for expected, row in confusion.items():
        for predicted, count in row.items():
            if predicted != UNMATCHED:
                predicted_totals[predicted] += count
        support[expected] = sum(row.values())
    per_class: dict[str, dict[str, Any]] = {}
    for name in classes:
        true_positive = confusion.get(name, Counter()).get(name, 0)
        false_positive = predicted_totals.get(name, 0) - true_positive
        false_negative = support.get(name, 0) - true_positive
        precision = true_positive / (true_positive + false_positive) if (
            true_positive + false_positive
        ) else 0.0
        recall = true_positive / (true_positive + false_negative) if (
            true_positive + false_negative
        ) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        per_class[name] = {
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "support": support.get(name, 0),
            "predicted": predicted_totals.get(name, 0),
        }
    return per_class


def _claim_category(label: dict[str, Any]) -> str:
    """Optional ``claim_category`` (number/period/direction/...); default group."""
    value = str(label.get("claim_category") or "").strip()
    return value or UNCATEGORIZED


def _category_metrics(
    buckets: dict[str, dict[str, int]],
) -> dict[str, dict[str, Any]]:
    """Per-category unsafe_recall / false_alarm_rate / exact_accuracy.

    Categories come from the optional label field ``claim_category``; labels
    without it land in ``"uncategorized"``.  Only scorable labels (everything
    except ``inference``) are counted here; ``n_inference`` is reported for
    context.
    """
    ordered = [name for name in CATEGORY_ORDER if name in buckets]
    ordered += sorted(name for name in buckets if name not in CATEGORY_ORDER)
    metrics: dict[str, dict[str, Any]] = {}
    for name in ordered:
        bucket = buckets[name]
        scored = bucket.get("defects", 0) + bucket.get("controls", 0)
        metrics[name] = {
            "n_labels": bucket.get("labels", 0),
            "n_inference": bucket.get("inference", 0),
            "n_scored": scored,
            "n_matched": bucket.get("matched", 0),
            "n_defects": bucket.get("defects", 0),
            "n_controls": bucket.get("controls", 0),
            "counts": {
                "defects_found": bucket.get("defects_found", 0),
                "controls_clean": bucket.get("controls_clean", 0),
                "exact": bucket.get("exact", 0),
            },
            "unsafe_recall": _ratio_metric(
                bucket.get("defects_found", 0), bucket.get("defects", 0), empty=1.0
            ),
            "false_alarm_rate": _ratio_metric(
                bucket.get("controls", 0) - bucket.get("controls_clean", 0),
                bucket.get("controls", 0),
                empty=0.0,
            ),
            "exact_accuracy": _ratio_metric(
                bucket.get("exact", 0), scored, empty=0.0
            ),
        }
    return metrics


def score(cases: list[dict[str, Any]], labels_mode: str) -> dict[str, Any]:
    """Aggregate the spec §4 metrics over already-audited cases.

    ``cases`` are :func:`load_case` dicts with the :func:`run_case` result under
    ``"run"`` (``"result"`` and a bare ``"claims"`` list are also accepted so the
    metric math can be unit-tested without a full audit).

    A case whose ``labels/<labels_mode>.jsonl`` is missing is skipped with a
    warning on **stderr**; it contributes nothing to any denominator.
    """
    if labels_mode not in LABEL_MODES:
        raise BenchDataError(
            f"未知标注模式 {labels_mode!r}（支持: {', '.join(LABEL_MODES)}）"
        )

    n_labels = n_inference = n_defects = n_controls = 0
    n_matched = n_matched_scored = 0
    n_defects_found = n_controls_clean = n_exact = 0
    confusion: dict[str, Counter] = {}
    disagreements: list[dict[str, Any]] = []
    unmatched_labels: list[dict[str, Any]] = []
    per_case: list[dict[str, Any]] = []
    skipped_cases: list[dict[str, Any]] = []
    conflict_correct = conflict_total = 0
    included: list[dict[str, Any]] = []
    case_ids: set[str] = set()
    # Optional claim_category buckets for the per-category metric block.
    categories: dict[str, dict[str, int]] = {}

    def bucket(label: dict[str, Any]) -> dict[str, int]:
        return categories.setdefault(_claim_category(label), Counter())


    for case in cases:
        case_dir = case.get("case_dir") or case.get("path")
        if not case_dir:
            raise BenchDataError("score 收到了没有 case_dir/path 的 case 字典")
        case_id = str(case.get("case_id") or Path(str(case_dir)).name)
        if case_id in case_ids:
            raise BenchDataError(f"重复的 case_id: {case_id!r}")
        case_ids.add(case_id)
        labels = load_labels(case, labels_mode)
        if labels is None:
            reason = f"缺少 {labels_mode}.jsonl"
            print(
                f"[bench-real] 跳过 case {case_id}: {reason}"
                f"（{labels_path(case, labels_mode)}）",
                file=sys.stderr,
            )
            skipped_cases.append({"case_id": case_id, "reason": reason})
            continue
        included.append(case)
        claims = _case_claims(case)
        matched = match_labels_detailed(claims, labels)
        matched_by_label = {record["label_index"]: record for record in matched}
        n_matched += len(matched)

        case_defects = case_defects_found = 0
        case_controls = case_controls_clean = 0
        for label_index, label in enumerate(labels):
            label_id = _label_id(label, label_index)
            sentence = str(label.get("sentence") or "")
            expected = str(label.get("expected_verdict") or "").strip()
            category = bucket(label)
            record = matched_by_label.get(label_index)
            claim = record["claim"] if record else None
            actual = str(claim.get("verdict") or "pending") if claim is not None else None
            n_labels += 1
            category["labels"] += 1
            if expected == "inference":
                n_inference += 1
                category["inference"] += 1
                if record is None:
                    unmatched_labels.append(
                        {
                            "label_id": label_id,
                            "case_id": case_id,
                            "sentence": sentence,
                            "expected_verdict": expected,
                            "claim_category": _claim_category(label),
                        }
                    )
                continue

            is_control = expected == "supported"
            if record is not None:
                n_matched_scored += 1
                category["matched"] += 1
            if is_control:
                n_controls += 1
                case_controls += 1
                category["controls"] += 1
                # Project convention (scripts/bench.py): a control only passes
                # when the claim was produced AND judged ``supported``; a missed
                # control is not "clean" and therefore lowers the metric.
                if record is not None and actual == "supported":
                    n_controls_clean += 1
                    case_controls_clean += 1
                    category["controls_clean"] += 1
            else:
                n_defects += 1
                case_defects += 1
                category["defects"] += 1
                if record is not None and actual != "supported":
                    n_defects_found += 1
                    case_defects_found += 1
                    category["defects_found"] += 1

            predicted = actual if record is not None else UNMATCHED
            confusion.setdefault(expected, Counter())[predicted] += 1
            exact = record is not None and actual == expected
            if exact:
                n_exact += 1
                category["exact"] += 1
            else:
                disagreements.append(
                    {
                        "label_id": label_id,
                        "case_id": case_id,
                        "sentence": sentence,
                        "expected": expected,
                        "actual": actual,
                        "matched": record is not None,
                        "method": record["method"] if record else None,
                        "score": record["score"] if record else None,
                        "claim_category": _claim_category(label),
                        "defect_type": label.get("defect_type"),
                        "reason": label.get("reason"),
                    }
                )
            if record is None:
                unmatched_labels.append(
                    {
                        "label_id": label_id,
                        "case_id": case_id,
                        "sentence": sentence,
                        "expected_verdict": expected,
                        "claim_category": _claim_category(label),
                    }
                )

        expect_conflict = case.get("expect_conflict")
        predicted_conflict = _case_conflict_count(case) > 0
        conflict_ok: bool | None = None
        if isinstance(expect_conflict, bool):
            conflict_total += 1
            conflict_ok = predicted_conflict == expect_conflict
            conflict_correct += int(conflict_ok)
        per_case.append(
            {
                "case_id": case_id,
                "claims": len(claims),
                "labels": len(labels),
                "matched": len(matched),
                "label_coverage": _ratio_metric(len(matched), len(labels), empty=0.0),
                "defects": case_defects,
                "defects_found": case_defects_found,
                "controls": case_controls,
                "controls_clean": case_controls_clean,
                "conflict_expected": expect_conflict if isinstance(expect_conflict, bool) else None,
                "conflict_predicted": predicted_conflict,
                "conflict_ok": conflict_ok,
            }
        )

    # Raw annotator agreement (spec §3.4): kappa over scorable + inference labels.
    kappa_pairs: list[tuple[str, str]] = []
    for case in included:
        first = _read_optional_labels(case, "labeler-a")
        second = _read_optional_labels(case, "labeler-b")
        if first is None or second is None:
            continue
        first_map = {
            normalize_sentence(row.get("sentence")): str(row.get("expected_verdict") or "")
            for row in first
        }
        second_map = {
            normalize_sentence(row.get("sentence")): str(row.get("expected_verdict") or "")
            for row in second
        }
        for sentence, verdict in first_map.items():
            if sentence and sentence in second_map:
                kappa_pairs.append((verdict, second_map[sentence]))
    kappa, kappa_n = cohen_kappa(kappa_pairs)

    class_set: list[str] = []
    for verdict in VERDICT_ORDER:
        if verdict in confusion or any(verdict in row for row in confusion.values()):
            class_set.append(verdict)
    extra = sorted(
        name
        for row in confusion.values()
        for name in row
        if name != UNMATCHED and name not in VERDICT_ORDER
    )
    for name in extra:
        if name not in class_set:
            class_set.append(name)

    matrix: dict[str, dict[str, int]] = {}
    for expected in class_set:
        row = confusion.get(expected, Counter())
        matrix[expected] = {
            predicted: int(row.get(predicted, 0)) for predicted in class_set
        }
        if row.get(UNMATCHED):
            matrix[expected][UNMATCHED] = int(row[UNMATCHED])

    scorable = n_defects + n_controls
    return {
        "labels_mode": labels_mode,
        "n_cases": len(included),
        "n_cases_skipped": len(skipped_cases),
        "n_labels": n_labels,
        "n_inference": n_inference,
        "n_scored": scorable,
        "n_defects": n_defects,
        "n_controls": n_controls,
        "n_matched": n_matched,
        "label_coverage": _ratio_metric(n_matched, n_labels, empty=0.0),
        # Inference labels are excluded from all scoring metrics per spec §2,
        # but they stay in label_coverage's denominator so the coverage number
        # still tells the truth about the label set.  This second view makes
        # the exclusion explicit for callers that want "scored only".
        "label_coverage_scored": _ratio_metric(n_matched_scored, scorable, empty=0.0),
        # A missing denominator means "nothing to miss" / "nothing to clear",
        # the same convention as scripts/bench.py; the n_* counts stay visible.
        "unsafe_recall": _ratio_metric(n_defects_found, n_defects, empty=1.0),
        "false_alarm_rate": _ratio_metric(
            n_controls - n_controls_clean, n_controls, empty=0.0
        ),
        "exact_accuracy": _ratio_metric(n_exact, scorable, empty=0.0),
        "category_metrics": _category_metrics(categories),
        "per_class": _per_class(confusion, class_set),
        "confusion_matrix": matrix,
        "conflict_case_accuracy": (
            _ratio_metric(conflict_correct, conflict_total, empty=0.0)
            if conflict_total
            else None
        ),
        "n_conflict_cases": conflict_total,
        "counts": {
            "matched": n_matched,
            "defects_found": n_defects_found,
            "controls_clean": n_controls_clean,
            "exact": n_exact,
            "conflict_correct": conflict_correct,
        },
        "kappa": kappa,
        "kappa_n": kappa_n,
        "cases": per_case,
        "skipped_cases": skipped_cases,
        "unmatched_labels": unmatched_labels,
        "disagreements": disagreements,
    }


# ---------------------------------------------------------------------------
# Rendering + CLI
# ---------------------------------------------------------------------------

def _format_metric(value: Any, numerator: int, denominator: int) -> str:
    if value is None:
        return "n/a"
    return f"{value:.4f} ({numerator}/{denominator})"


def render_report(result: dict[str, Any], *, verbose: bool = False) -> str:
    """Human-readable scorecard (stdout normally, stderr under ``--json``)."""
    counts = result.get("counts") or {}
    lines = [
        "Real-report benchmark — dev split（spec v0.1；数字只能以 dev split 口径引用）",
        "",
        f"- case：{result['n_cases']} 个参与评分，{result['n_cases_skipped']} 个因缺标注跳过",
        f"- 标注：{result['n_labels']} 条（缺陷 {result['n_defects']} / 对照 {result['n_controls']} "
        f"/ 推断 {result['n_inference']}），模式 `{result['labels_mode']}`；"
        f"推断类不计入评分（仅计入 label_coverage 分母，评分口径覆盖率 "
        f"{result['label_coverage_scored']:.4f}）",
        "",
        "指标:",
        "  label_coverage        "
        + _format_metric(
            result["label_coverage"],
            int(counts.get("matched", 0)),
            result["n_labels"],
        )
        + "   ← 被产出 claim 匹配上的 gold 标注比例",
        "  unsafe_recall         "
        + _format_metric(
            result["unsafe_recall"],
            int(counts.get("defects_found", 0)),
            result["n_defects"],
        )
        + "   ← 缺陷被判非 supported 的比例（主指标）",
        "  false_alarm_rate      "
        + _format_metric(
            result["false_alarm_rate"],
            result["n_controls"] - int(counts.get("controls_clean", 0)),
            result["n_controls"],
        )
        + "   ← 对照未判 supported 的比例（主指标）",
        "  exact_accuracy        "
        + _format_metric(
            result["exact_accuracy"],
            int(counts.get("exact", 0)),
            result["n_scored"],
        )
        + "   ← 与 gold verdict 完全一致的比例",
        "  conflict_case_accuracy "
        + (
            "n/a"
            if result["conflict_case_accuracy"] is None
            else f"{result['conflict_case_accuracy']:.4f} "
            f"({int(counts.get('conflict_correct', 0))}/{result['n_conflict_cases']})"
        )
        + "   ← case 级跨源冲突判断正确率",
        "  kappa                 "
        + (
            "n/a（缺 labeler-a / labeler-b）"
            if result["kappa"] is None
            else f"{result['kappa']:.4f} (n={result['kappa_n']})"
        )
        + "   ← 双标注一致率（数据集质量，不是核查器分数）",
        "",
        "按标注类别（claim_category；缺失归 uncategorized）:",
        "  类别                    评分 缺陷(检出) 对照(干净) unsafe   false_alarm exact",
    ]
    for name, metrics in result["category_metrics"].items():
        category_counts = metrics.get("counts") or {}
        lines.append(
            f"  {name:<22} {metrics['n_scored']:<4} "
            f"{metrics['n_defects']}({category_counts.get('defects_found', 0)})"
            f"{'':<8}{metrics['n_controls']}({category_counts.get('controls_clean', 0)})"
            f"{'':<9}{metrics['unsafe_recall']:<8.4f} "
            f"{metrics['false_alarm_rate']:<11.4f} {metrics['exact_accuracy']:.4f}"
        )
    lines.extend([
        "",
        "按类别（P / R / F1 / support / predicted）:",
        "  类别                    P       R       F1      support predicted",
    ])
    for name, metrics in result["per_class"].items():
        lines.append(
            f"  {name:<22} {metrics['precision']:<7.4f} {metrics['recall']:<7.4f} "
            f"{metrics['f1']:<7.4f} {metrics['support']:<7} {metrics['predicted']}"
        )
    if result["confusion_matrix"]:
        lines.append("")
        lines.append("混淆矩阵（行 = gold，列 = 判定；<unmatched> = 没抽到对应 claim）:")
        columns = list(next(iter(result["confusion_matrix"].values())).keys())
        header = "  " + "gold \\ pred".ljust(22) + "".join(
            f"{name[:14]:>16}" for name in columns
        )
        lines.append(header)
        for expected, row in result["confusion_matrix"].items():
            lines.append(
                "  "
                + expected.ljust(22)
                + "".join(f"{int(row.get(name, 0)):>16}" for name in columns)
            )
    lines.append("")
    lines.append("每 case:")
    lines.append("  case                    claims labels matched 缺陷(检出) 对照(干净) 冲突")
    for case in result["cases"]:
        conflict = (
            "n/a"
            if case["conflict_expected"] is None
            else ("✓" if case["conflict_ok"] else "✗")
            + f" (expected={case['conflict_expected']}, got={case['conflict_predicted']})"
        )
        lines.append(
            f"  {case['case_id']:<24}{case['claims']:<7}{case['labels']:<7}"
            f"{case['matched']:<8}{case['defects']}({case['defects_found']})"
            f"{'':<8}{case['controls']}({case['controls_clean']}){'':<8}{conflict}"
        )
    if result["skipped_cases"]:
        lines.append("")
        lines.append("跳过的 case（缺标注，不计入任何分母）:")
        for skipped in result["skipped_cases"]:
            lines.append(f"  - {skipped['case_id']}: {skipped['reason']}")
    if verbose and result["unmatched_labels"]:
        lines.append("")
        lines.append("未匹配的 gold 标注（抽取/切分可能有漏）:")
        for label in result["unmatched_labels"]:
            lines.append(
                f"  - [{label['case_id']}] {label['label_id']} "
                f"({label['expected_verdict']}): {label['sentence'][:80]}"
            )
    if verbose and result["disagreements"]:
        lines.append("")
        lines.append("与 gold 不一致的判定:")
        for item in result["disagreements"]:
            lines.append(
                f"  - [{item['case_id']}] {item['label_id']} gold={item['expected']} "
                f"判定={item['actual'] or '<未抽出>'} "
                f"匹配={item['method'] or '无'} ({item['score']}): "
                f"{item['sentence'][:80]}"
            )
    lines.append("")
    lines.append("效力边界（引用任何数字时必须同时给出）:")
    for item in EFFECT_BOUNDARY:
        lines.append(f"  - {item}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vr bench-real",
        description=(
            "真实报告基准（dev split）：用人工标注评分 audit 输出。\n"
            "数据来自 bench/real/cases/<case_id>/，离线复验，不联网。\n"
            "退出码：0 通过；1 门禁不达标；2 数据缺失/损坏。"
        ),
        epilog=(
            "示例:\n"
            "  vr bench-real --cases-dir bench/real/cases --labels gold --json\n"
            "  vr bench-real --labels gold --min-unsafe-recall 0.8 --max-false-alarm 0.15\n"
            "注意：任何对外数字都必须标注 dev split，并附 bench/real/README.md 的效力边界。"
        ),
    )
    parser.add_argument(
        "--cases-dir", default=str(DEFAULT_CASES_DIR),
        help=f"case 根目录（默认 {DEFAULT_CASES_DIR}）",
    )
    parser.add_argument(
        "--labels", choices=LABEL_MODES, default="gold",
        help="用哪份标注评分（默认 gold）",
    )
    parser.add_argument("--json", action="store_true", help="stdout 只输出 JSON（人类表格走 stderr）")
    parser.add_argument("--verbose", action="store_true", help="输出未匹配标注与不一致明细")
    parser.add_argument(
        "--min-unsafe-recall", type=float, default=None,
        help="门禁：unsafe_recall 下限，不达标 rc=1",
    )
    parser.add_argument(
        "--max-false-alarm", type=float, default=None,
        help="门禁：false_alarm_rate 上限，不达标 rc=1",
    )
    return parser


def _print_warnings(case: dict[str, Any]) -> None:
    for warning in case.get("warnings") or []:
        print(f"[bench-real] {case.get('case_id')}: {warning}", file=sys.stderr)


def _payload(score_result: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, Any]:
    splits = sorted({str(case.get("split") or "dev") for case in cases})
    return {
        "schema": "veriresearch.bench-real/v1",
        "spec": "bench/real/spec.md v0.1",
        "split": splits[0] if len(splits) == 1 else "mixed:" + ",".join(splits),
        "labels_mode": score_result["labels_mode"],
        "boundary": list(EFFECT_BOUNDARY),
        **score_result,
    }


def _run(args: argparse.Namespace) -> int:
    cases_dir = Path(args.cases_dir)
    case_dirs = iter_case_dirs(cases_dir)
    if not case_dirs:
        raise BenchDataError(f"{cases_dir} 下没有任何 case 目录")
    config = config_mod.load_defaults()
    cases: list[dict[str, Any]] = []
    for case_dir in case_dirs:
        case = load_case(case_dir)
        _print_warnings(case)
        result = run_case(case, config)
        cases.append({**case, "run": result})
    if not cases:
        raise BenchDataError(f"{cases_dir} 下没有可运行的 case")

    result = _payload(score(cases, args.labels), cases)
    if result["n_labels"] == 0:
        raise BenchDataError(
            f"没有任何可评分的标注（--labels {args.labels}）："
            "检查各 case 的 labels/ 目录是否已由标注者产出"
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.verbose:
            print(render_report(result, verbose=True), file=sys.stderr)
    else:
        print(render_report(result, verbose=args.verbose))

    breaches: list[str] = []
    if args.min_unsafe_recall is not None and result["unsafe_recall"] < args.min_unsafe_recall:
        breaches.append(
            f"unsafe_recall {result['unsafe_recall']:.4f} < --min-unsafe-recall "
            f"{args.min_unsafe_recall}"
        )
    if args.max_false_alarm is not None and result["false_alarm_rate"] > args.max_false_alarm:
        breaches.append(
            f"false_alarm_rate {result['false_alarm_rate']:.4f} > --max-false-alarm "
            f"{args.max_false_alarm}"
        )
    if breaches:
        print("\nBENCH-REAL FAILED: " + "; ".join(breaches), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        util.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001 - stdio hardening must never break the CLI
        pass
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse: --help / bad usage -> return the code
        return int(exc.code or 0)
    try:
        return _run(args)
    except BenchDataError as exc:
        print(f"[bench-real] 数据错误: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"[bench-real] 无法完成: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
