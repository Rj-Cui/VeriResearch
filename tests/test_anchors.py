"""Hash-root anchoring: the manifest must detect a rewritten claim ledger."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify as verify_mod  # noqa: E402


def make_run(root: Path, text: str = "2024年公司营收达10亿元。") -> Path:
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True)
    (run_dir / "claims").mkdir(parents=True)
    (run_dir / "snapshots" / "s1.md").write_bytes(text.encode("utf-8"))
    content_hash = util.sha256_bytes(text.encode("utf-8"))
    util.write_jsonl(
        run_dir / "sources.jsonl",
        [
            {
                "source_id": "s1",
                "url": "https://example.org/a",
                "final_url": "https://example.org/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": content_hash,
                "snapshot_path": "snapshots/s1.md",
                "published_at": util.now_iso(),
            }
        ],
    )
    util.write_jsonl(
        run_dir / "claims" / "claims.jsonl",
        [
            {
                "claim_id": "c1",
                "text": "2024年公司营收达10亿元",
                "value": 10,
                "unit": "亿元",
                "period": "2024",
                "source_id": "s1",
                "quote": "2024年公司营收达10亿元。",
                "claim_type": "fact",
            }
        ],
    )
    return run_dir


class AnchorTests(unittest.TestCase):
    def test_anchored_manifest_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            text = (run_dir / "snapshots" / "s1.md").read_text(encoding="utf-8")
            util.write_json(
                run_dir / "manifest.json",
                {"snapshot_hashes": {"s1": util.sha256_bytes(text.encode("utf-8"))}},
            )
            summary = verify_mod.verify_all(run_dir, config_mod.load_defaults())
            self.assertEqual(summary["counts"].get("supported"), 1, summary)
            self.assertEqual(summary["manifest_anchors"]["anchored"], ["s1"])
            self.assertEqual(summary["manifest_anchors"]["mismatched"], [])
            claim = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")[0]
            self.assertTrue(claim["snapshot_hash_verified"])

    def test_ledger_rewritten_after_fetch_is_caught(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            # Attacker rewrites the snapshot AND the hash in sources.jsonl.
            forged = "2024年公司营收达99亿元。"
            (run_dir / "snapshots" / "s1.md").write_bytes(forged.encode("utf-8"))
            rows = util.read_jsonl(run_dir / "sources.jsonl")
            rows[0]["content_hash"] = util.sha256_bytes(forged.encode("utf-8"))
            util.write_jsonl(run_dir / "sources.jsonl", rows)
            # The manifest still carries the fetch-time hash.
            original = "2024年公司营收达10亿元。"
            util.write_json(
                run_dir / "manifest.json",
                {"snapshot_hashes": {"s1": util.sha256_bytes(original.encode("utf-8"))}},
            )
            summary = verify_mod.verify_all(run_dir, config_mod.load_defaults())
            self.assertEqual(summary["manifest_anchors"]["mismatched"], ["s1"])
            claim = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")[0]
            self.assertEqual(claim["verdict"], "not_found")
            self.assertIn("manifest anchor", str(claim.get("notes")))

    def test_old_run_without_anchors_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            util.write_json(run_dir / "manifest.json", {"status": "completed"})
            summary = verify_mod.verify_all(run_dir, config_mod.load_defaults())
            self.assertEqual(summary["counts"].get("supported"), 1, summary)
            self.assertEqual(summary["manifest_anchors"]["unanchored"], ["s1"])
            self.assertEqual(summary["manifest_anchors"]["mismatched"], [])

    def test_unlisted_source_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            util.write_json(
                run_dir / "manifest.json",
                {"snapshot_hashes": {"s9": "sha256:" + "a" * 64}},
            )
            summary = verify_mod.verify_all(run_dir, config_mod.load_defaults())
            self.assertEqual(summary["manifest_anchors"]["unanchored"], ["s1"])
            self.assertEqual(summary["manifest_anchors"]["mismatched"], [])


class DuplicateSourceTests(unittest.TestCase):
    def test_duplicate_content_is_not_independent_corroboration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp))
            # A second URL serves exactly the same bytes.
            rows = util.read_jsonl(run_dir / "sources.jsonl")
            duplicate = dict(rows[0])
            duplicate["source_id"] = "s2"
            duplicate["url"] = "https://mirror.example.org/a"
            duplicate["final_url"] = duplicate["url"]
            util.write_jsonl(run_dir / "sources.jsonl", rows + [duplicate])
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            second = dict(claims[0])
            second["claim_id"] = "c2"
            second["source_id"] = "s2"
            util.write_jsonl(run_dir / "claims" / "claims.jsonl", claims + [second])
            anchored = {
                str(row["source_id"]): str(row["content_hash"])
                for row in util.read_jsonl(run_dir / "sources.jsonl")
            }
            util.write_json(
                run_dir / "manifest.json",
                {"status": "completed", "snapshot_hashes": anchored},
            )
            summary = verify_mod.verify_all(run_dir, config_mod.load_defaults())
            self.assertEqual(summary["duplicate_sources"], {"s2": "s1"})
            verified = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")
            duplicated = next(row for row in verified if row["claim_id"] == "c2")
            self.assertEqual(duplicated["duplicate_of"], "s1")
            self.assertIn("not independent corroboration", duplicated["notes"])
            self.assertEqual(duplicated["evidence_level"], "V1")
            original = next(row for row in verified if row["claim_id"] == "c1")
            self.assertEqual(original["evidence_level"], "V2")


class ParseDateTests(unittest.TestCase):
    def test_month_is_kept(self) -> None:
        self.assertEqual(util.parse_date("2025年7月").month, 7)
        self.assertEqual(util.parse_date("2025-07").month, 7)
        self.assertEqual(util.parse_date("20250718").day, 18)


if __name__ == "__main__":
    unittest.main()
