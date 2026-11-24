"""Tests for repair rewrite candidates, apply/reverify, and the CLI.

No network, no LLM.  Every test builds a throwaway run directory with:
- ``sources.jsonl`` + real snapshot files (content hashes are correct),
- the run's own ``claims/claims.jsonl``,
- the deterministic ``claims/claims.verified.jsonl`` the plan is built from.

The core safety property is asserted repeatedly: ``apply_repairs`` must leave the
original run files (``claims.jsonl``, ``claims.verified.jsonl``) byte-for-byte
unchanged.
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
import repair  # noqa: E402
import util  # noqa: E402


S1_REVENUE = "2024年公司营收达到10亿元。"
S2_PROFIT = "2024年公司净利润为2亿元。"
S3_DECLINE = "2024年公司营收同比下降20%。"


def claim(claim_id: str, text: str, *, source_id=None, quote=None, value=None,
          unit=None, period=None, claim_type: str = "fact",
          audit: dict | None = None) -> dict:
    row = {
        "claim_id": claim_id,
        "text": text,
        "value": value,
        "unit": unit,
        "period": period,
        "scope": None,
        "source_id": source_id,
        "quote": quote,
        "claim_type": claim_type,
        "verdict": "pending",
    }
    if audit is not None:
        row["audit"] = audit
    return row


def verified(row: dict, verdict: str, *, confidence=None, notes=None,
             audit: dict | None = None) -> dict:
    result = dict(row)
    result["verdict"] = verdict
    result["confidence"] = confidence
    result["notes"] = notes
    if audit is not None:
        result["audit"] = audit
    return result


class RepairRewriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        for sub in ("snapshots", "claims", "outputs"):
            (self.run_dir / sub).mkdir(parents=True, exist_ok=True)
        self.sources: list[dict] = []
        self.config = config_mod.load_defaults()

    # -- fixture builders --------------------------------------------------
    def add_source(self, source_id: str, text: str) -> dict:
        rel = f"snapshots/{source_id}.md"
        data = text.encode("utf-8")
        (self.run_dir / rel).write_bytes(data)
        row = {
            "source_id": source_id,
            "url": f"https://example.com/{source_id}",
            "final_url": f"https://example.com/{source_id}",
            "fetched_at": util.now_iso(),
            "published_at": util.now_iso(),
            "status": 200,
            "content_hash": util.sha256_bytes(data),
            "snapshot_path": rel,
        }
        self.sources.append(row)
        return row

    def save_run(self, raw_claims: list[dict], verified_claims: list[dict]) -> None:
        util.write_jsonl(self.run_dir / "sources.jsonl", self.sources)
        util.write_jsonl(self.run_dir / "claims" / "claims.jsonl", raw_claims)
        util.write_jsonl(
            self.run_dir / "claims" / "claims.verified.jsonl", verified_claims
        )

    def bytes_of(self, *parts: str) -> bytes:
        return self.run_dir.joinpath(*parts).read_bytes()

    def repaired_rows(self) -> list[dict]:
        return util.read_jsonl(self.run_dir / "claims" / "claims.repaired.jsonl")

    def write_existing_verification(self) -> tuple[bytes, bytes]:
        """Pre-existing verification outputs that apply must not overwrite."""
        util.write_json(
            self.run_dir / "outputs" / "verification.json",
            {"sentinel": "original run verification"},
        )
        (self.run_dir / "outputs" / "verification.md").write_text(
            "# Original verification (sentinel)\n", encoding="utf-8"
        )
        return (
            self.bytes_of("outputs", "verification.json"),
            self.bytes_of("outputs", "verification.md"),
        )

    def snapshot_texts(self) -> list[str]:
        return [
            path.read_text(encoding="utf-8")
            for path in sorted((self.run_dir / "snapshots").glob("*"))
        ]

    def item(self, plan: dict, claim_id: str) -> dict:
        for item in plan["items"]:
            if item["claim_id"] == claim_id:
                return item
        self.fail(f"claim {claim_id} not in plan items")

    def candidate(self, item: dict, kind: str) -> dict:
        for candidate in item["candidates"]:
            if candidate["kind"] == kind:
                return candidate
        self.fail(f"no {kind} candidate for {item['claim_id']}: {item['candidates']}")

    # -- 1. wrong source: fix_source + re-verify to supported --------------
    def test_mismatched_source_fix_and_reverify(self) -> None:
        self.add_source("s1", S1_REVENUE)
        self.add_source("s2", S2_PROFIT)
        raw = [claim(
            "c1", "2024年公司营收达到10亿元",
            source_id="s2", quote=S2_PROFIT, value=10, unit="亿元", period="2024年",
        )]
        audit = {
            "citation_mismatch": {
                "cited": "s2",
                "suggested": "s1",
                "why": "claim numbers are absent from the cited snapshot but present in another source",
            },
            "suggestion_quote": S1_REVENUE,
        }
        self.save_run(raw, [verified(
            raw[0], "partially_supported", confidence="medium",
            notes="value not in quote", audit=audit,
        )])
        claims_jsonl_before = self.bytes_of("claims", "claims.jsonl")
        verified_before = self.bytes_of("claims", "claims.verified.jsonl")
        verification_json_before, verification_md_before = (
            self.write_existing_verification()
        )

        plan = repair.build_repair_plan(self.run_dir)
        item = self.item(plan, "c1")
        fix = self.candidate(item, "fix_source")
        self.assertEqual(fix["confidence"], "high")
        # 张冠李戴: the number is in s1, so the source id must be corrected.
        self.assertEqual(fix["claim_patch"]["source_id"], "s1")
        self.assertEqual(fix["claim_patch"]["quote"], S1_REVENUE)
        self.assertIn(S1_REVENUE, "".join(self.snapshot_texts()))

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["applied"], 1)
        self.assertEqual(summary["skipped"], 0)
        self.assertEqual(summary["rejected_regression"], 0)
        self.assertEqual(summary["after"]["unsafe"], 0)
        rows = self.repaired_rows()
        self.assertEqual(rows[0]["claim_id"], "c1")
        self.assertEqual(rows[0]["verdict"], "supported")
        self.assertEqual(rows[0]["source_id"], "s1")

        # The original run must be untouched, byte for byte.
        self.assertEqual(self.bytes_of("claims", "claims.jsonl"), claims_jsonl_before)
        self.assertEqual(
            self.bytes_of("claims", "claims.verified.jsonl"), verified_before
        )
        self.assertEqual(
            self.bytes_of("outputs", "verification.json"), verification_json_before
        )
        self.assertEqual(
            self.bytes_of("outputs", "verification.md"), verification_md_before
        )
        self.assertTrue(
            (self.run_dir / "outputs" / "repair-verification.json").is_file()
        )
        self.assertTrue(
            (self.run_dir / "outputs" / "repair-verification.md").is_file()
        )

    # -- 2. fact without quote/source: downgrade to inference --------------
    def test_fact_without_source_downgraded_to_inference(self) -> None:
        self.add_source("s1", "公司经营情况稳定。")
        raw = [claim("c1", "公司明年营收将大幅增长")]
        self.save_run(raw, [verified(
            raw[0], "not_found", confidence="low", notes="fact without source_id",
        )])
        plan = repair.build_repair_plan(self.run_dir)
        item = self.item(plan, "c1")
        downgrade = self.candidate(item, "downgrade_to_inference")
        self.assertEqual(downgrade["confidence"], "high")
        self.assertEqual(downgrade["claim_patch"]["claim_type"], "inference")
        self.assertIn("无法核实", downgrade["claim_patch"]["notes"])

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["applied"], 1)
        self.assertLess(summary["after"]["unsafe"], summary["before"]["unsafe"])
        self.assertEqual(summary["after"]["unsafe"], 0)
        rows = self.repaired_rows()
        self.assertEqual(rows[0]["claim_type"], "inference")
        self.assertEqual(rows[0]["verdict"], "inference")

    # -- 3. contradicted: human_review is never auto-applied ---------------
    def test_contradicted_direction_is_skipped_by_safest(self) -> None:
        self.add_source("s1", "2024年公司营收同比增长30%。")
        raw = [claim(
            "c1", "2024年公司营收大幅下滑",
            source_id="s1", quote="同比增长30%",
        )]
        self.save_run(raw, [verified(
            raw[0], "contradicted", confidence="high",
            notes="direction conflict: claim=down vs quote=up",
        )])
        plan = repair.build_repair_plan(self.run_dir)
        item = self.item(plan, "c1")
        kinds = [candidate["kind"] for candidate in item["candidates"]]
        self.assertIn("human_review", kinds)
        human = self.candidate(item, "human_review")
        # When a safe rewrite exists it keeps the quote's direction word.
        self.assertIn("增长", human["claim_patch"].get("text", ""))

        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["applied"], 0)
        self.assertGreaterEqual(summary["skipped"], 1)
        self.assertEqual(summary["after"]["unsafe"], summary["before"]["unsafe"])
        changes = {change["claim_id"]: change for change in summary["changes"]}
        self.assertEqual(changes["c1"]["status"], "skipped")
        rows = self.repaired_rows()
        self.assertEqual(rows[0]["text"], raw[0]["text"])
        self.assertEqual(rows[0]["quote"], raw[0]["quote"])
        self.assertEqual(rows[0]["verdict"], "contradicted")

    # -- 4. regression guard: a bad candidate is rolled back ---------------
    def test_worse_verdict_is_rejected_and_rolled_back(self) -> None:
        self.add_source("s1", S1_REVENUE)
        self.add_source("s2", S2_PROFIT)
        raw = [claim(
            "c1", "2024年公司净利润为2亿元",
            source_id="s2", quote=S2_PROFIT, value=2, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(raw[0], "supported", confidence="high")])
        claims_jsonl_before = self.bytes_of("claims", "claims.jsonl")
        verified_before = self.bytes_of("claims", "claims.verified.jsonl")
        verification_json_before, verification_md_before = (
            self.write_existing_verification()
        )

        # A stale/hand-built plan that points a supported claim at the wrong
        # source would make the deterministic verdict worse.
        plan = {"items": [{
            "claim_id": "c1",
            "verdict": "supported",
            "action": "fix_source_id",
            "candidates": [{
                "kind": "fix_source",
                "label": "人为错误候选：改引到不含该数字的来源",
                "claim_patch": {"source_id": "s1"},
                "evidence": ["regression fixture"],
                "confidence": "high",
            }],
        }]}
        summary = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(summary["rejected_regression"], 1)
        self.assertEqual(summary["applied"], 0)
        changes = {change["claim_id"]: change for change in summary["changes"]}
        self.assertEqual(changes["c1"]["status"], "rejected_regression")
        self.assertEqual(changes["c1"]["rejected_verdict"], "not_found")
        rows = self.repaired_rows()
        self.assertEqual(rows[0]["claim_id"], "c1")
        self.assertEqual(rows[0]["verdict"], "supported")

        # Rollback also restores every original run file byte for byte.
        self.assertEqual(self.bytes_of("claims", "claims.jsonl"), claims_jsonl_before)
        self.assertEqual(
            self.bytes_of("claims", "claims.verified.jsonl"), verified_before
        )
        self.assertEqual(
            self.bytes_of("outputs", "verification.json"), verification_json_before
        )
        self.assertEqual(
            self.bytes_of("outputs", "verification.md"), verification_md_before
        )

    # -- 4b. aggressive strategy: drop + add_scope_note ---------------------
    def test_aggressive_applies_drop_and_scope_note(self) -> None:
        self.add_source("s1", "公司经营稳定。")
        self.add_source("s2", "公司营收为10亿元。")
        raw = [
            claim("c1", "2020年行业规模为999亿元", source_id="s1",
                  quote="这段引文在快照里根本不存在", value=999, unit="亿元",
                  period="2020年"),
            claim("c2", "2024年公司营收为10亿元", source_id="s2",
                  quote="公司营收为10亿元", value=10, unit="亿元", period="2024年"),
        ]
        self.save_run(raw, [
            verified(raw[0], "not_found", confidence="low",
                     notes="quote not found in snapshot (ratio=0.000)"),
            verified(raw[1], "partially_supported", confidence="medium",
                     notes="period not in quote"),
        ])
        plan = repair.build_repair_plan(self.run_dir)
        c1_kinds = [c["kind"] for c in self.item(plan, "c1")["candidates"]]
        self.assertIn("drop", c1_kinds)
        c2_kinds = [c["kind"] for c in self.item(plan, "c2")["candidates"]]
        self.assertIn("add_scope_note", c2_kinds)

        safest = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="safest"
        )
        self.assertEqual(safest["applied"], 0)
        self.assertGreaterEqual(safest["skipped"], 2)

        aggressive = repair.apply_repairs(
            self.run_dir, plan, self.config, strategy="aggressive"
        )
        self.assertEqual(aggressive["applied"], 2)
        statuses = {c["claim_id"]: c["status"] for c in aggressive["changes"]}
        self.assertEqual(statuses["c1"], "dropped")
        self.assertEqual(statuses["c2"], "applied")
        rows = self.repaired_rows()
        # The unsupported claim is gone; the scope note is attached but never
        # invents a sentence.
        self.assertEqual([row["claim_id"] for row in rows], ["c2"])
        self.assertEqual(rows[0]["scope"], "口径/期间待确认")
        self.assertEqual(rows[0]["text"], raw[1]["text"])
        self.assertEqual(rows[0]["verdict"], "partially_supported")

    # -- 5. plan structure + quote grounding -------------------------------
    def test_plan_candidates_are_well_formed(self) -> None:
        self.add_source("s1", S1_REVENUE)
        self.add_source("s2", S2_PROFIT)
        self.add_source("s3", S3_DECLINE)
        split_from = "2024年公司营收达到10亿元，净利润2亿元。"
        raw = [
            claim("c1", "2024年公司营收达到10亿元", source_id="s2",
                  quote=S2_PROFIT, value=10, unit="亿元", period="2024年"),
            claim("c2", "公司明年营收将大幅增长"),
            claim("c3", "2024年公司营收达到10亿元", source_id="s1",
                  quote=None, value=10, unit="亿元", period="2024年"),
            claim("c4", "2024年公司营收同比大幅增长", source_id="s3",
                  quote="同比下降20%", value=20, unit="%", period="2024年"),
            claim("c5", "2024年公司营收达到10亿元", source_id="s1",
                  quote=S1_REVENUE, value=10, unit="亿元", period="2024年",
                  audit={"split_from": split_from}),
        ]
        verified_claims = [
            verified(raw[0], "partially_supported", confidence="medium",
                     notes="value not in quote",
                     audit={
                         "citation_mismatch": {
                             "cited": "s2", "suggested": "s1",
                             "why": "numbers absent from cited snapshot",
                         },
                         "suggestion_quote": S1_REVENUE,
                     }),
            verified(raw[1], "not_found", confidence="low",
                     notes="fact without source_id"),
            verified(raw[2], "not_found", confidence="low",
                     notes="fact without quote"),
            verified(raw[3], "contradicted", confidence="high",
                     notes="direction conflict: claim=up vs quote=down"),
            verified(raw[4], "partially_supported", confidence="medium",
                     notes="unit not in quote",
                     audit={"split_from": split_from}),
        ]
        self.save_run(raw, verified_claims)
        plan = repair.build_repair_plan(self.run_dir)
        self.assertEqual(plan["repair_items"], 5)
        self.assertGreater(plan["candidate_total"], 0)
        snapshots = self.snapshot_texts()
        self.assertEqual(len(snapshots), 3)

        quoted_candidates = 0
        for item in plan["items"]:
            self.assertLessEqual(len(item["candidates"]), 3)
            self.assertTrue(item["candidates"], item["claim_id"])
            for candidate in item["candidates"]:
                for key in ("kind", "label", "confidence", "claim_patch", "evidence"):
                    self.assertIn(key, candidate)
                self.assertIn(candidate["kind"], repair.CANDIDATE_KINDS)
                self.assertIn(candidate["confidence"], ("high", "medium", "low"))
                self.assertTrue(str(candidate["label"]).strip())
                self.assertIsInstance(candidate["claim_patch"], dict)
                self.assertIsInstance(candidate["evidence"], list)
                quote = candidate["claim_patch"].get("quote")
                if quote is None:
                    continue
                quoted_candidates += 1
                # No fabricated quotes: every proposed quote is a snapshot slice.
                self.assertTrue(
                    any(quote in snapshot for snapshot in snapshots),
                    msg=f"quote not found in any snapshot: {quote!r}",
                )
        self.assertGreater(quoted_candidates, 0)

        c1_kinds = [c["kind"] for c in self.item(plan, "c1")["candidates"]]
        self.assertIn("fix_source", c1_kinds)
        c2_kinds = [c["kind"] for c in self.item(plan, "c2")["candidates"]]
        self.assertIn("downgrade_to_inference", c2_kinds)
        c3_kinds = [c["kind"] for c in self.item(plan, "c3")["candidates"]]
        self.assertIn("replace_quote", c3_kinds)
        c4_kinds = [c["kind"] for c in self.item(plan, "c4")["candidates"]]
        self.assertIn("human_review", c4_kinds)
        c5_kinds = [c["kind"] for c in self.item(plan, "c5")["candidates"]]
        self.assertIn("split_claim", c5_kinds)

    # -- 6. CLI: --json, --candidates, --apply safest ----------------------
    def test_cli_plan_and_apply(self) -> None:
        self.add_source("s1", S1_REVENUE)
        self.add_source("s2", S2_PROFIT)
        raw = [claim(
            "c1", "2024年公司营收达到10亿元",
            source_id="s2", quote=S2_PROFIT, value=10, unit="亿元", period="2024年",
        )]
        self.save_run(raw, [verified(
            raw[0], "partially_supported", confidence="medium",
            notes="value not in quote",
            audit={
                "citation_mismatch": {
                    "cited": "s2", "suggested": "s1",
                    "why": "numbers absent from cited snapshot",
                },
                "suggestion_quote": S1_REVENUE,
            },
        )])
        claims_jsonl_before = self.bytes_of("claims", "claims.jsonl")
        verified_before = self.bytes_of("claims", "claims.verified.jsonl")

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = repair.main(["--run", str(self.run_dir), "--json"])
        self.assertIn(code, (0, 1))
        plan = json.loads(stdout.getvalue())
        self.assertIn("items", plan)
        self.assertIn("candidates", plan["items"][0])

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = repair.main(
                ["--run", str(self.run_dir), "--json", "--candidates"]
            )
        self.assertIn(code, (0, 1))

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code_apply = repair.main(
                ["--run", str(self.run_dir), "--apply", "safest", "--json"]
            )
        self.assertEqual(code_apply, 0)
        summary = json.loads(stdout.getvalue())
        self.assertEqual(summary["strategy"], "safest")
        self.assertEqual(summary["after"]["unsafe"], 0)
        self.assertTrue(
            (self.run_dir / "claims" / "claims.repaired.jsonl").is_file()
        )
        self.assertEqual(self.bytes_of("claims", "claims.jsonl"), claims_jsonl_before)
        self.assertEqual(
            self.bytes_of("claims", "claims.verified.jsonl"), verified_before
        )


if __name__ == "__main__":
    unittest.main()
