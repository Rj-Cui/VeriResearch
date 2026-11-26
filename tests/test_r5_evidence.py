"""R5 evidence pack tests: pack_root, deterministic export, offline verify, anchor.

The format contract is in ``docs/evidence-pack-v1.md``; these tests pin down the
four guarantees the module exists for:

1. ``pack_root`` is a stable hash over canonical evidence content (no timestamp,
   no absolute path) and changes when the evidence changes.
2. ``export_pack`` is deterministic: same run => byte-identical zip, fixed zip
   metadata, PACK.json with per-file sha256.
3. ``verify_pack`` proves internal consistency (snapshot bytes vs ledger, ledger
   vs manifest anchors) and the optional external anchor (``--expect-root``).
4. A fully self-consistent rewrite of snapshot + ledger + manifest passes the
   internal chain but fails the external anchor — that is what the anchor is for.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import cli  # noqa: E402
import evidence  # noqa: E402
import util  # noqa: E402

SNAPSHOT_TEXT = "2024年A公司营收120亿元，高于B公司的100亿元。\n"
SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_run(root: Path, *, snapshots: dict[str, str] | None = None,
             sources_sha256: bool = True, snapshot_hashes: bool = True,
             manifest: bool = True, claims: bool = True, audit: bool = True,
             conflicts: bool = True) -> Path:
    """Build a minimal, fully anchored audited run under ``root/run``."""
    snapshots = snapshots if snapshots is not None else {"s1": SNAPSHOT_TEXT}
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True)
    (run_dir / "claims").mkdir()
    (run_dir / "outputs").mkdir()
    rows = []
    for sid, text in snapshots.items():
        rel = f"snapshots/{sid}.md"
        # Bytes, not write_text: on Windows text mode would turn "\n" into
        # "\r\n" and the fixture's recorded hash would not match the file.
        (run_dir / rel).write_bytes(text.encode("utf-8"))
        rows.append({
            "source_id": sid,
            "url": f"https://example.org/{sid}",
            "final_url": f"https://example.org/{sid}",
            "fetched_at": "2026-01-01T00:00:00+00:00",
            "status": 200,
            "content_hash": util.sha256_bytes(text.encode("utf-8")),
            "snapshot_path": rel,
            "title": f"demo {sid}",
            "published_at": "2025-01-01",
        })
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    if manifest:
        data: dict = {"schema": "veriresearch.run.v1", "run_id": "test", "slug": "test"}
        if snapshot_hashes:
            data["snapshot_hashes"] = {row["source_id"]: row["content_hash"] for row in rows}
        if sources_sha256:
            data["sources_sha256"] = util.sha256_bytes((run_dir / "sources.jsonl").read_bytes())
        util.write_json(run_dir / "manifest.json", data)
    if claims:
        row = {
            "claim_id": "c1", "text": "A公司2024年营收120亿元",
            "source_id": "s1", "quote": "A公司营收120亿元",
            "verdict": "pending", "claim_type": "fact",
        }
        util.write_jsonl(run_dir / "claims" / "claims.jsonl", [row])
        verified = dict(row, verdict="supported", evidence_level="V2")
        util.write_jsonl(run_dir / "claims" / "claims.verified.jsonl", [verified])
    if audit:
        util.write_json(run_dir / "outputs" / "audit.json", {
            "claims": 1, "sources": 1, "counts": {"supported": 1},
        })
        (run_dir / "outputs" / "audit.md").write_text("# audit\n", encoding="utf-8")
    if conflicts:
        util.write_json(run_dir / "outputs" / "conflicts.json", {"count": 0, "conflicts": []})
    return run_dir


def read_pack_json(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as archive:
        return json.loads(archive.read(evidence.PACK_ENTRY).decode("utf-8"))


def rebuild_zip(source: Path, target: Path, *, drop: tuple[str, ...] = (),
                replace: dict[str, bytes] | None = None,
                add: dict[str, bytes] | None = None) -> None:
    """Copy a zip with entries removed/replaced/added (for tamper tests)."""
    with zipfile.ZipFile(source) as archive:
        entries = {info.filename: archive.read(info) for info in archive.infolist()}
    for name in drop:
        entries.pop(name, None)
    if replace:
        entries.update(replace)
    if add:
        entries.update(add)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class EvidenceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make(self, **kwargs) -> Path:
        return make_run(self.root, **kwargs)

    def export(self, run_dir: Path, name: str = "pack.zip") -> dict:
        return evidence.export_pack(run_dir, self.root / name)


# ---------------------------------------------------------------------------
# pack_root
# ---------------------------------------------------------------------------


class PackRootTests(EvidenceTestCase):
    def test_root_is_sha256_hex(self) -> None:
        root = evidence.pack_root(self.make())
        self.assertRegex(root, SHA256_RE)

    def test_root_is_stable_for_unchanged_run(self) -> None:
        run_dir = self.make()
        self.assertEqual(evidence.pack_root(run_dir), evidence.pack_root(run_dir))

    def test_payload_has_only_canonical_keys(self) -> None:
        run_dir = self.make()
        payload = evidence.pack_root_payload(run_dir)
        self.assertEqual(
            set(payload),
            {"schema", "snapshots", "sources_sha256", "claims_sha256",
             "audit_sha256", "conflicts_sha256"},
        )
        self.assertEqual(payload["schema"], "veriresearch.pack-root.v1")
        self.assertRegex(payload["sources_sha256"], SHA256_RE)
        self.assertRegex(payload["claims_sha256"], SHA256_RE)
        self.assertRegex(payload["audit_sha256"], SHA256_RE)
        self.assertRegex(payload["conflicts_sha256"], SHA256_RE)

    def test_payload_contains_no_timestamp_or_absolute_path(self) -> None:
        run_dir = self.make()
        payload = evidence.pack_root_payload(run_dir)
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.assertNotIn(str(run_dir), serialized)
        self.assertNotIn(str(self.root), serialized)
        for marker in ("created_at", "fetched_at", "audited_at", "now_iso"):
            self.assertNotIn(marker, serialized)

    def test_snapshots_use_actual_bytes_not_ledger_string(self) -> None:
        run_dir = self.make()
        (run_dir / "snapshots" / "s1.md").write_bytes(b"rewritten evidence\n")
        payload = evidence.pack_root_payload(run_dir)
        actual = util.sha256_bytes(b"rewritten evidence\n")
        self.assertEqual(payload["snapshots"]["s1"], actual)
        self.assertNotEqual(
            payload["snapshots"]["s1"],
            util.sha256_bytes(SNAPSHOT_TEXT.encode("utf-8")),
        )

    def test_changing_claims_changes_root(self) -> None:
        run_dir = self.make()
        before = evidence.pack_root(run_dir)
        util.write_jsonl(
            run_dir / "claims" / "claims.verified.jsonl",
            [{"claim_id": "c1", "verdict": "contradicted"}],
        )
        self.assertNotEqual(before, evidence.pack_root(run_dir))

    def test_changing_snapshot_changes_root(self) -> None:
        run_dir = self.make()
        before = evidence.pack_root(run_dir)
        with open(run_dir / "snapshots" / "s1.md", "ab") as handle:
            handle.write(b"forged paragraph\n")
        self.assertNotEqual(before, evidence.pack_root(run_dir))

    def test_changing_audit_changes_root(self) -> None:
        run_dir = self.make()
        before = evidence.pack_root(run_dir)
        util.write_json(run_dir / "outputs" / "audit.json", {"claims": 999})
        self.assertNotEqual(before, evidence.pack_root(run_dir))

    def test_missing_optional_files_become_null(self) -> None:
        run_dir = self.root / "bare"
        (run_dir / "snapshots").mkdir(parents=True)
        (run_dir / "snapshots" / "s1.md").write_text(SNAPSHOT_TEXT, encoding="utf-8")
        util.write_jsonl(run_dir / "sources.jsonl", [{
            "source_id": "s1", "content_hash": util.sha256_bytes(SNAPSHOT_TEXT.encode("utf-8")),
            "snapshot_path": "snapshots/s1.md",
        }])
        payload = evidence.pack_root_payload(run_dir)
        self.assertIsNone(payload["sources_sha256"])
        self.assertIsNone(payload["claims_sha256"])
        self.assertIsNone(payload["audit_sha256"])
        self.assertIsNone(payload["conflicts_sha256"])
        self.assertRegex(evidence.pack_root(run_dir), SHA256_RE)

    def test_missing_manifest_keeps_sources_sha_null(self) -> None:
        run_dir = self.make(manifest=False)
        payload = evidence.pack_root_payload(run_dir)
        self.assertIsNone(payload["sources_sha256"])

    def test_manifest_sources_sha_is_used(self) -> None:
        run_dir = self.make()
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        payload = evidence.pack_root_payload(run_dir)
        self.assertEqual(payload["sources_sha256"], manifest["sources_sha256"])

    def test_invalid_manifest_raises(self) -> None:
        run_dir = self.make()
        (run_dir / "manifest.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(evidence.EvidenceError):
            evidence.pack_root(run_dir)

    def test_missing_run_dir_raises(self) -> None:
        with self.assertRaises(evidence.EvidenceError):
            evidence.pack_root(self.root / "nope")


# ---------------------------------------------------------------------------
# export_pack
# ---------------------------------------------------------------------------


class ExportTests(EvidenceTestCase):
    def test_summary_shape(self) -> None:
        run_dir = self.make()
        result = self.export(run_dir)
        self.assertTrue((self.root / "pack.zip").is_file())
        self.assertEqual(set(result), {"zip", "zip_sha256", "pack_root", "files", "bytes"})
        self.assertEqual(result["pack_root"], evidence.pack_root(run_dir))
        self.assertRegex(result["zip_sha256"], SHA256_RE)
        self.assertRegex(result["pack_root"], SHA256_RE)
        self.assertGreater(result["files"], 0)
        self.assertGreater(result["bytes"], 0)

    def test_zip_contains_deliverable_subset_only(self) -> None:
        run_dir = self.make()
        (run_dir / "report.md").write_text("local only\n", encoding="utf-8")
        (run_dir / "self-check").mkdir()
        (run_dir / "self-check" / "x.json").write_text("{}", encoding="utf-8")
        result = self.export(run_dir)
        with zipfile.ZipFile(result["zip"]) as archive:
            names = set(archive.namelist())
        expected = {
            "PACK.json", "manifest.json", "sources.jsonl",
            "snapshots/s1.md",
            "claims/claims.jsonl", "claims/claims.verified.jsonl",
            "outputs/audit.md", "outputs/audit.json", "outputs/conflicts.json",
        }
        self.assertEqual(names, expected)
        self.assertEqual(result["files"], len(expected) - 1)

    def test_pack_json_lists_every_payload_file(self) -> None:
        run_dir = self.make()
        result = self.export(run_dir)
        pack = read_pack_json(Path(result["zip"]))
        self.assertEqual(pack["schema"], "veriresearch.evidence-pack.v1")
        # Version moves with the release; assert the shape, not a frozen number.
        self.assertRegex(pack["created_by"], r"^veriresearch \d+\.\d+\.\d+$")
        self.assertEqual(pack["pack_root"], result["pack_root"])
        self.assertEqual(set(pack), {"schema", "files", "pack_root", "created_by"})
        with zipfile.ZipFile(result["zip"]) as archive:
            for row in pack["files"]:
                data = archive.read(row["path"])
                self.assertEqual(row["sha256"], util.sha256_bytes(data))
                self.assertEqual(row["size"], len(data))
        paths = [item["path"] for item in pack["files"]]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(len(paths), result["files"])

    def test_pack_json_has_no_timestamp_or_absolute_path(self) -> None:
        result = self.export(self.make())
        with zipfile.ZipFile(result["zip"]) as archive:
            text = archive.read(evidence.PACK_ENTRY).decode("utf-8")
        self.assertNotIn(str(self.root), text)
        self.assertNotIn(str(self.root).replace("\\", "/"), text)
        for marker in ("created_at", "generated_at", "exported_at", "timestamp"):
            self.assertNotIn(marker, text)

    def test_export_is_byte_deterministic(self) -> None:
        run_dir = self.make()
        first = evidence.export_pack(run_dir, self.root / "a.zip")
        second = evidence.export_pack(run_dir, self.root / "b.zip")
        self.assertEqual((self.root / "a.zip").read_bytes(), (self.root / "b.zip").read_bytes())
        self.assertEqual(first["zip_sha256"], second["zip_sha256"])
        self.assertEqual(first["pack_root"], second["pack_root"])

    def test_zip_metadata_is_fixed(self) -> None:
        result = self.export(self.make())
        with zipfile.ZipFile(result["zip"]) as archive:
            infos = archive.infolist()
        self.assertEqual([info.filename for info in infos], sorted(info.filename for info in infos))
        for info in infos:
            self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
            self.assertFalse(info.is_dir())
            self.assertNotIn("..", info.filename)
            self.assertNotIn("\\", info.filename)

    def test_zip_sha256_matches_exported_bytes(self) -> None:
        result = self.export(self.make())
        self.assertEqual(
            result["zip_sha256"],
            util.sha256_bytes(Path(result["zip"]).read_bytes()),
        )

    def test_export_makes_parent_directory(self) -> None:
        run_dir = self.make()
        target = self.root / "nested" / "dir" / "pack.zip"
        result = evidence.export_pack(run_dir, target)
        self.assertTrue(target.is_file())
        self.assertEqual(result["zip"], str(target))

    def test_missing_required_file_raises(self) -> None:
        with self.assertRaises(evidence.EvidenceError):
            evidence.export_pack(self.make(audit=False), self.root / "pack.zip")
        with self.assertRaises(evidence.EvidenceError):
            evidence.export_pack(self.root / "missing-run", self.root / "pack.zip")


# ---------------------------------------------------------------------------
# verify_pack
# ---------------------------------------------------------------------------


class VerifyRunTests(EvidenceTestCase):
    def test_run_ok(self) -> None:
        result = evidence.verify_pack(self.make())
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["kind"], "run")
        self.assertRegex(result["root"], SHA256_RE)
        self.assertIsNone(result["anchor_ok"])
        self.assertEqual(result["errors"], [])
        self.assertIs(result["checks"]["sources_sha256"], True)
        self.assertIs(result["checks"]["manifest_snapshots"], True)

    def test_run_with_external_anchor_ok(self) -> None:
        run_dir = self.make()
        root = evidence.pack_root(run_dir)
        result = evidence.verify_pack(run_dir, expect_root=root)
        self.assertTrue(result["ok"], result["errors"])
        self.assertIs(result["anchor_ok"], True)

    def test_anchor_accepts_unprefixed_and_uppercase_hash(self) -> None:
        run_dir = self.make()
        root = evidence.pack_root(run_dir)
        bare = root.split(":", 1)[1]
        for expected in (bare, "sha256:" + bare.upper(), " " + root + " "):
            result = evidence.verify_pack(run_dir, expect_root=expected)
            self.assertTrue(result["ok"], (expected, result["errors"]))
            self.assertIs(result["anchor_ok"], True)

    def test_anchor_mismatch_fails(self) -> None:
        run_dir = self.make()
        result = evidence.verify_pack(run_dir, expect_root="sha256:" + "0" * 64)
        self.assertFalse(result["ok"])
        self.assertIs(result["anchor_ok"], False)
        self.assertTrue(any("anchor-mismatch" in error for error in result["errors"]))

    def test_legacy_run_without_manifest_anchors_passes_but_reports_not_recorded(self) -> None:
        run_dir = self.make(sources_sha256=False, snapshot_hashes=False)
        result = evidence.verify_pack(run_dir)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["checks"]["sources_sha256"], "not-recorded")
        self.assertEqual(result["checks"]["manifest_snapshots"], "not-recorded")

    def test_snapshot_tamper_is_reported_with_hash_and_file(self) -> None:
        run_dir = self.make()
        (run_dir / "snapshots" / "s1.md").write_bytes(b"tampered\n")
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["snapshots"]["s1"], False)
        joined = "\n".join(result["errors"])
        self.assertIn("snapshot-hash-mismatch:s1", joined)
        self.assertIn("snapshots/s1.md", joined)

    def test_claims_tamper_changes_root_and_breaks_anchor(self) -> None:
        run_dir = self.make()
        old_root = evidence.pack_root(run_dir)
        with open(run_dir / "claims" / "claims.verified.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"claim_id": "c2", "verdict": "supported"}) + "\n")
        self.assertNotEqual(old_root, evidence.pack_root(run_dir))
        result = evidence.verify_pack(run_dir, expect_root=old_root)
        self.assertFalse(result["ok"])
        self.assertIs(result["anchor_ok"], False)

    def test_deleted_sources_line_fails(self) -> None:
        run_dir = self.make(snapshots={"s1": SNAPSHOT_TEXT, "s2": "第二份快照。\n"})
        self.assertTrue(evidence.verify_pack(run_dir)["ok"])
        lines = (run_dir / "sources.jsonl").read_bytes().splitlines(True)
        (run_dir / "sources.jsonl").write_bytes(b"".join(lines[1:]))
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        joined = "\n".join(result["errors"])
        self.assertIn("sources-sha256-mismatch", joined)
        self.assertIn("manifest-source-not-in-ledger:s1", joined)
        self.assertIn("snapshot-unreferenced:snapshots/s1.md", joined)

    def test_unreferenced_snapshot_fails(self) -> None:
        run_dir = self.make()
        (run_dir / "snapshots" / "extra.md").write_text("not in the ledger\n", encoding="utf-8")
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["orphan_snapshots"], False)
        self.assertTrue(any("snapshot-unreferenced:snapshots/extra.md" in e for e in result["errors"]))

    def test_missing_snapshot_file_fails(self) -> None:
        run_dir = self.make()
        (run_dir / "snapshots" / "s1.md").unlink()
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("snapshot-missing:s1" in error for error in result["errors"]))

    def test_manifest_missing_is_reported(self) -> None:
        run_dir = self.make(manifest=False)
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("manifest-missing" in error for error in result["errors"]))

    def test_corrupt_manifest_is_reported_not_raised(self) -> None:
        run_dir = self.make()
        (run_dir / "manifest.json").write_text("{broken", encoding="utf-8")
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["root"])
        self.assertTrue(any("manifest.json 不是有效 JSON" in error for error in result["errors"]))

    def test_empty_sources_ledger_fails(self) -> None:
        run_dir = self.make()
        (run_dir / "sources.jsonl").write_bytes(b"")
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("sources-empty" in error for error in result["errors"]))

    def test_empty_canonical_claims_ledger_fails(self) -> None:
        run_dir = self.make()
        (run_dir / "claims" / "claims.verified.jsonl").write_bytes(b"")
        result = evidence.verify_pack(run_dir)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["claims"], False)
        self.assertTrue(any("claims-empty:claims/claims.verified.jsonl" in error
                            for error in result["errors"]))

    def test_missing_target_raises(self) -> None:
        with self.assertRaises(evidence.EvidenceError):
            evidence.verify_pack(self.root / "does-not-exist")

    def test_plain_directory_raises(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(evidence.EvidenceError):
            evidence.verify_pack(empty)

    def test_corrupt_zip_raises(self) -> None:
        broken = self.root / "broken.zip"
        broken.write_bytes(b"PK\x03\x04 not really a zip")
        with self.assertRaises(evidence.EvidenceError):
            evidence.verify_pack(broken)


class VerifyZipTests(EvidenceTestCase):
    def test_zip_ok_with_and_without_anchor(self) -> None:
        run_dir = self.make()
        exported = self.export(run_dir)
        result = evidence.verify_pack(exported["zip"])
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["kind"], "zip")
        self.assertEqual(result["root"], exported["pack_root"])
        self.assertEqual(result["zip_sha256"], exported["zip_sha256"])
        anchored = evidence.verify_pack(exported["zip"], expect_root=exported["pack_root"])
        self.assertTrue(anchored["ok"], anchored["errors"])
        self.assertIs(anchored["anchor_ok"], True)

    def test_zip_anchor_mismatch_fails(self) -> None:
        exported = self.export(self.make())
        result = evidence.verify_pack(exported["zip"], expect_root="sha256:" + "1" * 64)
        self.assertFalse(result["ok"])
        self.assertIs(result["anchor_ok"], False)

    def test_extra_zip_entry_fails(self) -> None:
        exported = self.export(self.make())
        tampered = self.root / "extra.zip"
        rebuild_zip(Path(exported["zip"]), tampered, add={"evil.txt": b"extra"})
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["pack_entries"], False)
        self.assertTrue(any("pack-entry-unexpected:evil.txt" in error for error in result["errors"]))

    def test_missing_zip_entry_fails(self) -> None:
        exported = self.export(self.make())
        tampered = self.root / "missing.zip"
        rebuild_zip(Path(exported["zip"]), tampered, drop=("snapshots/s1.md",))
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        joined = "\n".join(result["errors"])
        self.assertIn("pack-entry-missing:snapshots/s1.md", joined)
        self.assertIn("snapshot-missing:s1", joined)

    def test_zip_file_hash_tamper_fails(self) -> None:
        exported = self.export(self.make())
        tampered = self.root / "hash.zip"
        forged = json.dumps({"claim_id": "c1", "verdict": "supported"}).encode("utf-8") + b"\n"
        rebuild_zip(
            Path(exported["zip"]), tampered,
            replace={"claims/claims.verified.jsonl": forged},
        )
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        joined = "\n".join(result["errors"])
        self.assertIn("pack-file-hash-mismatch:claims/claims.verified.jsonl", joined)
        self.assertIn("pack-root-mismatch", joined)

    def test_pack_json_root_tamper_fails(self) -> None:
        exported = self.export(self.make())
        pack = read_pack_json(Path(exported["zip"]))
        pack["pack_root"] = "sha256:" + "2" * 64
        tampered = self.root / "root.zip"
        rebuild_zip(
            Path(exported["zip"]), tampered,
            replace={evidence.PACK_ENTRY: json.dumps(pack).encode("utf-8")},
        )
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["pack_root_recorded"], False)

    def test_zip_without_pack_json_fails_but_verifies_contents(self) -> None:
        exported = self.export(self.make())
        tampered = self.root / "nopack.zip"
        rebuild_zip(Path(exported["zip"]), tampered, drop=(evidence.PACK_ENTRY,))
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["pack_json"], False)
        self.assertIs(result["checks"]["snapshots"]["s1"], True)

    def test_pack_json_bad_schema_fails(self) -> None:
        exported = self.export(self.make())
        pack = read_pack_json(Path(exported["zip"]))
        pack["schema"] = "something.else.v9"
        tampered = self.root / "schema.zip"
        rebuild_zip(
            Path(exported["zip"]), tampered,
            replace={evidence.PACK_ENTRY: json.dumps(pack).encode("utf-8")},
        )
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        self.assertTrue(any("schema 不符" in error for error in result["errors"]))

    def test_deeply_nested_pack_json_is_rejected_not_crash(self) -> None:
        exported = self.export(self.make())
        bomb = (b"[" * 5000) + (b"]" * 5000)
        tampered = self.root / "nested.zip"
        rebuild_zip(
            Path(exported["zip"]), tampered,
            replace={evidence.PACK_ENTRY: bomb},
        )
        result = evidence.verify_pack(tampered)  # must not raise RecursionError
        self.assertFalse(result["ok"])
        self.assertIs(result["checks"]["pack_json"], False)
        self.assertTrue(any("JSON 嵌套过深" in error for error in result["errors"]))

    def test_zip_with_tampered_snapshot_fails(self) -> None:
        exported = self.export(self.make())
        tampered = self.root / "snap.zip"
        rebuild_zip(
            Path(exported["zip"]), tampered,
            replace={
                "snapshots/s1.md": "rewritten\n".encode("utf-8"),
                "sources.jsonl": b"",
            },
        )
        result = evidence.verify_pack(tampered)
        self.assertFalse(result["ok"])
        joined = "\n".join(result["errors"])
        self.assertIn("pack-file-hash-mismatch:snapshots/s1.md", joined)


class SelfConsistentRewriteTests(EvidenceTestCase):
    """The attack the external anchor exists for.

    Rewrite snapshot + ledger + manifest consistently: every *internal* check
    passes, so only the root recorded outside the pack can catch it.
    """

    def rewrite_everything(self, run_dir: Path) -> None:
        snapshot = run_dir / "snapshots" / "s1.md"
        snapshot.write_bytes((SNAPSHOT_TEXT + "伪造的补充段落。\n").encode("utf-8"))
        new_hash = util.sha256_bytes(snapshot.read_bytes())
        rows = util.read_jsonl(run_dir / "sources.jsonl")
        for row in rows:
            if row.get("source_id") == "s1":
                row["content_hash"] = new_hash
        util.write_jsonl(run_dir / "sources.jsonl", rows)
        manifest = util.read_json(run_dir / "manifest.json")
        manifest["snapshot_hashes"]["s1"] = new_hash
        manifest["sources_sha256"] = util.sha256_bytes((run_dir / "sources.jsonl").read_bytes())
        util.write_json(run_dir / "manifest.json", manifest)

    def test_internal_chain_passes_but_anchor_catches_the_rewrite(self) -> None:
        run_dir = self.make()
        external_anchor = evidence.pack_root(run_dir)
        self.rewrite_everything(run_dir)

        internal = evidence.verify_pack(run_dir)
        self.assertTrue(internal["ok"], internal["errors"])
        self.assertNotEqual(internal["root"], external_anchor)

        anchored = evidence.verify_pack(run_dir, expect_root=external_anchor)
        self.assertFalse(anchored["ok"])
        self.assertIs(anchored["anchor_ok"], False)

    def test_export_after_rewrite_keeps_new_root_but_fails_old_anchor(self) -> None:
        run_dir = self.make()
        old_root = evidence.pack_root(run_dir)
        self.rewrite_everything(run_dir)
        exported = evidence.export_pack(run_dir, self.root / "rewritten.zip")
        self.assertNotEqual(exported["pack_root"], old_root)
        self.assertTrue(evidence.verify_pack(exported["zip"])["ok"])
        old_anchor = evidence.verify_pack(exported["zip"], expect_root=old_root)
        self.assertFalse(old_anchor["ok"])
        self.assertIs(old_anchor["anchor_ok"], False)


# ---------------------------------------------------------------------------
# anchor_line
# ---------------------------------------------------------------------------


class AnchorLineTests(EvidenceTestCase):
    def test_run_anchor_line(self) -> None:
        run_dir = self.make()
        line = evidence.anchor_line(run_dir)
        self.assertEqual(line.count("\n"), 0)
        self.assertIn("VeriResearch evidence anchor", line)
        self.assertIn(evidence.pack_root(run_dir), line)
        self.assertIn("files=", line)
        self.assertNotIn(str(run_dir), line)

    def test_zip_anchor_line_carries_pack_root_and_zip_sha(self) -> None:
        exported = self.export(self.make())
        line = evidence.anchor_line(exported["zip"])
        self.assertEqual(line.count("\n"), 0)
        self.assertIn(exported["pack_root"], line)
        self.assertIn("zip_sha256=" + exported["zip_sha256"], line)
        self.assertIn("files=", line)
        self.assertNotIn(str(self.root), line)

    def test_anchor_line_is_stable(self) -> None:
        run_dir = self.make()
        self.assertEqual(evidence.anchor_line(run_dir), evidence.anchor_line(run_dir))

    def test_anchor_missing_target_raises(self) -> None:
        with self.assertRaises(evidence.EvidenceError):
            evidence.anchor_line(self.root / "missing.zip")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class CliTests(EvidenceTestCase):
    def test_help_lists_evidence(self) -> None:
        code, out, _err = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("evidence", out)
        self.assertIn("Evidence pack:", out)

    def test_evidence_help_lists_four_subcommands(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            with redirect_stdout(io.StringIO()) as out:
                evidence.main(["--help"])
        self.assertEqual(caught.exception.code, 0)
        text = out.getvalue()
        for command in ("root", "export", "verify", "anchor"):
            self.assertIn(command, text)

    def test_verify_help_mentions_expect_root(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            with redirect_stdout(io.StringIO()) as out:
                evidence.main(["verify", "--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("--expect-root", out.getvalue())

    def test_root_prints_pack_root(self) -> None:
        run_dir = self.make()
        code, out, err = run_cli(["evidence", "root", "--run", str(run_dir)])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), evidence.pack_root(run_dir))

    def test_export_verify_anchor_roundtrip(self) -> None:
        run_dir = self.make()
        zip_path = self.root / "cli-pack.zip"
        code, out, err = run_cli([
            "evidence", "export", "--run", str(run_dir), "--out", str(zip_path),
        ])
        self.assertEqual(code, 0, err)
        exported = json.loads(out)
        self.assertTrue(zip_path.is_file())

        code, out, err = run_cli(["evidence", "verify", str(zip_path)])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

        code, out, err = run_cli([
            "evidence", "verify", str(zip_path), "--expect-root", exported["pack_root"],
        ])
        self.assertEqual(code, 0, err)
        self.assertIs(json.loads(out)["anchor_ok"], True)

        code, out, err = run_cli(["evidence", "anchor", str(zip_path)])
        self.assertEqual(code, 0, err)
        self.assertIn(exported["pack_root"], out)
        self.assertIn(exported["zip_sha256"], out)

    def test_verify_tampered_returns_1(self) -> None:
        run_dir = self.make()
        (run_dir / "snapshots" / "s1.md").write_bytes(b"tampered\n")
        code, out, _err = run_cli(["evidence", "verify", str(run_dir)])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["ok"])

    def test_verify_missing_target_returns_2(self) -> None:
        code, _out, err = run_cli(["evidence", "verify", str(self.root / "nope.zip")])
        self.assertEqual(code, 2)
        self.assertIn("无法验证", err)

    def test_verify_anchor_mismatch_returns_1(self) -> None:
        run_dir = self.make()
        code, _out, _err = run_cli([
            "evidence", "verify", str(run_dir), "--expect-root", "sha256:" + "3" * 64,
        ])
        self.assertEqual(code, 1)

    def test_missing_required_argument_returns_2(self) -> None:
        code, _out, _err = run_cli(["evidence", "root"])
        self.assertEqual(code, 2)

    def test_unknown_subcommand_returns_2(self) -> None:
        code, _out, _err = run_cli(["evidence", "frobnicate"])
        self.assertEqual(code, 2)

    def test_dispatcher_does_not_swallow_evidence_errors(self) -> None:
        code, _out, err = run_cli(["evidence", "export", "--run", str(self.root / "missing"),
                                   "--out", str(self.root / "x.zip")])
        self.assertEqual(code, 2)
        self.assertIn("无法验证", err)


if __name__ == "__main__":
    unittest.main()
