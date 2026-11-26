"""Hardening tests for the deterministic verifier (no network, no LLM).

Covers the four previously confirmed defects:
1. direction/negation is now checked, so a claim cannot be "supported" when the
   quote states the opposite direction;
2. a missing / all-zero content hash is "unverified" and caps evidence at V1;
3. an unknown fetch status is reported as unknown (not silently 200) and a
   missing url/fetched_at caps evidence at V1;
4. ``unsafe`` widens the failure口径 while ``failed`` stays backward compatible.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config as config_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402


ZERO_HASH = "sha256:" + ("0" * 64)


class RunFixture(unittest.TestCase):
    """A minimal run directory: snapshots + sources.jsonl + claims.jsonl."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        (self.run_dir / "snapshots").mkdir(parents=True)
        (self.run_dir / "claims").mkdir(parents=True)
        (self.run_dir / "outputs").mkdir(parents=True)

    # -- builders ---------------------------------------------------------
    def write_snapshot(self, text: str, source_id: str = "s1") -> str:
        rel = f"snapshots/{source_id}.md"
        (self.run_dir / rel).write_text(text, encoding="utf-8")
        return rel

    def source(self, snapshot: str, source_id: str = "s1", **overrides):
        rel = self.write_snapshot(snapshot, source_id)
        row = {
            "source_id": source_id,
            "url": "https://example.com/report",
            "fetched_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_bytes(snapshot.encode("utf-8")),
            "snapshot_path": rel,
            "published_at": None,
        }
        row.update(overrides)
        return row

    def claim(self, text: str, quote: str, **overrides):
        row = {
            "claim_id": "c1",
            "text": text,
            "value": None,
            "unit": None,
            "period": None,
            "source_id": "s1",
            "quote": quote,
            "claim_type": "fact",
        }
        row.update(overrides)
        return row

    def verify_one(self, claim, source, snapshot: str):
        """Direct verify_claim call with a verified hash (matches verify_all)."""
        return verify.verify_claim(
            claim,
            {source["source_id"]: source},
            {source["source_id"]: snapshot},
            config_mod.load_defaults(),
            hash_verified={source["source_id"]: True},
        )

    def write_run(self, claims, sources) -> None:
        util.write_jsonl(self.run_dir / "sources.jsonl", sources)
        util.write_jsonl(self.run_dir / "claims" / "claims.jsonl", claims)
        # A real fetch writes the hash root into the manifest; without it the
        # ledger would be self-certifying and evidence is capped at V1.
        util.write_json(
            self.run_dir / "manifest.json",
            {
                "snapshot_hashes": {
                    str(row["source_id"]): str(row["content_hash"])
                    for row in sources
                    if row.get("content_hash")
                }
            },
        )

    def verify_run(self):
        summary = verify.verify_all(self.run_dir, config_mod.load_defaults())
        rows = util.read_jsonl(self.run_dir / "claims" / "claims.verified.jsonl")
        return summary, rows


class DirectionTests(RunFixture):
    """A/B: opposite direction words are a deterministic contradiction."""

    def test_direction_conflict_is_contradicted(self):
        # The high-risk counterexample: the claim says growth, the source says
        # decline; every number still matches, so the old verifier said
        # supported.  (The original defect report used the same sentence with
        # 下滑 on both sides, which is not a direction conflict; the bug is the
        # reversed claim, tested here.)
        snapshot = "2024年公司营收同比增长30%。"
        result = self.verify_one(
            self.claim("2024年公司营收大幅下滑", "同比增长30%"),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "contradicted")
        self.assertEqual(result["confidence"], "high")
        self.assertIn("direction conflict", result["notes"])
        self.assertIn("claim=down", result["notes"])
        self.assertIn("quote=up", result["notes"])

    def test_growth_claim_against_declining_quote(self):
        snapshot = "2024年公司净利润同比下降30%。"
        result = self.verify_one(
            self.claim("2024年公司净利润大幅增长", "同比下降30%"),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "contradicted")
        self.assertIn("claim=up", result["notes"])
        self.assertIn("quote=down", result["notes"])

    def test_numeric_direction_synonyms_are_compatible(self):
        # 增至 vs 增长至: different words, same direction, must stay supported.
        snapshot = "2024年公司营收从500亿元增长至800亿元。"
        result = self.verify_one(
            self.claim(
                "2024年公司营收从500亿元增至800亿元",
                "2024年公司营收从500亿元增长至800亿元",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "supported")

    def test_numeric_direction_opposite_is_contradicted(self):
        # 增至 vs 降至: same numbers, opposite direction.
        snapshot = "2024年公司营收从500亿元降至800亿元。"
        result = self.verify_one(
            self.claim(
                "2024年公司营收从500亿元增至800亿元",
                "2024年公司营收从500亿元降至800亿元",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "contradicted")

    def test_same_direction_synonyms_are_not_contradicted(self):
        # 下滑 vs 下降: same direction, must not be killed by the new check.
        snapshot = "2024年公司净利润同比下降30%。"
        result = self.verify_one(
            self.claim(
                "2024年公司净利润大幅下滑",
                "2024年公司净利润同比下降30%",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "supported")

    def test_mixed_directions_are_not_contradicted(self):
        snapshot = "2024年公司营收增长。"
        result = self.verify_one(
            self.claim("2024年公司营收增长，利润下降", "2024年公司营收增长"),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "contradicted")

    def test_negation_flips_direction(self):
        self.assertEqual(util.direction_of("净利润未能增长"), "down")
        self.assertEqual(util.direction_of("净利润未实现增长"), "down")
        self.assertEqual(util.direction_of("营收并未下降"), "up")
        # 不仅/不断/未来 contain a negation character but do not negate.
        self.assertEqual(util.direction_of("不仅增长而且盈利"), "up")
        self.assertEqual(util.direction_of("预计未来增长10%"), "up")
        self.assertEqual(util.direction_of("未成年人用户增长"), "up")
        self.assertEqual(util.direction_of("用户不停增长"), "up")


class NegationTests(RunFixture):
    """Negated growth is down; it must not be accepted against a growing source."""

    def test_negated_growth_against_growing_source_is_contradicted(self):
        snapshot = "2024年公司净利润同比增长30%。"
        result = self.verify_one(
            self.claim("2024年公司净利润未实现增长", "2024年公司净利润同比增长30%"),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "contradicted")
        self.assertIn("claim=down", result["notes"])

    def test_negated_growth_against_declining_source_not_supported(self):
        # Full-sentence quote: the numbers and subject match and the flipped
        # direction is also "down", but the quote does not mirror the negation
        # ("did not grow" != "declined 30%"), so support cannot be confirmed.
        snapshot = "2024年公司净利润同比下降30%。"
        result = self.verify_one(
            self.claim("2024年公司净利润未实现增长", "2024年公司净利润同比下降30%"),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "supported")
        self.assertEqual(result["verdict"], "partially_supported")
        self.assertIn("negated", result["notes"])

    def test_bare_negation_phrase_not_supported(self):
        snapshot = "2024年公司净利润同比下降30%。"
        result = self.verify_one(
            self.claim("未实现增长", "同比下降30%"),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "supported")


class TextOverlapTests(RunFixture):
    """B: exact character-set overlap only downgrades obviously different wording."""

    def test_rewrite_with_more_context_stays_supported(self):
        # Same subject/number, the claim is a compressed rewrite of the quote:
        # must not be downgraded.
        snapshot = "2024年中国网络文学市场营收规模达495.50亿元。"
        result = self.verify_one(
            self.claim(
                "2024年营收495.50亿元",
                "2024年中国网络文学市场营收规模达495.50亿元",
                value=495.50,
                unit="亿元",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "supported")
        self.assertAlmostEqual(result["text_overlap"], 1.0)

    def test_subject_swap_not_supported(self):
        # Same period and value, different subject (净利润 vs 营收).
        snapshot = "2024年公司营收500亿元。"
        result = self.verify_one(
            self.claim(
                "2024年公司净利润500亿元",
                "2024年公司营收500亿元",
                value=500,
                unit="亿元",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "supported")
        self.assertEqual(result["verdict"], "partially_supported")
        self.assertLess(result["text_overlap"], 0.45)
        self.assertIn("用词差异过大", result["notes"])

    def test_unrelated_same_numbers_not_supported(self):
        # Same value and period but no shared content characters at all.
        snapshot = "2024年公司员工人数500人。"
        result = self.verify_one(
            self.claim(
                "2024年公司净利润500亿元",
                "2024年公司员工人数500人",
                value=500,
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "supported")
        self.assertLess(result["text_overlap"], 0.45)

    def test_cross_language_overlap_is_skipped_with_note(self):
        # Chinese claim quoting an English source is a translation, not a
        # different sentence: keep the conservative default and say why.
        snapshot = "Release date: Oct. 7, 2024."
        result = self.verify_one(
            self.claim(
                "Python 3.13.0 发布于 2024 年 10 月 7 日",
                "Release date: Oct. 7, 2024",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "not_found")
        self.assertAlmostEqual(result["text_overlap"], 1.0)
        self.assertIn("language mismatch", result["notes"])


class QuoteLengthTests(RunFixture):
    """B: a quote with almost no non-numeric text cannot support a numeric claim."""

    def test_short_quote_is_not_found(self):
        snapshot = "2024年销售额1500万元。"
        result = self.verify_one(
            self.claim(
                "2024年销售额1500万元",
                "1500万元",
                value=1500,
                unit="万元",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertEqual(result["verdict"], "not_found")
        self.assertIn("引文过短", result["notes"])

    def test_cross_language_quote_is_not_mistaken_for_short(self):
        snapshot = "Release date: Oct. 7, 2024."
        result = self.verify_one(
            self.claim(
                "Python 3.13.0 于 2024 年 10 月 7 日发布",
                "Release date: Oct. 7, 2024",
                period="2024",
            ),
            self.source(snapshot),
            snapshot,
        )
        self.assertNotEqual(result["verdict"], "not_found")


class HashAndBindingTests(RunFixture):
    """C: hash verification and source binding cap the evidence level."""

    SNAPSHOT = "2024年销售额1500万元。"
    QUOTE = "2024年销售额1500万元"

    def _numeric_claim(self, **overrides):
        return self.claim(
            "2024年销售额1500万元",
            self.QUOTE,
            value=1500,
            unit="万元",
            period="2024",
            **overrides,
        )

    def _assert_supported_but_v1(self, row):
        self.assertEqual(row["verdict"], "supported")
        self.assertIs(row["snapshot_hash_verified"], False)
        self.assertEqual(row["evidence_level"], "V1")

    def test_missing_hash_is_unverified_not_not_found(self):
        source = self.source(self.SNAPSHOT, content_hash=None)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        row = rows[0]
        # Old runs without a hash stay supported, but can never claim V2.
        self._assert_supported_but_v1(row)
        self.assertIn("snapshot hash not verified", row["notes"])

    def test_zero_hash_is_unverified_not_not_found(self):
        source = self.source(self.SNAPSHOT, content_hash=ZERO_HASH)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        self._assert_supported_but_v1(rows[0])

    def test_hash_mismatch_is_still_not_found(self):
        source = self.source(self.SNAPSHOT, content_hash="sha256:" + ("f" * 64))
        self.write_run([self._numeric_claim()], [source])
        summary, rows = self.verify_run()
        self.assertEqual(rows[0]["verdict"], "not_found")
        self.assertIn("hash mismatch", summary["snapshot_errors"]["s1"])

    def test_missing_fetched_at_caps_evidence_level(self):
        source = self.source(self.SNAPSHOT, fetched_at=None)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        row = rows[0]
        self.assertEqual(row["verdict"], "supported")
        self.assertIs(row["source_bound"], False)
        self.assertEqual(row["evidence_level"], "V1")
        self.assertIn("fetched_at", row["notes"])

    def test_missing_url_caps_evidence_level(self):
        source = self.source(self.SNAPSHOT, url=None)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        row = rows[0]
        self.assertEqual(row["verdict"], "supported")
        self.assertEqual(row["evidence_level"], "V1")
        self.assertIn("url", row["notes"])

    def test_verified_hash_and_binding_give_v2(self):
        source = self.source(self.SNAPSHOT)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        row = rows[0]
        self.assertEqual(row["verdict"], "supported")
        self.assertIs(row["snapshot_hash_verified"], True)
        self.assertEqual(row["evidence_level"], "V2")

    def test_unknown_status_is_not_a_failure(self):
        for status in (None, "", "n/a", "unknown"):
            with self.subTest(status=status):
                source = self.source(self.SNAPSHOT, status=status)
                self.write_run([self._numeric_claim()], [source])
                _summary, rows = self.verify_run()
                row = rows[0]
                self.assertNotEqual(row["verdict"], "not_found")
                self.assertIn("fetch status unknown", row["notes"])

    def test_http_error_is_still_not_found(self):
        source = self.source(self.SNAPSHOT, status=404)
        self.write_run([self._numeric_claim()], [source])
        _summary, rows = self.verify_run()
        self.assertEqual(rows[0]["verdict"], "not_found")


class UnsafeSummaryTests(RunFixture):
    """D: unsafe widens the failure口径, failed stays backward compatible."""

    def _build_mixed_run(self):
        s1_snapshot = "2024年销售额1500万元。2024年公司营收500亿元，同比增长30%。"
        s2_snapshot = "2024年销售额1500万元。"
        self.write_run(
            [
                {
                    "claim_id": "c1",
                    "text": "2024年销售额1500万元",
                    "value": 1500,
                    "unit": "万元",
                    "period": "2024",
                    "source_id": "s1",
                    "quote": "2024年销售额1500万元",
                    "claim_type": "fact",
                },
                {
                    "claim_id": "c2",
                    "text": "2024年公司净利润500亿元",
                    "value": 500,
                    "unit": "亿元",
                    "period": "2024",
                    "source_id": "s1",
                    "quote": "2024年公司营收500亿元",
                    "claim_type": "fact",
                },
                {
                    "claim_id": "c3",
                    "text": "公司营收大幅下滑",
                    "value": None,
                    "period": None,
                    "source_id": "s1",
                    "quote": "同比增长30%",
                    "claim_type": "fact",
                },
                {
                    "claim_id": "c4",
                    "text": "2024年销售额1500万元",
                    "value": 1500,
                    "unit": "万元",
                    "period": "2024",
                    "source_id": "s2",
                    "quote": "2024年销售额1500万元",
                    "claim_type": "fact",
                },
                {
                    "claim_id": "c5",
                    "text": "2024年销售额1500万元",
                    "value": 1500,
                    "unit": "万元",
                    "period": "2024",
                    "source_id": "s1",
                    "quote": "这句话不在快照里",
                    "claim_type": "fact",
                },
                {
                    "claim_id": "c6",
                    "text": "推断",
                    "claim_type": "inference",
                },
            ],
            [
                self.source(s1_snapshot, "s1"),
                self.source(s2_snapshot, "s2", published_at="2020-01-01"),
            ],
        )

    def test_unsafe_counts_are_correct(self):
        self._build_mixed_run()
        summary, _rows = self.verify_run()
        counts = summary["counts"]
        # one of each verdict family, plus one inference
        self.assertEqual(counts.get("supported"), 1)
        self.assertEqual(counts.get("partially_supported"), 1)
        self.assertEqual(counts.get("contradicted"), 1)
        self.assertEqual(counts.get("stale"), 1)
        self.assertEqual(counts.get("not_found"), 1)
        self.assertEqual(counts.get("inference"), 1)
        # failed keeps the old not_found + contradicted definition
        self.assertEqual(summary["failed"], 2)
        # unsafe = not_found + contradicted + partially_supported + stale + ambiguous
        self.assertEqual(summary["unsafe"], 4)
        # backward-compatible summary keys are still present
        for key in ("run", "claims", "counts", "failed", "coverage",
                    "independence", "snapshot_errors", "claims_path"):
            self.assertIn(key, summary)

    def test_verification_json_and_markdown_report_unsafe(self):
        self._build_mixed_run()
        self.verify_run()
        data = json.loads(
            (self.run_dir / "outputs" / "verification.json").read_text(encoding="utf-8")
        )
        self.assertEqual(data["unsafe"], 4)
        self.assertEqual(data["failed"], 2)
        self.assertIn("counts", data)
        markdown = (self.run_dir / "outputs" / "verification.md").read_text(encoding="utf-8")
        self.assertIn("Unsafe: 4", markdown)
        self.assertIn("Unsafe by verdict", markdown)
        self.assertIn("# Verification", markdown)

    def test_claim_rows_keep_backward_compatible_fields(self):
        self._build_mixed_run()
        _summary, rows = self.verify_run()
        supported = next(row for row in rows if row["claim_id"] == "c1")
        for key in (
            "quote_ratio", "quote_match", "evidence_level", "snapshot_hash_verified",
            "source_bound", "notes", "checked_by", "checked_at", "text_overlap",
        ):
            self.assertIn(key, supported)
        self.assertEqual(supported["checked_by"], "deterministic-verifier")

    def test_cli_exit_code_follows_unsafe(self):
        self._build_mixed_run()
        with contextlib.redirect_stdout(io.StringIO()):
            code = verify.main(["--run", str(self.run_dir)])
        self.assertEqual(code, 1)

    def test_cli_exit_code_zero_when_clean(self):
        snapshot = "2024年销售额1500万元。"
        self.write_run(
            [self.claim("2024年销售额1500万元", "2024年销售额1500万元",
                        value=1500, unit="万元", period="2024")],
            [self.source(snapshot)],
        )
        with contextlib.redirect_stdout(io.StringIO()):
            code = verify.main(["--run", str(self.run_dir)])
        self.assertEqual(code, 0)


class TextOverlapUtilTests(unittest.TestCase):
    """Unit-level checks for the reusable helpers in util.py."""

    def test_content_chars_drop_numbers_units_and_stopwords(self):
        self.assertEqual(
            util.content_chars("2024年公司净利润500亿元"),
            {"净", "利", "润"},
        )

    def test_overlap_is_exact_set_coverage(self):
        self.assertEqual(
            util.text_overlap(
                "2024年营收495.50亿元",
                "2024年中国网络文学市场营收规模达495.50亿元",
            ),
            1.0,
        )
        self.assertEqual(
            util.text_overlap("2024年公司净利润500亿元", "2024年公司营收500亿元"),
            0.0,
        )

    def test_cjk_gate_counts_units(self):
        self.assertEqual(util.cjk_char_count("2024年公司净利润500亿元"), 8)
        self.assertLess(util.cjk_char_count("2024年营收495.50亿元"), 8)

    def test_direction_conflict_pairs(self):
        self.assertEqual(
            util.direction_conflict("从500亿元增至800亿元", "从500亿元降至800亿元"),
            ("up", "down"),
        )
        self.assertIsNone(
            util.direction_conflict("从500亿元增至800亿元", "从500亿元增长至800亿元")
        )
        self.assertIsNone(util.direction_conflict("营收500亿元", "营收下降"))

    def test_direction_negation_mismatch(self):
        self.assertTrue(
            util.direction_negation_mismatch("净利润未实现增长", "净利润同比下降30%")
        )
        self.assertFalse(
            util.direction_negation_mismatch("净利润增长", "净利润同比增长30%")
        )
        # opposite directions are a conflict, not a "plain quote" downgrade
        self.assertFalse(
            util.direction_negation_mismatch("净利润未实现增长", "净利润同比增长30%")
        )


if __name__ == "__main__":
    unittest.main()
