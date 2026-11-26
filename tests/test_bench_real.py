"""Tests for scripts/bench_real.py — the real-report (dev split) scorer.

Everything uses self-built temporary fixtures: the tests must not depend on the
main dataset under ``bench/real/cases/`` (it is produced by another process and
may be absent).  Snapshots are always written with ``write_bytes`` and hashed
over those exact bytes: computing the sha256 after a ``write_text`` would embed
Windows ``\\r\\n`` newlines in the file but not in the hash, which is the trap
this suite exists to pin.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import bench_real  # noqa: E402
import cli  # noqa: E402
import config as config_mod  # noqa: E402
import evidence  # noqa: E402
import util  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

REPORT_A = """# 2024 网络文学观察

2024年中国网络文学市场营收规模达495.5亿元[1]。
2024年中国网络文学市场营收规模达512.8亿元[1]。
上述营收同比增长29.37%[1]。
2024年海外市场营收规模达58.15亿元[2]。

## 参考来源

1. 国家新闻出版署 https://example.org/case-a/s1
2. 中国作家网 https://example.org/case-a/s2
"""

SNAP_A = {
    "s1": ("s1.md", "2024年中国网络文学市场营收规模达495.5亿元，同比增长29.37%。\n".encode("utf-8")),
    "s2": ("s2.md", "2024年海外市场营收规模达58.15亿元，同比下降3.2%。\n".encode("utf-8")),
}

REPORT_B = """# 规模对比

2024年中国网络文学市场营收规模达495.5亿元[1]。
2024年中国网络文学市场营收规模达500.2亿元[2]。

## 参考来源

1. 来源A https://example.org/case-b/s1
2. 来源B https://example.org/case-b/s2
"""

SNAP_B = {
    "s1": ("s1.md", "2024年中国网络文学市场营收规模达495.5亿元。\n".encode("utf-8")),
    "s2": ("s2.md", "2024年中国网络文学市场营收规模达500.2亿元。\n".encode("utf-8")),
}

_SENTENCE_1 = "2024年中国网络文学市场营收规模达495.5亿元"
_SENTENCE_2 = "2024年中国网络文学市场营收规模达512.8亿元"
_SENTENCE_3 = "上述营收同比增长29.37%"
_SENTENCE_4 = "2024年海外市场营收规模达58.15亿元"

GOLD_A = [
    {
        "label_id": "case-a#1",
        "case_id": "case-a",
        "sentence": _SENTENCE_1,
        "expected_verdict": "supported",
        "claim_category": "number",
        "defect_type": "",
        "reason": "快照逐字",
        "annotator": "labeler-a",
        "confidence": "high",
    },
    {
        "label_id": "case-a#2",
        "case_id": "case-a",
        "sentence": _SENTENCE_2,
        "expected_verdict": "not_found",
        "claim_category": "number",
        "defect_type": "number",
        "reason": "快照无 512.8",
        "annotator": "labeler-a",
        "confidence": "high",
    },
    {
        "label_id": "case-a#3",
        "case_id": "case-a",
        "sentence": _SENTENCE_3,
        "expected_verdict": "supported",
        "claim_category": "statement",
        "defect_type": "",
        "reason": "快照有同比",
        "annotator": "labeler-b",
        "confidence": "high",
    },
    {
        "label_id": "case-a#4",
        "case_id": "case-a",
        "sentence": _SENTENCE_4,
        "expected_verdict": "supported",
        "claim_category": "citation",
        "defect_type": "",
        "reason": "第二来源逐字",
        "annotator": "labeler-b",
        "confidence": "high",
    },
]

# labeler-a file used to force a gate failure: the first sentence is really
# supported by the audit but is labelled as a defect, so recall is only 1/2.
STRICT_A = [
    {
        "label_id": "strict#1",
        "case_id": "case-a",
        "sentence": _SENTENCE_1,
        "expected_verdict": "contradicted",
        "claim_category": "number",
    },
    {
        "label_id": "strict#2",
        "case_id": "case-a",
        "sentence": _SENTENCE_2,
        "expected_verdict": "not_found",
        "claim_category": "number",
    },
]


def _jsonl_bytes(rows: list[dict]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


def build_case(
    root: Path,
    case_id: str,
    *,
    report: str = REPORT_A,
    snapshots: dict[str, tuple[str, bytes]] | None = None,
    labels: dict[str, list[dict]] | None = None,
    expect_conflict: bool | None = False,
    reported_urls: dict[str, str] | None = None,
) -> Path:
    """Create a valid ``bench/real/cases/<case_id>/`` fixture offline.

    ``snapshots`` maps ``source_id -> (relative filename, exact bytes)``; those
    bytes are written with :meth:`Path.write_bytes` and the ``content_hash`` is
    taken over the same bytes, so a Windows newline translation can never make
    the fixture internally inconsistent.
    """
    snapshots = SNAP_A if snapshots is None else snapshots
    case_dir = root / case_id
    (case_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    sources: list[dict] = []
    provenance: list[dict] = []
    for index, (source_id, (filename, data)) in enumerate(snapshots.items(), 1):
        rel = f"snapshots/{filename}"
        (case_dir / rel).write_bytes(data)
        url = (reported_urls or {}).get(source_id) or f"https://example.org/{case_id}/{source_id}"
        digest = util.sha256_bytes(bench_real._normalise_snapshot_bytes(data))
        sources.append(
            {
                "source_id": source_id,
                "url": url,
                "final_url": url,
                "final_url_source": "assumed",
                "fetched_at": "2026-11-01T00:00:00+08:00",
                "status": 200,
                "status_source": "http",
                "content_hash": digest,
                "snapshot_path": rel,
                "title": f"{case_id}/{source_id}",
                "publisher": None,
                # None keeps the freshness window from turning controls stale.
                "published_at": None,
                "method": "fixture",
                "content_type": "text/plain",
                "bytes": len(data),
            }
        )
        provenance.append(
            {
                "marker": f"[{index}]",
                "source_id": source_id,
                "url": url,
                "fetched_at": "2026-11-01T00:00:00+08:00",
                "snapshot": rel,
                "snapshot_sha256": digest,
            }
        )
    meta = {
        "case_id": case_id,
        "title": case_id,
        "domain": "fixture",
        "language": "zh",
        "split": "dev",
        "expect_conflict": expect_conflict,
        "created_at": "2026-11-26",
        "sources": provenance,
    }
    (case_dir / "case.json").write_bytes(
        json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    )
    (case_dir / "report.md").write_bytes(report.encode("utf-8"))
    (case_dir / "sources.jsonl").write_bytes(_jsonl_bytes(sources))
    if labels:
        (case_dir / "labels").mkdir(exist_ok=True)
        for mode, rows in labels.items():
            (case_dir / "labels" / f"{mode}.jsonl").write_bytes(_jsonl_bytes(rows))
    return case_dir


def attach_run(
    case: dict, claims: list[dict], *, conflict_count: int = 0
) -> dict:
    """Inject a fake ``run_case`` result so metric math is deterministic."""
    case = dict(case)
    case["run"] = {
        "claims": claims,
        "conflicts": {
            "count": conflict_count,
            "conflicts": [{"kind": "same_metric_conflict"}] * conflict_count,
            "loose_count": 0,
            "loose_groups": [],
        },
        "conflict_count": conflict_count,
    }
    return case


def claim(claim_id: str, text: str, verdict: str) -> dict:
    return {
        "claim_id": claim_id,
        "text": text,
        "verdict": verdict,
        "quote": None,
        "source_id": None,
    }


def label(label_id: str, sentence: str, expected: str, **extra) -> dict:
    row = {"label_id": label_id, "sentence": sentence, "expected_verdict": expected}
    row.update(extra)
    return row


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vr-bench-real-test-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.config = config_mod.load_defaults()


# ---------------------------------------------------------------------------
# 1) Sentence normalisation + matching
# ---------------------------------------------------------------------------

class NormalizeSentenceTests(unittest.TestCase):
    def test_removes_citation_markers(self) -> None:
        self.assertEqual(
            bench_real.normalize_sentence("2024年营收达495.5亿元[1]。"),
            "2024年营收达495.5亿元",
        )
        self.assertEqual(
            bench_real.normalize_sentence("数据[1,2]、[3]均来自同一来源【4】"),
            "数据、均来自同一来源",
        )

    def test_collapses_whitespace(self) -> None:
        self.assertEqual(
            bench_real.normalize_sentence("  2024 \u3000年  营收达 495.5 亿元 "),
            "2024 年 营收达 495.5 亿元",
        )

    def test_strips_edge_punctuation(self) -> None:
        self.assertEqual(
            bench_real.normalize_sentence("……营收增长30%，！"),
            "营收增长30%",
        )
        self.assertEqual(
            bench_real.normalize_sentence("“营收增长 30%”"),
            "营收增长 30%",
        )


class MatchLabelsTests(unittest.TestCase):
    def test_exact_match_after_normalisation(self) -> None:
        claims = [claim("c1", "2024 年营收规模达到 495.5 亿元[1]。", "supported")]
        labels = [label("l1", "2024 年营收规模达到 495.5 亿元。", "supported")]
        matched = bench_real.match_labels(claims, labels)
        self.assertEqual(set(matched), {"l1"})
        self.assertIs(matched["l1"], claims[0])
        detail = bench_real.match_labels_detailed(claims, labels)
        self.assertEqual(detail[0]["method"], "exact")

    def test_containment_match(self) -> None:
        claims = [
            claim(
                "c1",
                "2024年营收规模达到495.5亿元，同比增长8.2%",
                "supported",
            )
        ]
        labels = [label("l1", "2024年营收规模达到495.5亿元", "supported")]
        detail = bench_real.match_labels_detailed(claims, labels)
        self.assertEqual(detail[0]["method"], "contains")
        self.assertEqual(set(bench_real.match_labels(claims, labels)), {"l1"})

    def test_fuzzy_match_at_threshold(self) -> None:
        base = "2024年中国网络文学市场营收规模达到495.5亿元"
        claims = [claim("c1", "2024年中国网络文学市场营收规模达到495.6亿元", "supported")]
        labels = [label("l1", base, "supported")]
        detail = bench_real.match_labels_detailed(claims, labels)
        self.assertEqual(detail[0]["method"], "fuzzy")
        self.assertGreaterEqual(detail[0]["score"], bench_real.MATCH_THRESHOLD)

    def test_below_threshold_is_unmatched(self) -> None:
        claims = [claim("c1", "营收暴跌且与主题毫无关系", "not_found")]
        labels = [label("l1", "2024年中国网络文学市场营收规模达到495.5亿元", "supported")]
        self.assertEqual(bench_real.match_labels_detailed(claims, labels), [])
        self.assertEqual(bench_real.match_labels(claims, labels), {})

    def test_one_to_one_never_reuses_a_claim(self) -> None:
        claims = [claim("c1", "同一句话", "supported")]
        labels = [label("l1", "同一句话", "supported"), label("l2", "同一句话。", "supported")]
        matched = bench_real.match_labels(claims, labels)
        self.assertEqual(len(matched), 1)
        self.assertIn("l1", matched)
        self.assertNotIn("l2", matched)

    def test_fuzzy_prefers_higher_similarity(self) -> None:
        base = "2024年中国网络文学市场营收规模达到495.5亿元"
        claims = [
            claim("c1", "2024年中国网络文学市场营收规模达到495.6亿元", "supported"),
            claim("c2", "2024年中国网络文学市场营收规模达到495.5亿万元", "supported"),
        ]
        labels = [label("l1", base, "supported")]
        detail = bench_real.match_labels_detailed(claims, labels)
        self.assertEqual(detail[0]["claim"]["claim_id"], "c2")

    def test_match_labels_returns_label_id_to_claim(self) -> None:
        claims = [claim("c1", "甲句话", "supported"), claim("c2", "乙句话", "supported")]
        labels = [label("l1", "甲句话", "supported"), label("l2", "乙句话", "supported")]
        matched = bench_real.match_labels(claims, labels)
        self.assertEqual({key: value["claim_id"] for key, value in matched.items()},
                         {"l1": "c1", "l2": "c2"})


# ---------------------------------------------------------------------------
# 2) load_case validation
# ---------------------------------------------------------------------------

class LoadCaseTests(TempDirTestCase):
    def test_loads_valid_case_and_recomputes_hashes(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        case = bench_real.load_case(case_dir)
        self.assertEqual(case["case_id"], "case-a")
        self.assertEqual(case["split"], "dev")
        self.assertFalse(case["expect_conflict"])
        self.assertEqual(len(case["sources"]), 2)
        self.assertEqual(set(case["snapshot_hashes"]), {"s1", "s2"})
        self.assertEqual(case["snapshot_hashes"]["s1"], util.sha256_bytes(SNAP_A["s1"][1]))
        self.assertEqual(case["warnings"], [])

    def test_hash_is_over_written_bytes_not_reencoded_newlines(self) -> None:
        # CRLF bytes are normalised to LF before hashing, so the same snapshot
        # validates no matter how git checked the dataset out.
        data = b"line one\r\nline two\nline three\r\n"
        normalised = b"line one\nline two\nline three\n"
        case_dir = build_case(
            self.tmp,
            "case-crlf",
            report=REPORT_A,
            snapshots={"s1": ("s1.md", data), "s2": ("s2.md", SNAP_A["s2"][1])},
        )
        case = bench_real.load_case(case_dir)
        self.assertEqual(case["snapshot_bytes"]["s1"], normalised)
        self.assertEqual(case["snapshot_hashes"]["s1"], util.sha256_bytes(normalised))

    def test_missing_case_json_raises(self) -> None:
        case_dir = self.tmp / "case-x"
        case_dir.mkdir()
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("case.json", str(ctx.exception))

    def test_missing_report_raises(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        (case_dir / "report.md").unlink()
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("report.md", str(ctx.exception))

    def test_missing_sources_raises(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        (case_dir / "sources.jsonl").unlink()
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("sources.jsonl", str(ctx.exception))

    def test_wrong_content_hash_raises(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        (case_dir / "snapshots" / "s1.md").write_bytes(b"tampered bytes")
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("content_hash", str(ctx.exception))

    def test_snapshot_path_escape_raises(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        rows = [json.loads(line) for line in (case_dir / "sources.jsonl").read_text(encoding="utf-8").splitlines()]
        rows[0]["snapshot_path"] = "../../evil.md"
        (case_dir / "sources.jsonl").write_bytes(_jsonl_bytes(rows))
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("snapshots/", str(ctx.exception))

    def test_case_json_provenance_mismatch_raises(self) -> None:
        case_dir = build_case(self.tmp, "case-a")
        meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
        meta["sources"][0]["snapshot_sha256"] = "sha256:" + "0" * 64
        (case_dir / "case.json").write_bytes(json.dumps(meta).encode("utf-8"))
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.load_case(case_dir)
        self.assertIn("snapshot_sha256", str(ctx.exception))

    def test_labels_are_not_required_to_load(self) -> None:
        case_dir = build_case(self.tmp, "case-a")  # no labels/ at all
        case = bench_real.load_case(case_dir)
        self.assertEqual(case["case_id"], "case-a")


# ---------------------------------------------------------------------------
# 3) run_case: offline temp run + evidence anchor
# ---------------------------------------------------------------------------

class RunCaseTests(TempDirTestCase):
    def test_runs_offline_and_anchors_the_manifest(self) -> None:
        case_dir = build_case(self.tmp, "case-a", labels={"gold": GOLD_A})
        case = bench_real.load_case(case_dir)
        run_dir = self.tmp / "runs"
        result = bench_real.run_case(case, self.config, workdir=run_dir)

        self.assertEqual(result["case_id"], "case-a")
        self.assertEqual(result["claim_count"], 4)
        verdicts = result["verdict_counts"]
        self.assertEqual(verdicts.get("not_found"), 1)
        self.assertGreaterEqual(verdicts.get("supported", 0), 1)
        self.assertEqual(result["evidence"]["ok"], True)

        produced = run_dir / "case-a"
        self.assertTrue((produced / "claims" / "claims.verified.jsonl").is_file())
        self.assertTrue((produced / "outputs" / "conflicts.json").is_file())
        # sources.jsonl is copied byte-for-byte and never rewritten.
        self.assertEqual(
            (produced / "sources.jsonl").read_bytes(), (case_dir / "sources.jsonl").read_bytes()
        )
        manifest = json.loads((produced / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["run_id"], "case-a")
        self.assertEqual(manifest["schema"], "veriresearch.run.v1")
        self.assertEqual(
            manifest["snapshot_hashes"],
            {"s1": util.sha256_bytes(SNAP_A["s1"][1]), "s2": util.sha256_bytes(SNAP_A["s2"][1])},
        )
        self.assertEqual(
            manifest["sources_sha256"],
            util.sha256_bytes((produced / "sources.jsonl").read_bytes()),
        )
        # The run folder is a real evidence pack: recomputed root + checks pass.
        anchor = evidence.verify_pack(produced)
        self.assertTrue(anchor["ok"], anchor["errors"])
        self.assertTrue(anchor["checks"]["sources_sha256"])
        self.assertTrue(anchor["checks"]["manifest_snapshots"])

    def test_detects_cross_source_conflict(self) -> None:
        case_dir = build_case(
            self.tmp, "case-b", report=REPORT_B, snapshots=SNAP_B, expect_conflict=True
        )
        case = bench_real.load_case(case_dir)
        result = bench_real.run_case(case, self.config)
        self.assertGreaterEqual(result["conflict_count"], 1)
        self.assertTrue(result["conflicts"]["conflicts"])

    def test_snapshot_bytes_are_copied_verbatim(self) -> None:
        data = b"line one\r\nline two\n"
        report = """# CRLF

2024年中国网络文学市场营收规模达495.5亿元[1]。

## 参考来源

1. A https://example.org/case-crlf/s1
"""
        case_dir = build_case(
            self.tmp,
            "case-crlf",
            report=report,
            snapshots={"s1": ("s1.md", data)},
        )
        case = bench_real.load_case(case_dir)
        run_dir = self.tmp / "runs"
        bench_real.run_case(case, self.config, workdir=run_dir)
        self.assertEqual(
            (run_dir / "case-crlf" / "snapshots" / "s1.md").read_bytes(),
            bench_real._normalise_snapshot_bytes(data),
        )

    def test_workdir_pointing_at_the_dataset_is_rejected(self) -> None:
        # run_case deletes/recreates its run folder; a workdir that is (inside)
        # the frozen case directory must be refused instead of wiping the dataset.
        case_dir = build_case(self.tmp, "case-a")
        case = bench_real.load_case(case_dir)
        with self.assertRaises(bench_real.BenchDataError) as ctx:
            bench_real.run_case(case, self.config, workdir=case_dir)
        self.assertIn("workdir", str(ctx.exception))
        with self.assertRaises(bench_real.BenchDataError):
            bench_real.run_case(case, self.config, workdir=case_dir / "nested")
        self.assertTrue((case_dir / "case.json").is_file())


# ---------------------------------------------------------------------------
# 4) Metric math
# ---------------------------------------------------------------------------

MATH_CASE_LABELS = [
    label("m1", "2024年营收达到100亿元", "supported", claim_category="number"),
    label("m2", "2024年营收增长20%", "supported", claim_category="number"),
    label("m3", "2024年净利润为30亿元", "not_found", claim_category="number"),
    label("m4", "2024年营收同比下降5%", "contradicted", claim_category="period"),
    label("m5", "预计2025年营收将增长", "inference", claim_category="statement"),
    label("m6", "2024年海外营收为8亿元", "stale", claim_category="scope"),
    label("m7", "2024年用户规模为1亿人", "supported"),
]

MATH_CASE_CLAIMS = [
    claim("c1", "2024年营收达到100亿元", "supported"),
    claim("c2", "2024年营收增长20%", "contradicted"),
    claim("c3", "2024年净利润为30亿元", "not_found"),
    claim("c4", "2024年营收同比下降5%", "supported"),
    claim("c5", "预计2025年营收将增长", "inference"),
    claim("c7", "2024年用户规模为1亿人", "supported"),
    # no claim for m6 -> unmatched
]


class ScoreMathTests(TempDirTestCase):
    def _math_case(self) -> dict:
        case_dir = build_case(self.tmp, "math", labels={"gold": MATH_CASE_LABELS})
        case = bench_real.load_case(case_dir)
        return attach_run(case, MATH_CASE_CLAIMS)

    def test_metric_math_hand_computed(self) -> None:
        result = bench_real.score([self._math_case()], "gold")
        # 7 labels: 1 inference, 3 defects (m3/m4/m6), 3 controls (m1/m2/m7).
        self.assertEqual(result["n_labels"], 7)
        self.assertEqual(result["n_inference"], 1)
        self.assertEqual(result["n_scored"], 6)
        self.assertEqual(result["n_defects"], 3)
        self.assertEqual(result["n_controls"], 3)
        self.assertEqual(result["n_matched"], 6)
        # coverage 6/7; scored-only coverage 5/6.
        self.assertAlmostEqual(result["label_coverage"], 0.8571)
        self.assertAlmostEqual(result["label_coverage_scored"], 0.8333)
        # defects found: only m3 (not_found) -> 1/3.
        self.assertAlmostEqual(result["unsafe_recall"], 0.3333)
        # controls not clean: m2 judged contradicted -> 1/3.
        self.assertAlmostEqual(result["false_alarm_rate"], 0.3333)
        # exact: m1, m3, m7 -> 3/6.
        self.assertAlmostEqual(result["exact_accuracy"], 0.5)
        self.assertEqual(
            result["counts"],
            {
                "matched": 6,
                "defects_found": 1,
                "controls_clean": 2,
                "exact": 3,
                "conflict_correct": 1,  # expect_conflict=False, no conflict found
            },
        )
        self.assertEqual(result["n_cases"], 1)
        self.assertEqual(result["conflict_case_accuracy"], 1.0)  # expect_conflict=False, no conflict

    def test_per_class_and_confusion_matrix(self) -> None:
        result = bench_real.score([self._math_case()], "gold")
        supported = result["per_class"]["supported"]
        self.assertEqual(supported["support"], 3)  # m1, m2, m7
        self.assertEqual(supported["predicted"], 3)  # m1, m4, m7
        self.assertAlmostEqual(supported["precision"], 0.6667)  # 2/3
        self.assertAlmostEqual(supported["recall"], 0.6667)
        self.assertAlmostEqual(supported["f1"], 0.6667)
        self.assertAlmostEqual(result["per_class"]["not_found"]["f1"], 1.0)
        self.assertAlmostEqual(result["per_class"]["contradicted"]["precision"], 0.0)
        matrix = result["confusion_matrix"]
        self.assertEqual(matrix["supported"]["supported"], 2)
        self.assertEqual(matrix["supported"]["contradicted"], 1)
        self.assertEqual(matrix["contradicted"]["supported"], 1)
        self.assertEqual(matrix["stale"][bench_real.UNMATCHED], 1)
        self.assertNotIn("inference", matrix)

    def test_category_metrics_hand_computed(self) -> None:
        result = bench_real.score([self._math_case()], "gold")
        categories = result["category_metrics"]
        self.assertEqual(
            list(categories),
            ["number", "period", "scope", "statement", "uncategorized"],
        )
        number = categories["number"]
        self.assertEqual(number["n_scored"], 3)
        self.assertEqual(number["n_defects"], 1)
        self.assertEqual(number["n_controls"], 2)
        self.assertAlmostEqual(number["unsafe_recall"], 1.0)  # m3 found
        self.assertAlmostEqual(number["false_alarm_rate"], 0.5)  # m2 false alarm
        self.assertAlmostEqual(number["exact_accuracy"], 0.6667)
        self.assertAlmostEqual(categories["period"]["unsafe_recall"], 0.0)  # m4 missed
        self.assertAlmostEqual(categories["scope"]["unsafe_recall"], 0.0)  # m6 unmatched
        self.assertEqual(categories["statement"]["n_inference"], 1)
        self.assertEqual(categories["statement"]["n_scored"], 0)
        self.assertAlmostEqual(categories["uncategorized"]["exact_accuracy"], 1.0)  # m7

    def test_coverage_and_unmatched_label_list(self) -> None:
        result = bench_real.score([self._math_case()], "gold")
        self.assertAlmostEqual(result["label_coverage"], 0.8571)
        unmatched = {item["label_id"] for item in result["unmatched_labels"]}
        self.assertEqual(unmatched, {"m6"})
        self.assertIn(
            {"label_id": "m6", "case_id": "math", "sentence": "2024年海外营收为8亿元",
             "expected_verdict": "stale", "claim_category": "scope"},
            result["unmatched_labels"],
        )
        disagree = {item["label_id"] for item in result["disagreements"]}
        self.assertEqual(disagree, {"m2", "m4", "m6"})
        unmatched_record = next(item for item in result["disagreements"] if item["label_id"] == "m6")
        self.assertFalse(unmatched_record["matched"])
        self.assertIsNone(unmatched_record["actual"])

    def test_zero_defect_denominator_convention(self) -> None:
        rows = [
            label("z1", "句子一", "supported"),
            label("z2", "句子二", "supported"),
        ]
        case_dir = build_case(self.tmp, "only-controls", labels={"gold": rows})
        case = attach_run(
            bench_real.load_case(case_dir),
            [claim("c1", "句子一", "supported"), claim("c2", "句子二", "supported")],
        )
        result = bench_real.score([case], "gold")
        self.assertEqual(result["n_defects"], 0)
        self.assertEqual(result["n_controls"], 2)
        # Convention from scripts/bench.py: no defect to miss -> recall 1.0.
        self.assertEqual(result["unsafe_recall"], 1.0)
        self.assertEqual(result["false_alarm_rate"], 0.0)
        self.assertEqual(result["exact_accuracy"], 1.0)
        self.assertNotIn("contradicted", result["per_class"])

    def test_zero_control_denominator_convention(self) -> None:
        rows = [
            label("d1", "句子一", "not_found"),
            label("d2", "句子二", "contradicted"),
        ]
        case_dir = build_case(self.tmp, "only-defects", labels={"gold": rows})
        case = attach_run(
            bench_real.load_case(case_dir),
            [claim("c1", "句子一", "not_found"), claim("c2", "句子二", "contradicted")],
        )
        result = bench_real.score([case], "gold")
        self.assertEqual(result["n_controls"], 0)
        self.assertEqual(result["n_defects"], 2)
        self.assertEqual(result["false_alarm_rate"], 0.0)
        self.assertEqual(result["unsafe_recall"], 1.0)

    def test_empty_labels_file_keeps_case_but_yields_zero_labels(self) -> None:
        case_dir = build_case(self.tmp, "empty", labels={"gold": []})
        case = attach_run(bench_real.load_case(case_dir), [])
        result = bench_real.score([case], "gold")
        self.assertEqual(result["n_cases"], 1)
        self.assertEqual(result["n_labels"], 0)
        self.assertEqual(result["label_coverage"], 0.0)
        self.assertEqual(result["exact_accuracy"], 0.0)

    def test_missing_labels_file_skips_case_with_stderr_warning(self) -> None:
        case_dir = build_case(self.tmp, "unlabelled")  # no labels/ dir
        case = bench_real.load_case(case_dir)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = bench_real.score([case], "gold")
        self.assertEqual(result["n_cases"], 0)
        self.assertEqual(result["n_cases_skipped"], 1)
        self.assertEqual(result["skipped_cases"][0]["case_id"], "unlabelled")
        warning = stderr.getvalue()
        self.assertIn("unlabelled", warning)
        self.assertIn("跳过", warning)

    def test_kappa_from_two_annotators(self) -> None:
        sentences = ["句子一", "句子二", "句子三", "句子四"]
        first = [
            label("a1", sentences[0], "supported"),
            label("a2", sentences[1], "supported"),
            label("a3", sentences[2], "not_found"),
            label("a4", sentences[3], "contradicted"),
        ]
        second = [
            label("b1", sentences[0], "supported"),
            label("b2", sentences[1], "contradicted"),
            label("b3", sentences[2], "not_found"),
            label("b4", sentences[3], "contradicted"),
        ]
        case_dir = build_case(
            self.tmp,
            "kappa",
            labels={"gold": first, "labeler-a": first, "labeler-b": second},
        )
        case = attach_run(bench_real.load_case(case_dir), [])
        result = bench_real.score([case], "gold")
        # po = 3/4, pe = 5/16 -> kappa = 7/16 / 11/16 = 0.6364
        self.assertAlmostEqual(result["kappa"], 0.6364)
        self.assertEqual(result["kappa_n"], 4)

    def test_conflict_case_accuracy_ignores_unlabelled_cases(self) -> None:
        cases = []
        for case_id, expect, predicted in (
            ("conf-1", True, 1),
            ("conf-2", False, 0),
            ("conf-3", False, 2),
            ("conf-4", None, 5),
        ):
            case_dir = build_case(self.tmp, case_id, expect_conflict=expect, labels={"gold": []})
            cases.append(attach_run(bench_real.load_case(case_dir), [], conflict_count=predicted))
        result = bench_real.score(cases, "gold")
        self.assertEqual(result["n_conflict_cases"], 3)
        self.assertAlmostEqual(result["conflict_case_accuracy"], 0.6667)
        self.assertEqual(result["counts"]["conflict_correct"], 2)
        self.assertIsNone(result["cases"][3]["conflict_expected"])


# ---------------------------------------------------------------------------
# 5) CLI: exit codes, pure-JSON stdout, gate
# ---------------------------------------------------------------------------

class CliTests(TempDirTestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = bench_real.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_success_returns_zero(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A, "labeler-a": STRICT_A})
        code, stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("unsafe_recall", stdout)
        self.assertIn("dev split", stdout)

    def test_cli_gate_failure_returns_one(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A, "labeler-a": STRICT_A})
        code, stdout, stderr = self._capture(
            [
                "--cases-dir", str(cases_root), "--labels", "labeler-a",
                "--min-unsafe-recall", "0.6",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("BENCH-REAL FAILED", stderr)
        self.assertIn("unsafe_recall", stderr)
        self.assertIn("unsafe_recall", stdout)  # scorecard still printed

    def test_cli_missing_cases_dir_returns_two(self) -> None:
        code, stdout, stderr = self._capture(
            ["--cases-dir", str(self.tmp / "does-not-exist"), "--labels", "gold"]
        )
        self.assertEqual(code, 2)
        self.assertIn("数据错误", stderr)
        self.assertEqual(stdout, "")

    def test_cli_corrupt_case_returns_two(self) -> None:
        cases_root = self.tmp / "cases"
        case_dir = build_case(cases_root, "case-a", labels={"gold": GOLD_A})
        (case_dir / "snapshots" / "s1.md").write_bytes(b"corrupted after freeze")
        code, _stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold"]
        )
        self.assertEqual(code, 2)
        self.assertIn("数据错误", stderr)
        self.assertIn("content_hash", stderr)

    def test_cli_without_any_labels_returns_two(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"labeler-a": STRICT_A})
        code, _stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold"]
        )
        self.assertEqual(code, 2)
        self.assertIn("跳过 case case-a", stderr)
        self.assertIn("没有任何可评分的标注", stderr)

    def test_json_stdout_is_pure_and_contains_chinese(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A})
        code, stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold", "--json"]
        )
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)  # the ONLY thing on stdout
        self.assertEqual(payload["split"], "dev")
        self.assertEqual(payload["labels_mode"], "gold")
        self.assertTrue(payload["boundary"])
        self.assertEqual(payload["n_labels"], 4)
        # ensure_ascii=False: the Chinese report sentences travel as UTF-8.
        self.assertTrue(
            any("\u4e00" <= character <= "\u9fff" for character in stdout),
            stdout[:200],
        )

    def test_missing_label_case_skipped_and_json_stays_pure(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A})
        build_case(cases_root, "case-b", report=REPORT_B, snapshots=SNAP_B)
        code, stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold", "--json"]
        )
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["n_cases"], 1)
        self.assertEqual(payload["n_cases_skipped"], 1)
        self.assertEqual(payload["skipped_cases"][0]["case_id"], "case-b")
        self.assertIn("跳过 case case-b", stderr)

    def test_json_verbose_keeps_table_on_stderr(self) -> None:
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A})
        code, stdout, stderr = self._capture(
            ["--cases-dir", str(cases_root), "--labels", "gold", "--json", "--verbose"]
        )
        self.assertEqual(code, 0, stderr)
        json.loads(stdout)
        self.assertIn("Real-report benchmark", stderr)
        self.assertIn("效力边界", stderr)

    def test_cli_dispatches_bench_real_subcommand(self) -> None:
        self.assertIn("bench-real", cli._usage())
        cases_root = self.tmp / "cases"
        build_case(cases_root, "case-a", labels={"gold": GOLD_A})
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(
                ["bench-real", "--cases-dir", str(cases_root), "--labels", "gold", "--json"]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["n_labels"], 4)


if __name__ == "__main__":
    unittest.main()
