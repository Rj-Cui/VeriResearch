"""Round-9 tests: cross-language statements (glossary + polarity) and CI preflight."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import audit  # noqa: E402
import ci_preflight  # noqa: E402
import config as config_mod  # noqa: E402
import glossary  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402

ENGLISH_PAGE = (
    "Free-threaded CPython\n"
    "CPython now has experimental support for running in a free-threaded mode, "
    "with the global interpreter lock disabled.\n"
    "This is an experimental feature and therefore is not enabled by default.\n"
    "The free-threaded mode requires a different executable, and the build is "
    "not binary compatible with the default build.\n"
    "Improved error messages are now available in the interactive interpreter.\n"
)


def _verify(claim_text: str, quote: str) -> dict:
    source = {
        "source_id": "s1", "url": "https://example.org/en",
        "final_url": "https://example.org/en", "status": 200,
        "content_hash": util.sha256_bytes(b"x"),
        "snapshot_path": "snapshots/s1.txt",
        "fetched_at": util.now_iso(), "published_at": util.now_iso(),
    }
    claim = {
        "claim_id": "c1", "text": claim_text, "value": None, "unit": None,
        "period": None, "source_id": "s1", "quote": quote,
        "claim_type": "fact", "quote_origin": "lexical",
    }
    return verify.verify_claim(
        claim, {"s1": source}, {"s1": ENGLISH_PAGE}, config_mod.load_defaults(),
        hash_verified={"s1": True}, anchor_states={"s1": "anchored"},
    )


class GlossaryTests(unittest.TestCase):
    def test_terms_match_english_sentence(self) -> None:
        self.assertIn("需要", glossary.match_terms("需要单独的可执行文件",
                                                 "requires a different executable"))
        self.assertEqual(glossary.zh_terms("默认启用"), ["默认", "启用"])

    def test_unrelated_sentence_matches_nothing(self) -> None:
        self.assertEqual(glossary.match_terms("默认启用", "Improved error messages"), [])


class StatementLocalisationTests(unittest.TestCase):
    def test_subject_window_finds_polarity_sentence(self) -> None:
        found = audit.locate_quote(
            "free-threaded 模式默认启用", ENGLISH_PAGE,
            audit.build_snapshot_index(ENGLISH_PAGE),
        )
        self.assertEqual(found.get("origin"), "lexical", found)
        self.assertIn("not enabled by default", found["quote"])

    def test_polarity_mismatch_is_contradicted(self) -> None:
        quote = "This is an experimental feature and therefore is not enabled by default."
        self.assertEqual(_verify("free-threaded 模式默认启用", quote)["verdict"],
                         "contradicted")

    def test_statement_is_never_auto_supported(self) -> None:
        quote = "The free-threaded mode requires a different executable."
        row = _verify("free-threaded 模式需要单独的可执行文件", quote)
        self.assertEqual(row["verdict"], "partially_supported", row.get("notes"))
        self.assertIn("semantic review", str(row.get("notes")))


class PreflightTests(unittest.TestCase):
    def test_repository_artifacts_exist(self) -> None:
        report = ci_preflight.check_artifacts(ROOT)
        self.assertTrue(report["ok"], report["failures"])

    def test_yaml_check_catches_missing_entry(self) -> None:
        text = "name: x\nruns:\n  using: composite\n"
        failures = ci_preflight.check_action_text(text)
        self.assertTrue(any("steps" in item for item in failures), failures)

    def test_gate_simulation_passes_on_clean_and_blocks_on_new_problem(self) -> None:
        result = ci_preflight.simulate_gate(ROOT)
        self.assertTrue(result["clean_pass"], result)
        self.assertTrue(result["new_problem_blocks"], result)
        self.assertTrue(result["host_json_ok"], result)


if __name__ == "__main__":
    unittest.main()
