"""P1 regression tests: English reports and silently dropped facts.

The three defects encoded here:

P1-EN-1 ``split_sentences()`` did not treat "." as a terminator, so an English
         report was one giant "sentence" and produced a single claim.
P1-EN-2 a number with an unrecognised English unit (``495.50 billion yuan``)
         was classified "opinion" and vanished from the ledger without any
         count or warning.
P1-EN-3 ``build_claims()`` dropped a multi-fact chunk classified as opinion
         even when that chunk carried a strong numeric anchor.

Everything runs in a temporary run directory (never ``runs/``) and without
network access.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import util  # noqa: E402


def split(text: str) -> list[str]:
    """Split and assert the offset invariant every downstream step relies on."""
    sentences = audit.split_sentences(text)
    for sentence in sentences:
        if text[sentence["start"]:sentence["end"]] != sentence["text"]:
            raise AssertionError(
                f"offset mismatch: {sentence!r} for {text!r}"
            )
    return [sentence["text"] for sentence in sentences]


def make_run(root: Path, snapshots: dict[str, tuple[str, str]]) -> Path:
    """Create a run dir with English snapshots, sources.jsonl and manifest anchors.

    ``snapshots`` maps source_id -> (url, snapshot_text).  ``published_at`` is
    "now" on purpose: a hard-coded date would turn into a stale verdict once the
    freshness window passes and make this suite fail for the wrong reason.
    """
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    rows = []
    for source_id, (url, text) in snapshots.items():
        rel = f"snapshots/{source_id}.md"
        (run_dir / rel).write_text(text, encoding="utf-8")
        rows.append(
            {
                "source_id": source_id,
                "url": url,
                "final_url": url,
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_bytes(text.encode("utf-8")),
                "snapshot_path": rel,
                "title": source_id,
                "publisher": "test",
                "published_at": util.now_iso(),
                "method": "test",
            }
        )
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "p1-en-test",
            "status": "running",
            "snapshot_hashes": {
                str(row["source_id"]): str(row["content_hash"]) for row in rows
            },
        },
    )
    return run_dir


# ---------------------------------------------------------------------------
# P1-EN-1: English sentence splitting
# ---------------------------------------------------------------------------

class EnglishSentenceSplittingTests(unittest.TestCase):
    def test_two_english_sentences_split_with_exact_offsets(self) -> None:
        text = "In 2024 revenue reached 495.50 billion yuan. Users hit 638 million."
        sentences = audit.split_sentences(text)
        self.assertEqual(len(sentences), 2, sentences)
        self.assertEqual(
            sentences[0]["text"], "In 2024 revenue reached 495.50 billion yuan."
        )
        self.assertEqual(sentences[1]["text"], "Users hit 638 million.")
        # Offsets must address the original text verbatim, not a re-joined copy.
        self.assertEqual((sentences[0]["start"], sentences[0]["end"]), (0, text.index("Users") - 1))
        self.assertEqual(
            (sentences[1]["start"], sentences[1]["end"]),
            (text.index("Users"), len(text)),
        )
        for sentence in sentences:
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])

    def test_decimal_points_are_not_terminators(self) -> None:
        text = "The rate was 3.5 percent. It rose another 0.9% this year."
        self.assertEqual(
            split(text),
            ["The rate was 3.5 percent.", "It rose another 0.9% this year."],
        )

    def test_known_abbreviations_do_not_split(self) -> None:
        abbreviations = (
            "U.S.", "Inc.", "Ltd.", "Co.", "No.", "Fig.", "e.g.", "i.e.",
            "etc.", "Mr.", "Ms.", "Dr.", "St.",
        )
        for abbreviation in abbreviations:
            with self.subTest(abbreviation=abbreviation):
                sentences = split(f"{abbreviation} token stays here. Final one.")
                self.assertEqual(len(sentences), 2, sentences)
                self.assertTrue(
                    sentences[0].startswith(abbreviation), sentences[0]
                )

    def test_us_and_inc_inside_running_text_do_not_split(self) -> None:
        text = "The U.S. market grew. Apple Inc. rose."
        self.assertEqual(split(text), ["The U.S. market grew.", "Apple Inc. rose."])

    def test_domain_email_and_url_do_not_split(self) -> None:
        for token in ("example.com", "a@b.com", "https://x.y/z"):
            with self.subTest(token=token):
                sentences = split(f"Visit {token} for details. Then leave.")
                self.assertEqual(len(sentences), 2, sentences)
                self.assertIn(token, sentences[0])

    def test_dot_followed_by_lowercase_digit_or_closing_bracket_does_not_split(self) -> None:
        cases = {
            "The token a.b stays intact. Then stop.": "The token a.b stays intact.",
            "Chapter 1.2 remains. Done.": "Chapter 1.2 remains.",
            "Shown in (Fig 3.) above. Done.": "Shown in (Fig 3.) above.",
        }
        for text, first in cases.items():
            with self.subTest(text=text):
                sentences = split(text)
                self.assertEqual(len(sentences), 2, sentences)
                self.assertEqual(sentences[0], first)

    def test_ellipsis_splits_once_at_its_last_dot(self) -> None:
        self.assertEqual(split("Wait... What happened?"), ["Wait...", "What happened?"])

    def test_english_exclamation_and_question_marks_still_split(self) -> None:
        text = "Users hit 638 million! Revenue rose? Yes."
        self.assertEqual(
            split(text),
            ["Users hit 638 million!", "Revenue rose?", "Yes."],
        )

    def test_chinese_terminators_unchanged(self) -> None:
        text = "2024年营收495.50亿元，同比增长29.37%。净利5亿元！"
        sentences = audit.split_sentences(text)
        self.assertEqual(len(sentences), 2)
        self.assertIn("495.50", sentences[0]["text"])
        for sentence in sentences:
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])

        spaced = "  开头。第二句；第三句\n"
        spaced_sentences = audit.split_sentences(spaced)
        self.assertEqual([item["text"] for item in spaced_sentences], ["开头。", "第二句；", "第三句"])
        for sentence in spaced_sentences:
            self.assertEqual(spaced[sentence["start"]:sentence["end"]], sentence["text"])

    def test_mixed_chinese_english_splits(self) -> None:
        text = (
            "2024年营收495.50亿元。The U.S. market reached 638 million. 用户达6.38亿人。"
        )
        sentences = audit.split_sentences(text)
        self.assertEqual(len(sentences), 3, sentences)
        self.assertEqual(sentences[0]["text"], "2024年营收495.50亿元。")
        self.assertIn("U.S.", sentences[1]["text"])
        self.assertIn("638 million", sentences[1]["text"])
        self.assertEqual(sentences[2]["text"], "用户达6.38亿人。")
        for sentence in sentences:
            self.assertEqual(text[sentence["start"]:sentence["end"]], sentence["text"])

    def test_english_snapshot_index_slices_are_verbatim(self) -> None:
        snapshot = (
            "The market reached 495.50 billion yuan in 2024. "
            "A second fact says users hit 638 million."
        )
        for entry in audit.build_snapshot_index(snapshot):
            self.assertEqual(snapshot[entry["start"]:entry["end"]], entry["text"])


# ---------------------------------------------------------------------------
# P1-EN-2: English units and unit-less amounts are fact-checkable numbers
# ---------------------------------------------------------------------------

class EnglishUnitTests(unittest.TestCase):
    def test_english_units_are_recognised(self) -> None:
        cases = {
            "worth 495.50 billion yuan": "billion",
            "638 million users": "million",
            "3 trillion dollars": "trillion",
            "up 29.37 percent": "percent",
            "12 bn units": "bn",
            "7 mn users": "mn",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                units = [item["unit"] for item in audit.extract_values(text)]
                self.assertIn(expected, units, audit.extract_values(text))

    def test_unit_word_boundaries_are_enforced(self) -> None:
        # "millions" / "billionaire" must not be truncated to a unit.
        for text in ("638 millions", "5 billionaire", "5 billions"):
            with self.subTest(text=text):
                units = [item["unit"] for item in audit.extract_values(text)]
                self.assertEqual(units, [""], audit.extract_values(text))

    def test_english_amounts_classify_as_fact(self) -> None:
        cases = (
            "In 2024 revenue reached 495.50 billion yuan",
            "Users hit 638 million",
            "The deal was worth 3 trillion dollars",
            "Revenue rose 29.37 percent",
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    audit.classify_sentence(text, [], "paragraph")[0], "fact"
                )

    def test_bare_decimal_or_large_integer_is_fact(self) -> None:
        for text in ("The market reached 495.50", "Users hit 638"):
            with self.subTest(text=text):
                self.assertEqual(
                    audit.classify_sentence(text, [], "paragraph")[0], "fact"
                )

    def test_year_is_still_not_a_fact_number(self) -> None:
        for text in ("In 2024 the market changed", "2024"):
            with self.subTest(text=text):
                self.assertEqual(
                    audit.classify_sentence(text, [], "paragraph")[0], "opinion"
                )

    def test_pure_date_is_not_an_amount(self) -> None:
        for text in ("The filing was made on 20241015", "Report filed 2024.10.31"):
            with self.subTest(text=text):
                self.assertNotEqual(
                    audit.classify_sentence(text, [], "paragraph")[0], "fact"
                )

    def test_chinese_year_amount_regression(self) -> None:
        # The P0 regression: a 4-digit amount with a unit is not a year.
        self.assertEqual(
            audit.classify_sentence("2024年公司营收2024亿元", [], "paragraph")[0],
            "fact",
        )
        self.assertIn(
            "2024", audit.numeric_anchors("2024年公司营收2024亿元")["strong"]
        )


# ---------------------------------------------------------------------------
# P1-EN-3: a multi-fact chunk with a strong anchor is never silently dropped
# ---------------------------------------------------------------------------

class MultiFactSplitTests(unittest.TestCase):
    # Two facts in one sentence; the snapshot holds them too far apart to be one
    # span, so build_claims() must fall back to split_multi_fact().
    PARENT = (
        "The market reached 495.50 billion yuan, "
        "while users hit 638 million in 2024,"
    )
    FILLER = "Only words follow in this background paragraph without any numbers. " * 6
    SNAPSHOT = (
        "The market reached 495.50 billion yuan in 2024. "
        + FILLER
        + " Users hit 638 million in 2024, according to the report."
    )

    def _blocks(self) -> list[dict]:
        return [
            {"kind": "paragraph", "text": self.PARENT, "line": 1, "in_ref": False}
        ]

    def _build(self) -> list[dict]:
        return audit.build_claims(self._blocks(), {}, [], {"s1": self.SNAPSHOT})

    def test_multi_fact_chunks_are_all_kept(self) -> None:
        claims = self._build()
        self.assertEqual(len(claims), 2, claims)
        texts = [claim["text"] for claim in claims]
        self.assertTrue(any("495.50" in text for text in texts), texts)
        self.assertTrue(any("638" in text for text in texts), texts)
        for claim in claims:
            # Every split claim records the sentence it came from.
            self.assertIn("split_from", claim["audit"], claim["audit"])

    def test_opinion_chunk_with_strong_anchor_is_kept(self) -> None:
        """The guard against a future classifier/anchor disagreement."""
        real_classify = audit.classify_sentence
        chunk_text = "The market reached 495.50 billion yuan"

        def fake_classify(text: str, citations: list, block_kind: str = ""):
            if text.strip() == chunk_text:
                return "opinion", "forced opinion (regression simulation)"
            return real_classify(text, citations, block_kind)

        with mock.patch.object(audit, "classify_sentence", side_effect=fake_classify):
            claims = self._build()
        self.assertEqual(len(claims), 2, claims)
        kept = [claim for claim in claims if "495.50" in claim["text"]]
        self.assertEqual(len(kept), 1, claims)
        self.assertEqual(kept[0]["audit"]["kind"], "fact")
        self.assertTrue(kept[0]["audit"].get("split_kept_as_fact"))
        self.assertIn("kept as fact", kept[0]["audit"]["kind_reason"])


# ---------------------------------------------------------------------------
# End-to-end: the reported English report keeps BOTH facts
# ---------------------------------------------------------------------------

class EnglishAuditPipelineTests(unittest.TestCase):
    URL_A = "https://example.com/a"
    URL_B = "https://example.com/b"
    REPORT = (
        "# English Report\n\n"
        "In 2024 the market reached 495.50 billion yuan, up 29.37%[1]. "
        "A second fact says users hit 638 million[2].\n\n"
        "## References\n\n"
        "1. Source A " + URL_A + "\n"
        "2. Source B " + URL_B + "\n"
    )
    SNAPSHOT_A = "The market reached 495.50 billion yuan in 2024, up 29.37% year on year."
    SNAPSHOT_B = "A second fact says users hit 638 million in 2024."

    def test_english_report_keeps_both_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir = make_run(
                tmp,
                {
                    "s1": (self.URL_A, self.SNAPSHOT_A),
                    "s2": (self.URL_B, self.SNAPSHOT_B),
                },
            )
            report = tmp / "report.md"
            report.write_text(self.REPORT, encoding="utf-8")
            summary = audit.audit_report(
                report,
                run_dir,
                config_mod.load_defaults(),
                allow_fetch=False,
                llm_mode="none",
                title="english",
            )
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            verified = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")

            # Two sentences -> two claims.  Before the fix this was one claim
            # and the 495.50 fact was gone with no count and no warning.
            self.assertEqual(len(claims), 2, claims)
            self.assertEqual(summary["claims"], 2, summary)
            texts = [claim["text"] for claim in claims]
            self.assertTrue(any("495.50 billion" in text for text in texts), texts)
            self.assertTrue(any("638 million" in text for text in texts), texts)
            self.assertEqual(
                {claim["unit"] for claim in claims}, {"billion", "million"}
            )
            self.assertEqual(sorted(claim["verdict"] for claim in verified),
                             ["supported", "supported"], verified)
            self.assertEqual(summary["uncited_claims"], [], summary)

    def test_english_report_does_not_emit_a_citation_only_fragment(self) -> None:
        # Markers are written before the period in English; they must stay with
        # their own sentence instead of becoming a "[1] ..." fragment sentence.
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir = make_run(tmp, {"s1": (self.URL_A, self.SNAPSHOT_A),
                                     "s2": (self.URL_B, self.SNAPSHOT_B)})
            report = tmp / "report.md"
            report.write_text(self.REPORT, encoding="utf-8")
            audit.audit_report(
                report, run_dir, config_mod.load_defaults(),
                allow_fetch=False, llm_mode="none", title="english",
            )
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            for claim in claims:
                self.assertFalse(claim["text"].lstrip().startswith(("[", "]")), claim)
            cited = {claim["claim_id"]: (claim["audit"] or {}).get("cited_source_id")
                     for claim in claims}
            self.assertEqual(cited, {"c1": "s1", "c2": "s2"}, claims)

    def test_english_verdicts_are_stable_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            run_dir = make_run(tmp, {"s1": (self.URL_A, self.SNAPSHOT_A),
                                     "s2": (self.URL_B, self.SNAPSHOT_B)})
            report = tmp / "report.md"
            report.write_text(self.REPORT, encoding="utf-8")
            audit.audit_report(report, run_dir, config_mod.load_defaults(),
                               allow_fetch=False, llm_mode="none", title="english")
            summary = json.loads(
                (run_dir / "outputs" / "audit.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary["counts"], {"supported": 2}, summary)


if __name__ == "__main__":
    unittest.main()
