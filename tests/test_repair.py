from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import repair  # noqa: E402
import util  # noqa: E402


class RepairTests(unittest.TestCase):
    def test_suggest_actions(self):
        self.assertEqual(
            repair.suggest({"claim_id": "c1", "verdict": "not_found",
                            "notes": "quote not found in snapshot"})["action"],
            "replace_quote_or_refetch",
        )
        self.assertEqual(
            repair.suggest({"claim_id": "c2", "verdict": "partially_supported",
                            "notes": "claim numbers not in quote: 5"})["action"],
            "split_or_rewrite_claim",
        )
        self.assertEqual(
            repair.suggest({"claim_id": "c3", "verdict": "stale"})["action"],
            "find_newer_source",
        )
        self.assertEqual(
            repair.suggest({"claim_id": "c4", "verdict": "contradicted"})["action"],
            "remove_or_downgrade",
        )

    def test_build_plan_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            (run_dir / "claims").mkdir(parents=True)
            (run_dir / "outputs").mkdir(parents=True)
            util.write_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl", [
                {"claim_id": "c1", "text": "ok", "verdict": "supported"},
                {"claim_id": "c2", "text": "bad", "verdict": "not_found",
                 "notes": "quote not found in snapshot"},
                {"claim_id": "c3", "text": "partial", "verdict": "partially_supported",
                 "notes": "claim numbers not in quote: 5"},
                {"claim_id": "c4", "text": "old", "verdict": "stale"},
                {"claim_id": "c5", "text": "guess", "verdict": "inference"},
            ])
            plan = repair.build_plan(run_dir)
            self.assertEqual(plan["repair_items"], 3)
            self.assertEqual(plan["by_action"]["replace_quote_or_refetch"], 1)
            self.assertEqual(plan["by_action"]["split_or_rewrite_claim"], 1)
            self.assertEqual(plan["by_action"]["find_newer_source"], 1)
            self.assertTrue((run_dir / "outputs" / "repair-plan.json").exists())
            self.assertTrue((run_dir / "outputs" / "repair-plan.md").exists())


if __name__ == "__main__":
    unittest.main()
