"""Evidence pack v1: deterministic export, offline verification, external anchor.

A run folder already holds the evidence (manifest / sources / snapshots /
claims / outputs), but a run folder is not a *deliverable*: it carries local
absolute paths and run timestamps, it may hold optional files, and a third
party cannot tell whether the whole folder was rewritten after the fact.

This module defines the missing delivery format:

* ``pack_root``  — one hash over the canonical evidence content (no timestamp,
  no absolute path).  Record it outside the pack (git commit / ticket / mail)
  and the evidence cannot change afterwards without changing the root.
* ``export_pack`` — deterministic zip of the deliverable subset plus
  ``PACK.json`` (per-file sha256 + pack_root).  The same run exported twice
  yields byte-identical zips.
* ``verify_pack`` — offline verification of a zip or a run folder: per-file
  hashes vs PACK.json, snapshot hashes vs ``sources.jsonl``, the ledger vs the
  manifest anchors, pack_root recomputation, and the optional *external* anchor
  (``expect_root``).
* ``anchor_line`` — one paste-ready line for a git commit / ticket / e-mail.

The format is deliberately standard-library only, so a recipient can verify a
pack on any Python 3.10+ machine without installing VeriResearch's optional
dependencies.  See ``docs/evidence-pack-v1.md`` for the protocol and the
threat model.

Exit codes of the CLI (``vr evidence ...``) follow the verification contract:
0 = 通过, 1 = 不一致（包可读但校验失败）, 2 = 无法验证（目标缺失/不是证据包）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

# Flat imports, like the rest of scripts/: the folder itself is a sys.path entry.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

PACK_ROOT_SCHEMA = "veriresearch.pack-root.v1"
PACK_SCHEMA = "veriresearch.evidence-pack.v1"
CREATED_BY = "veriresearch 0.3.2"
PACK_ENTRY = "PACK.json"

# Deterministic zip metadata: the DOS epoch (1980-01-01) is the oldest value a
# zip date can carry.  A fixed mtime means two exports of the same run are
# byte-identical instead of differing by the export time.
FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
ZIP_COMPRESS_LEVEL = 9

# A verifier reads an untrusted archive: bound entry count and uncompressed
# bytes so a 42-zip cannot exhaust memory before verification starts.
MAX_PACK_ENTRIES = 100_000
MAX_PACK_BYTES = 512 * 1024 * 1024

# The deliverable subset.  Everything else (report.md, llm-verification/,
# logs/, self-check/, claims.audit/llm-verified/...) stays local.
TOP_FILES = ("manifest.json", "sources.jsonl")
CLAIM_FILES = ("claims/claims.jsonl", "claims/claims.verified.jsonl")
OUTPUT_FILES = (
    "outputs/audit.md",
    "outputs/audit.json",
    "outputs/conflicts.json",
    "outputs/verification.json",
)

_ZERO_HASH = "sha256:" + ("0" * 64)


class EvidenceError(Exception):
    """Target cannot be treated as an evidence pack (CLI rc=2)."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _safe_rel(value: Any) -> PurePosixPath | None:
    """Normalise a relative posix path; return None for absolute/escaping ones.

    The pack is untrusted input (a zip from a third party), so every path taken
    from it is normalised here: backslashes are treated as separators, ``..``
    and absolute paths (including Windows drive letters) are rejected.
    """
    text = str(value or "").strip().replace("\\", "/")
    if not text or text.startswith("/"):
        return None
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    if ":" in path.parts[0]:
        return None
    return path


def _decode_utf8(data: bytes, label: str) -> str:
    try:
        # utf-8-sig: an editor on Windows may have saved a BOM.
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise EvidenceError(f"{label} 不是 UTF-8: {exc}") from exc


def _json_nesting_depth(text: str, limit: int = 64) -> int:
    """Depth of ``[``/``{`` nesting outside strings (deterministic, cheap).

    ``json.loads`` only raises RecursionError on some Python versions/builds; an
    explicit pre-scan makes the rejection of a deeply nested pack deterministic
    and version-independent (a 5000-level bomb must never be parsed at all).
    """
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > limit:
                return depth
        elif char in "]}":
            depth = max(0, depth - 1)
    return depth


def _parse_json_bytes(data: bytes, label: str) -> Any:
    text = _decode_utf8(data, label)
    if _json_nesting_depth(text) > 64:
        raise EvidenceError(f"{label} JSON 嵌套过深: 超过 64 层")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise EvidenceError(f"{label} 不是有效 JSON: {exc}") from exc
    except RecursionError as exc:
        raise EvidenceError(f"{label} JSON 嵌套过深: {exc}") from exc


def _parse_jsonl_bytes(data: bytes, label: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    text = _decode_utf8(data, label)
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise EvidenceError(f"{label} 第 {number} 行不是有效 JSON: {exc}") from exc
        except RecursionError as exc:
            raise EvidenceError(f"{label} 第 {number} 行 JSON 嵌套过深: {exc}") from exc
        if not isinstance(row, dict):
            raise EvidenceError(f"{label} 第 {number} 行不是 JSON 对象")
        rows.append(row)
    return rows


def _parse_manifest(data: bytes | None) -> dict[str, Any]:
    """Missing manifest -> {} (pack_root tolerates it); malformed -> error."""
    if data is None:
        return {}
    manifest = _parse_json_bytes(data, "manifest.json")
    if not isinstance(manifest, dict):
        raise EvidenceError("manifest.json 不是 JSON 对象")
    return manifest


def _parse_sources(data: bytes | None) -> list[dict[str, Any]]:
    """Missing ledger -> []; malformed -> error."""
    if data is None:
        return []
    return _parse_jsonl_bytes(data, "sources.jsonl")


def _snapshot_rel(row: dict[str, Any]) -> tuple[str | None, str | None]:
    """Resolve ``snapshot_path`` and keep it inside ``<run>/snapshots``."""
    rel = _safe_rel(row.get("snapshot_path"))
    if rel is None:
        return None, "snapshot_path 缺失、为绝对路径或包含 ../"
    if rel.parts[0] != "snapshots":
        return None, "snapshot_path 不在 snapshots/ 目录下"
    return rel.as_posix(), None


def _canonical_bytes(payload: dict[str, Any]) -> bytes:
    """Canonical JSON: sorted keys, compact separators, stable UTF-8 bytes.

    No timestamp, no absolute path: only the schema name, hashes, and the
    source ids that the ledger itself chose.
    """
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return text.encode("utf-8")


def _recorded_sources_sha256(manifest: dict[str, Any]) -> str | None:
    value = manifest.get("sources_sha256")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _normalize_root(value: Any) -> str | None:
    """Accept ``<hex>`` or ``sha256:<hex>`` (any case) as an anchor token."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.lower().startswith("sha256:"):
        text = text[7:]
    return "sha256:" + text.lower()


# ---------------------------------------------------------------------------
# Read views: a run directory and a zip expose the same ``read``/``exists`` API
# ---------------------------------------------------------------------------


class _RunView:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)

    def _path(self, rel: str) -> Path | None:
        safe = _safe_rel(rel)
        if safe is None:
            return None
        return self.run_dir.joinpath(*safe.parts)

    def read(self, rel: str) -> bytes | None:
        path = self._path(rel)
        if path is None:
            return None
        try:
            return path.read_bytes() if path.is_file() else None
        except OSError:
            return None

    def exists(self, rel: str) -> bool:
        path = self._path(rel)
        return bool(path is not None and path.is_file())

    def snapshot_files(self) -> list[str]:
        """Relative posix paths of every regular file under snapshots/."""
        root = self.run_dir / "snapshots"
        if not root.is_dir():
            return []
        found: list[str] = []
        try:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                try:
                    rel = path.relative_to(self.run_dir).as_posix()
                except ValueError:  # pragma: no cover - rglob is inside root
                    continue
                safe = _safe_rel(rel)
                if safe is not None:
                    found.append(safe.as_posix())
        except OSError:
            return []
        return sorted(set(found))


class _DictView:
    """In-memory view over zip entries (path -> bytes)."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self._files: dict[str, bytes] = {}
        for name, data in files.items():
            safe = _safe_rel(name)
            if safe is not None:
                self._files[safe.as_posix()] = data

    def read(self, rel: str) -> bytes | None:
        safe = _safe_rel(rel)
        return self._files.get(safe.as_posix()) if safe else None

    def exists(self, rel: str) -> bool:
        safe = _safe_rel(rel)
        return bool(safe and safe.as_posix() in self._files)

    def snapshot_files(self) -> list[str]:
        return sorted(name for name in self._files if name.startswith("snapshots/"))


# ---------------------------------------------------------------------------
# pack_root
# ---------------------------------------------------------------------------


def _snapshots_payload(view: _RunView | _DictView,
                       rows: list[dict[str, Any]]) -> dict[str, str | None]:
    """sid -> sha256 of the snapshot *bytes on disk* (null when unavailable).

    Hashing the actual bytes (not the ledger's recorded string) is what makes
    an anchored pack resistant to "rewrite snapshot + ledger + manifest
    together": even a fully self-consistent rewrite changes the bytes, so the
    recomputed root changes and no longer matches the externally recorded one.
    """
    snapshots: dict[str, str | None] = {}
    for row in rows:
        sid = str(row.get("source_id") or "").strip()
        if not sid:
            continue
        rel, _error = _snapshot_rel(row)
        data = view.read(rel) if rel else None
        snapshots[sid] = util.sha256_bytes(data) if data is not None else None
    return snapshots


def _pack_root_payload_from_view(view: _RunView | _DictView) -> dict[str, Any]:
    """Build the canonical pack-root payload from a run folder or a pack.

    Deliberately tolerant of *missing* files (a null field, per the v1 spec) but
    not of *malformed* ones: a corrupt JSON can never be canonicalised, so the
    caller gets ``EvidenceError`` instead of a silently different root.
    """
    manifest = _parse_manifest(view.read("manifest.json"))
    sources = _parse_sources(view.read("sources.jsonl"))
    claims = view.read("claims/claims.verified.jsonl")
    if claims is None:
        claims = view.read("claims/claims.jsonl")
    audit = view.read("outputs/audit.json")
    conflicts = view.read("outputs/conflicts.json")
    payload: dict[str, Any] = {
        "schema": PACK_ROOT_SCHEMA,
        "snapshots": _snapshots_payload(view, sources),
        "sources_sha256": _recorded_sources_sha256(manifest),
        "claims_sha256": util.sha256_bytes(claims) if claims is not None else None,
        "audit_sha256": util.sha256_bytes(audit) if audit is not None else None,
        "conflicts_sha256": util.sha256_bytes(conflicts) if conflicts is not None else None,
    }
    return payload


def _root_for_view(view: _RunView | _DictView) -> str:
    payload = _pack_root_payload_from_view(view)
    return util.sha256_bytes(_canonical_bytes(payload))


def pack_root_payload(run_dir: str | Path) -> dict[str, Any]:
    """The canonical JSON object that ``pack_root`` hashes (for auditing/docs)."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise EvidenceError(f"run 目录不存在: {run_dir}")
    return _pack_root_payload_from_view(_RunView(run_dir))


def pack_root(run_dir: str | Path) -> str:
    """Stable ``sha256:<hex>`` over a run's canonical evidence content."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise EvidenceError(f"run 目录不存在: {run_dir}")
    return util.sha256_bytes(_canonical_bytes(pack_root_payload(run_dir)))


# ---------------------------------------------------------------------------
# export_pack
# ---------------------------------------------------------------------------


def _delivery_entries(run_dir: Path) -> dict[str, Path]:
    """Relative posix path -> absolute path for every deliverable file."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise EvidenceError(f"run 目录不存在: {run_dir}")
    entries: dict[str, Path] = {}
    for rel in (*TOP_FILES, *CLAIM_FILES, *OUTPUT_FILES):
        path = run_dir / rel
        if path.is_file():
            entries[rel] = path
    snapshots_root = run_dir / "snapshots"
    if snapshots_root.is_dir():
        try:
            candidates = sorted(snapshots_root.rglob("*"))
        except OSError as exc:
            raise EvidenceError(f"无法读取 snapshots/: {exc}") from exc
        for path in candidates:
            if not path.is_file():
                continue
            try:
                raw_rel = path.relative_to(run_dir).as_posix()
            except ValueError:  # pragma: no cover - rglob stays inside run_dir
                continue
            safe = _safe_rel(raw_rel)
            if safe is not None:
                entries[safe.as_posix()] = path
    return entries


def _require_delivery(entries: dict[str, Path]) -> None:
    missing: list[str] = []
    if "manifest.json" not in entries:
        missing.append("manifest.json")
    if "sources.jsonl" not in entries:
        missing.append("sources.jsonl")
    if not any(rel in entries for rel in CLAIM_FILES):
        missing.append("claims/claims.jsonl 或 claims/claims.verified.jsonl")
    if "outputs/audit.json" not in entries:
        missing.append("outputs/audit.json")
    if missing:
        raise EvidenceError("证据包缺少必需文件: " + "、".join(missing))


def _write_zip(out_path: Path, entries: dict[str, bytes]) -> None:
    """Write a deterministic zip (sorted names, fixed date, fixed compression)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp = out_path.with_name(f".{out_path.name}.tmp-{os.getpid()}")
    try:
        with zipfile.ZipFile(
            temp, "w", compression=zipfile.ZIP_DEFLATED,
            compresslevel=ZIP_COMPRESS_LEVEL,
        ) as archive:
            for name in sorted(entries):
                info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 0  # MS-DOS: platform-independent header
                info.external_attr = 0o644 << 16
                archive.writestr(info, entries[name])
        os.replace(temp, out_path)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def export_pack(run_dir: str | Path, out_zip: str | Path) -> dict[str, Any]:
    """Export the deliverable subset of ``run_dir`` to a deterministic zip.

    Returns ``{"zip", "zip_sha256", "pack_root", "files", "bytes"}``.  Same run
    + same destination content state => byte-identical zip.
    """
    run_dir = Path(run_dir)
    out_path = Path(out_zip)
    entries = _delivery_entries(run_dir)
    _require_delivery(entries)
    contents: dict[str, bytes] = {}
    for rel, path in entries.items():
        try:
            contents[rel] = path.read_bytes()
        except OSError as exc:
            raise EvidenceError(f"无法读取 {rel}: {exc}") from exc

    file_rows = [
        {"path": rel, "sha256": util.sha256_bytes(data), "size": len(data)}
        for rel, data in sorted(contents.items())
    ]
    root = _root_for_view(_DictView(contents))
    pack = {
        "schema": PACK_SCHEMA,
        "files": file_rows,
        "pack_root": root,
        "created_by": CREATED_BY,
    }
    # Deterministic PACK.json bytes: sorted keys, stable indentation; no
    # timestamp and no absolute path may enter the pack.
    pack_bytes = (json.dumps(pack, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")

    archive_entries = dict(contents)
    archive_entries[PACK_ENTRY] = pack_bytes
    _write_zip(out_path, archive_entries)
    try:
        zip_bytes = out_path.read_bytes()
    except OSError as exc:  # pragma: no cover - writing just succeeded
        raise EvidenceError(f"无法读取导出的 zip: {exc}") from exc
    return {
        "zip": str(out_path),
        "zip_sha256": util.sha256_bytes(zip_bytes),
        "pack_root": root,
        "files": len(file_rows),
        "bytes": sum(int(row["size"]) for row in file_rows),
    }


# ---------------------------------------------------------------------------
# verify_pack
# ---------------------------------------------------------------------------


def _check_manifest(view: _RunView | _DictView,
                     checks: dict[str, Any],
                     errors: list[str]) -> dict[str, Any] | None:
    manifest_raw = view.read("manifest.json")
    manifest: dict[str, Any] | None = None
    if manifest_raw is None:
        checks["manifest"] = False
        errors.append("manifest-missing: manifest.json")
    else:
        try:
            manifest = _parse_manifest(manifest_raw)
            checks["manifest"] = True
        except EvidenceError as exc:
            checks["manifest"] = False
            errors.append(str(exc))
    return manifest


def _check_sources(view: _RunView | _DictView, checks: dict[str, Any],
                   errors: list[str]) -> tuple[list[dict[str, Any]] | None, bytes | None]:
    sources_raw = view.read("sources.jsonl")
    sources: list[dict[str, Any]] | None = None
    if sources_raw is None:
        checks["sources"] = False
        errors.append("sources-missing: sources.jsonl")
    else:
        try:
            sources = _parse_sources(sources_raw)
            checks["sources"] = True
            if not sources:
                checks["sources"] = False
                errors.append("sources-empty: sources.jsonl 没有任何来源行")
        except EvidenceError as exc:
            checks["sources"] = False
            errors.append(str(exc))
    return sources, sources_raw


def _check_claim_ledger(view: _RunView | _DictView, checks: dict[str, Any],
                        errors: list[str]) -> str | None:
    """Claim ledger: claims.verified.jsonl is the canonical one when present."""
    present_claims = [rel for rel in CLAIM_FILES if view.exists(rel)]
    canonical_claims = (
        "claims/claims.verified.jsonl" if "claims/claims.verified.jsonl" in present_claims
        else ("claims/claims.jsonl" if present_claims else None)
    )
    checks["claims"] = canonical_claims or False
    if not present_claims:
        errors.append("claims-missing: claims/claims.jsonl 与 claims/claims.verified.jsonl 都不存在")
    else:
        for rel in present_claims:
            data = view.read(rel)
            try:
                rows = _parse_jsonl_bytes(data or b"", rel)
            except EvidenceError as exc:
                checks["claims"] = False
                errors.append(str(exc))
                continue
            if rel == canonical_claims and not rows:
                checks["claims"] = False
                errors.append(f"claims-empty:{rel}: 账本没有任何 claim")
    return canonical_claims


def _check_outputs(view: _RunView | _DictView, checks: dict[str, Any],
                   errors: list[str]) -> None:
    audit_raw = view.read("outputs/audit.json")
    if audit_raw is None:
        checks["audit"] = False
        errors.append("audit-missing: outputs/audit.json")
    else:
        try:
            _parse_json_bytes(audit_raw, "outputs/audit.json")
            checks["audit"] = True
        except EvidenceError as exc:
            checks["audit"] = False
            errors.append(str(exc))

    conflicts_raw = view.read("outputs/conflicts.json")
    if conflicts_raw is None:
        checks["conflicts"] = "absent"
    else:
        try:
            _parse_json_bytes(conflicts_raw, "outputs/conflicts.json")
            checks["conflicts"] = True
        except EvidenceError as exc:
            checks["conflicts"] = False
            errors.append(str(exc))


def _check_snapshot_hashes(view: _RunView | _DictView,
                           sources: list[dict[str, Any]] | None,
                           checks: dict[str, Any],
                           errors: list[str]) -> set[str]:
    """Snapshot bytes vs the ledger's recorded content_hash (the run's own chain)."""
    checks["snapshots"] = {}
    checks["orphan_snapshots"] = True
    referenced: set[str] = set()
    if sources is None:
        return referenced
    seen_ids: set[str] = set()
    for number, row in enumerate(sources, 1):
        sid = str(row.get("source_id") or "").strip()
        if not sid:
            errors.append(f"source-missing-id: sources.jsonl 第 {number} 行没有 source_id")
            continue
        if sid in seen_ids:
            errors.append(f"source-duplicate-id: {sid}")
        seen_ids.add(sid)
        rel, rel_error = _snapshot_rel(row)
        if rel_error is not None:
            checks["snapshots"][sid] = False
            errors.append(f"snapshot-path:{sid}: {rel_error}")
            continue
        referenced.add(rel.casefold())
        data = view.read(rel)
        recorded = str(row.get("content_hash") or "").strip()
        if data is None:
            checks["snapshots"][sid] = False
            errors.append(f"snapshot-missing:{sid}: {rel}")
            continue
        actual = util.sha256_bytes(data)
        if not recorded or recorded == _ZERO_HASH:
            checks["snapshots"][sid] = False
            errors.append(f"snapshot-hash-missing:{sid}: sources.jsonl 未记录 content_hash")
        elif recorded != actual:
            checks["snapshots"][sid] = False
            errors.append(
                f"snapshot-hash-mismatch:{sid}: recorded={recorded} actual={actual} file={rel}"
            )
        else:
            checks["snapshots"][sid] = True
    return referenced


def _check_orphan_snapshots(view: _RunView | _DictView, referenced: set[str],
                            checks: dict[str, Any], errors: list[str]) -> None:
    """Unreferenced snapshot files: a deleted ledger row must not look valid."""
    try:
        present_snapshots = view.snapshot_files()
    except OSError:  # pragma: no cover - defensive
        present_snapshots = []
    orphans = [rel for rel in present_snapshots if rel.casefold() not in referenced]
    if orphans:
        checks["orphan_snapshots"] = False
        for rel in orphans:
            errors.append(f"snapshot-unreferenced:{rel}: sources.jsonl 没有对应行")


def _check_ledger_anchor(manifest: dict[str, Any] | None, sources_raw: bytes | None,
                         checks: dict[str, Any], errors: list[str]) -> None:
    """The ledger file vs the manifest's fetch-time hash root."""
    checks["sources_sha256"] = "not-recorded"
    if manifest is None or sources_raw is None:
        return
    recorded_sources = _recorded_sources_sha256(manifest)
    if recorded_sources is None:
        checks["sources_sha256"] = "not-recorded"
        return
    actual_sources = util.sha256_bytes(sources_raw)
    if actual_sources == recorded_sources:
        checks["sources_sha256"] = True
    else:
        checks["sources_sha256"] = False
        errors.append(
            f"sources-sha256-mismatch: manifest={recorded_sources} actual={actual_sources}"
        )


def _check_manifest_anchor(manifest: dict[str, Any] | None,
                           sources: list[dict[str, Any]] | None,
                           checks: dict[str, Any], errors: list[str]) -> None:
    """The manifest's per-source snapshot anchor vs the ledger's content_hash."""
    checks["manifest_snapshots"] = "not-recorded"
    if manifest is None or sources is None:
        return
    anchored = manifest.get("snapshot_hashes")
    if not isinstance(anchored, dict) or not anchored:
        return
    checks["manifest_snapshots"] = True
    ledger_ids: set[str] = set()
    for row in sources:
        sid = str(row.get("source_id") or "").strip()
        if not sid:
            continue
        ledger_ids.add(sid)
        recorded = str(row.get("content_hash") or "").strip()
        if sid not in anchored:
            checks["manifest_snapshots"] = False
            errors.append(f"manifest-snapshot-anchor-missing:{sid}")
        elif str(anchored[sid]) != recorded:
            checks["manifest_snapshots"] = False
            errors.append(
                f"manifest-snapshot-anchor-mismatch:{sid}: "
                f"manifest={anchored[sid]} ledger={recorded}"
            )
    # A source that the manifest anchored but the ledger no longer mentions is a
    # deleted ledger row (the snapshot file stays behind).
    for sid in anchored:
        if str(sid) not in ledger_ids:
            checks["manifest_snapshots"] = False
            errors.append(
                f"manifest-source-not-in-ledger:{sid}: "
                "manifest.snapshot_hashes 有但 sources.jsonl 里没有"
            )


def _check_pack_root(view: _RunView | _DictView, checks: dict[str, Any],
                     errors: list[str]) -> str | None:
    root: str | None = None
    try:
        root = _root_for_view(view)
        checks["pack_root"] = True
    except EvidenceError as exc:
        checks["pack_root"] = False
        message = f"pack-root-uncomputable: {exc}"
        if message not in errors:
            errors.append(message)
    return root


def _check_contents(view: _RunView | _DictView) -> tuple[dict[str, Any], list[str], str | None]:
    """Internal consistency checks shared by run-dir and zip verification."""
    checks: dict[str, Any] = {}
    errors: list[str] = []
    manifest = _check_manifest(view, checks, errors)
    sources, sources_raw = _check_sources(view, checks, errors)
    _check_claim_ledger(view, checks, errors)
    _check_outputs(view, checks, errors)
    referenced = _check_snapshot_hashes(view, sources, checks, errors)
    _check_orphan_snapshots(view, referenced, checks, errors)
    _check_ledger_anchor(manifest, sources_raw, checks, errors)
    _check_manifest_anchor(manifest, sources, checks, errors)
    root = _check_pack_root(view, checks, errors)
    return checks, errors, root


def _result(kind: str, root: str | None, expect_root: Any,
            checks: dict[str, Any], errors: list[str],
            extra: dict[str, Any] | None = None) -> dict[str, Any]:
    expected = _normalize_root(expect_root)
    anchor_ok: bool | None = None
    if expected is not None:
        anchor_ok = root is not None and root == expected
        if not anchor_ok:
            errors.append(
                f"anchor-mismatch: expected={expected} recomputed={root or '(uncomputable)'}"
            )
    result: dict[str, Any] = {
        "ok": not errors,
        "kind": kind,
        "root": root,
        "expected_root": expected,
        "checks": checks,
        "errors": errors,
        "anchor_ok": anchor_ok,
    }
    if extra:
        result.update(extra)
    return result


def _verify_run(run_dir: Path, expect_root: Any) -> dict[str, Any]:
    view = _RunView(run_dir)
    looks_like_pack = (
        view.exists("manifest.json")
        or view.exists("sources.jsonl")
        or view.exists("claims/claims.jsonl")
        or view.exists("claims/claims.verified.jsonl")
        or view.exists("outputs/audit.json")
        or (run_dir / "snapshots").is_dir()
    )
    if not looks_like_pack:
        raise EvidenceError(f"目录不像 VeriResearch 证据包（无 manifest/sources/claims/snapshots）: {run_dir}")
    checks, errors, root = _check_contents(view)
    return _result("run", root, expect_root, checks, errors)


def _scan_zip(zip_path: Path) -> tuple[dict[str, bytes], list[str]]:
    """Read a zip into memory and report structural problems (duplicates, dirs)."""
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise EvidenceError(f"无法读取 zip: {exc}") from exc
    entries: dict[str, bytes] = {}
    problems: list[str] = []
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_PACK_ENTRIES:
            raise EvidenceError(f"zip 条目过多（>{MAX_PACK_ENTRIES}）")
        total = sum(max(int(info.file_size), 0) for info in infos)
        if total > MAX_PACK_BYTES:
            raise EvidenceError(f"zip 解压后过大（>{MAX_PACK_BYTES} 字节）")
        for info in infos:
            name = info.filename
            if name.endswith("/"):
                problems.append(f"pack-entry-unexpected:{name}")
                continue
            safe = _safe_rel(name)
            if safe is None:
                problems.append(f"pack-entry-invalid:{name}")
                continue
            key = safe.as_posix()
            if key in entries:
                problems.append(f"pack-entry-duplicate:{key}")
                continue
            try:
                entries[key] = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                raise EvidenceError(f"无法读取 zip 条目 {name}: {exc}") from exc
    return entries, problems


def _verify_zip(zip_path: Path, expect_root: Any) -> dict[str, Any]:
    contents, structural = _scan_zip(zip_path)
    checks: dict[str, Any] = {}
    errors: list[str] = list(structural)
    checks["pack_entries"] = not structural

    pack_raw = contents.pop(PACK_ENTRY, None)
    pack: dict[str, Any] | None = None
    file_rows: list[tuple[str, str, int]] = []
    recorded_root: str | None = None
    if pack_raw is None:
        checks["pack_json"] = False
        errors.append("pack-json-missing: 包内没有 PACK.json（无法校验逐文件哈希）")
    else:
        try:
            parsed = _parse_json_bytes(pack_raw, PACK_ENTRY)
            if not isinstance(parsed, dict):
                raise EvidenceError("PACK.json 不是 JSON 对象")
            if parsed.get("schema") != PACK_SCHEMA:
                raise EvidenceError(
                    f"PACK.json schema 不符: {parsed.get('schema')!r}（期望 {PACK_SCHEMA}）"
                )
            rows = parsed.get("files")
            if not isinstance(rows, list):
                raise EvidenceError("PACK.json 的 files 不是数组")
            for index, row in enumerate(rows, 1):
                if not isinstance(row, dict):
                    raise EvidenceError(f"PACK.json files[{index}] 不是对象")
                rel = _safe_rel(row.get("path"))
                if rel is None or rel.as_posix() == PACK_ENTRY:
                    raise EvidenceError(f"PACK.json files[{index}] 路径不合法")
                sha = row.get("sha256")
                size = row.get("size")
                if not isinstance(sha, str) or not isinstance(size, int):
                    raise EvidenceError(f"PACK.json files[{index}] 缺少 sha256/size")
                file_rows.append((rel.as_posix(), sha, size))
            raw_root = parsed.get("pack_root")
            recorded_root = raw_root if isinstance(raw_root, str) and raw_root.strip() else None
            pack = parsed
            checks["pack_json"] = True
        except EvidenceError as exc:
            checks["pack_json"] = False
            errors.append(str(exc))

    if checks.get("pack_json"):
        expected_paths = [rel for rel, _sha, _size in file_rows]
        if len(set(expected_paths)) != len(expected_paths):
            checks["pack_json"] = False
            errors.append("pack-json-duplicate-path: PACK.json files 里有重复路径")
        expected_set = set(expected_paths) | {PACK_ENTRY}
        actual_set = set(contents) | ({PACK_ENTRY} if pack_raw is not None else set())
        missing = sorted(expected_set - actual_set)
        extra = sorted(actual_set - expected_set)
        checks["pack_entries"] = checks["pack_entries"] and not missing and not extra
        for name in missing:
            errors.append(f"pack-entry-missing:{name}: PACK.json 记录了但 zip 里没有")
        for name in extra:
            errors.append(f"pack-entry-unexpected:{name}: zip 里有但 PACK.json 没记录")

        hashes_ok = True
        for rel, sha, size in file_rows:
            data = contents.get(rel)
            if data is None:
                hashes_ok = False
                continue  # already reported as pack-entry-missing
            if len(data) != size:
                hashes_ok = False
                errors.append(f"pack-size-mismatch:{rel}: recorded={size} actual={len(data)}")
            actual = util.sha256_bytes(data)
            if actual != sha:
                hashes_ok = False
                errors.append(f"pack-file-hash-mismatch:{rel}: recorded={sha} actual={actual}")
        checks["pack_file_hashes"] = hashes_ok

    content_checks, content_errors, root = _check_contents(_DictView(contents))
    checks.update(content_checks)
    errors.extend(content_errors)

    if checks.get("pack_json"):
        if recorded_root is None:
            checks["pack_root_recorded"] = False
            errors.append("pack-root-recorded-missing: PACK.json 没有 pack_root")
        elif root is None:
            checks["pack_root_recorded"] = False
            errors.append("pack-root-uncomputable: 无法用包内内容重算 pack_root")
        elif recorded_root != root:
            checks["pack_root_recorded"] = False
            errors.append(f"pack-root-mismatch: PACK.json={recorded_root} recomputed={root}")
        else:
            checks["pack_root_recorded"] = True

    try:
        zip_sha256 = util.sha256_bytes(Path(zip_path).read_bytes())
    except OSError:  # pragma: no cover - the file was just read
        zip_sha256 = None
    return _result("zip", root, expect_root, checks, errors, {"zip_sha256": zip_sha256})


def verify_pack(target: str | Path, expect_root: str | None = None) -> dict[str, Any]:
    """Verify an evidence pack (zip) or a run folder, offline.

    Returns ``{"ok", "kind", "root", "expected_root", "checks", "errors",
    "anchor_ok"}`` (plus ``zip_sha256`` for zip targets).  ``anchor_ok`` is
    ``None`` unless ``expect_root`` was supplied: it is the external-anchor
    check (the root recorded outside the pack must equal the recomputed root).

    A target that cannot be read as a pack at all raises ``EvidenceError``
    (the CLI maps that to exit code 2); a readable but inconsistent pack returns
    ``ok=False`` (exit code 1).
    """
    path = Path(target)
    if path.is_dir():
        return _verify_run(path, expect_root)
    if path.is_file():
        return _verify_zip(path, expect_root)
    raise EvidenceError(f"verify 目标不存在: {path}")


# ---------------------------------------------------------------------------
# anchor_line
# ---------------------------------------------------------------------------


def anchor_line(target: str | Path) -> str:
    """One paste-ready anchor line (git commit / ticket / e-mail).

    The line carries the recomputed pack_root and, for a zip, the sha256 of the
    whole zip file.  It contains no absolute path and no timestamp, so it is
    safe to publish and stable for a given export.
    """
    path = Path(target)
    if path.is_dir():
        root = pack_root(path)
        files = len(_delivery_entries(path))
        return (
            f"VeriResearch evidence anchor: pack_root={root} files={files} "
            "(run dir; run `vr evidence export` for a byte-level zip anchor)"
        )
    if not path.is_file():
        raise EvidenceError(f"anchor 目标不存在: {path}")
    contents, _problems = _scan_zip(path)
    contents.pop(PACK_ENTRY, None)
    root = _root_for_view(_DictView(contents))
    zip_sha256 = util.sha256_bytes(path.read_bytes())
    return (
        f"VeriResearch evidence anchor: pack_root={root} zip_sha256={zip_sha256} "
        f"files={len(contents)}"
    )


# ---------------------------------------------------------------------------
# CLI: vr evidence root|export|verify|anchor
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vr evidence",
        description=(
            "证据包 v1：确定性导出、离线验包、包外锚。\n"
            "pack_root 覆盖规范化证据内容（快照实际哈希 + manifest.sources_sha256 + "
            "claims/audit/conflicts 哈希），不含时间戳与绝对路径。"
        ),
        epilog=(
            "包外锚协议：先 export，把输出的 pack_root 与 zip_sha256 记录到包外"
            "（git commit / 邮件 / 工单），之后用 verify --expect-root 校验拿到的包。\n"
            "退出码：0=通过 1=不一致 2=无法验证。详见 docs/evidence-pack-v1.md。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<子命令>")

    root_parser = sub.add_parser(
        "root", help="打印 run 的 pack_root（不导出、不写文件）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    root_parser.add_argument("--run", required=True, help="run 目录路径")

    export_parser = sub.add_parser(
        "export", help="把 run 导出为确定性 zip，并打印 zip_sha256 / pack_root",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    export_parser.add_argument("--run", required=True, help="run 目录路径")
    export_parser.add_argument("--out", required=True, help="输出 zip 路径")

    verify_parser = sub.add_parser(
        "verify", help="校验 zip 或 run 目录；--expect-root 做包外锚校验",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    verify_parser.add_argument("target", help="证据包 zip，或 run 目录")
    verify_parser.add_argument(
        "--expect-root", dest="expect_root", default=None, metavar="HASH",
        help="包外记录的 pack_root（sha256:<hex>，可省略 sha256: 前缀）",
    )

    anchor_parser = sub.add_parser(
        "anchor", help="打印一行可粘贴到 git commit / 邮件 / 工单的锚",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    anchor_parser.add_argument("target", help="证据包 zip，或 run 目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        util.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001 - stdio setup must never break evidence
        pass
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "root":
            print(pack_root(args.run))
            return 0
        if args.command == "export":
            print(json.dumps(export_pack(args.run, args.out), ensure_ascii=False, indent=2))
            return 0
        if args.command == "anchor":
            print(anchor_line(args.target))
            return 0
        if args.command == "verify":
            result = verify_pack(args.target, expect_root=args.expect_root)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1
    except EvidenceError as exc:
        print(f"[evidence] 无法验证: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"[evidence] 文件错误: {exc}", file=sys.stderr)
        return 2
    print(f"[evidence] 未知子命令: {args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
