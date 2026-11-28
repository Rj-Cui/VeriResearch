"""Regression tests for the P0 defects fixed in the 2026-11 audit patch.

One test class per P0; each test encodes the *attack* or the *contract* that
used to fail, so a future regression cannot silently come back.

P0-1 fetch: redirect hops are re-validated (SSRF via 302)
P0-2 verify: a quote must be a verbatim substring to count as "exact"
P0-3 verify: the manifest hash anchor participates in the evidence level
P0-4 llm_verify: V3 needs a freshly verified V2 chain
P0-5 audit/run: one exit-code gate, "cannot audit" is 2
P0-6 audit: 4-digit amounts with a unit are not years
P0-7 audit: --run must not overwrite a research run
"""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import fetch  # noqa: E402
import llm_verify  # noqa: E402
import run as run_mod  # noqa: E402
import util  # noqa: E402
import verify  # noqa: E402

CONFIG = config_mod.load_defaults()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def make_run(root: Path, snapshot: str, *, anchor: bool = True,
             sources_sha256: bool = False) -> Path:
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    (run_dir / "claims").mkdir(exist_ok=True)
    (run_dir / "outputs").mkdir(exist_ok=True)
    (run_dir / "snapshots" / "s1.md").write_text(snapshot, encoding="utf-8")
    content_hash = util.sha256_bytes(snapshot.encode("utf-8"))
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
    manifest: dict = {"run_id": "p0-test", "status": "running"}
    if anchor:
        manifest["snapshot_hashes"] = {"s1": content_hash}
    if sources_sha256:
        manifest["sources_sha256"] = util.sha256_bytes(
            (run_dir / "sources.jsonl").read_bytes()
        )
    util.write_json(run_dir / "manifest.json", manifest)
    return run_dir


def write_report(root: Path, body: str) -> Path:
    report = root / "report.md"
    report.write_text(body, encoding="utf-8")
    return report


def write_claims(run_dir: Path, claims: list[dict]) -> None:
    util.write_jsonl(run_dir / "claims" / "claims.jsonl", claims)


def make_claim(text: str, quote: str, **kw) -> dict:
    return helpers.make_claim(text, quote, **kw)


def verified_rows(run_dir: Path) -> list[dict]:
    return util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")


def audit_json(run_dir: Path) -> dict:
    return json.loads((run_dir / "outputs" / "audit.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# P0-6: 1900-2099 amounts with a unit are not years
# ---------------------------------------------------------------------------

class YearLikeNumberTests(unittest.TestCase):
    SENTENCE = "2024 年公司营收 2024 亿元"

    def test_unit_bearing_number_is_not_a_year(self) -> None:
        values = audit.extract_values(self.SENTENCE)
        amounts = [item for item in values if item["unit"] == "亿元"]
        self.assertEqual(len(amounts), 1)
        self.assertFalse(amounts[0]["year_like"])
        self.assertIn("2024", audit.numeric_anchors(self.SENTENCE)["strong"])
        self.assertEqual(
            audit.classify_sentence(self.SENTENCE, [], "paragraph")[0], "fact"
        )

    def test_vehicle_count_is_a_number_not_a_year(self) -> None:
        self.assertIn("2023", audit.numeric_anchors("2023 年销量 2023 万辆")["strong"])

    def test_end_to_end_claim_is_not_dropped(self) -> None:
        snapshot = "2024年公司营收2024亿元。"
        report_body = (
            "# 简报\n\n2024 年公司营收 2024 亿元[1]。\n\n"
            "## 参考来源\n\n1. 年报 https://example.org/a\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = make_run(root, snapshot, anchor=True)
            report = write_report(root, report_body)
            audit.audit_report(report, run_dir, CONFIG, allow_fetch=False, llm_mode="none")
            claims = util.read_jsonl(run_dir / "claims" / "claims.jsonl")
            # The sentence must still produce a claim...
            self.assertEqual(len(claims), 1, claims)
            # ...and it must be verified against the snapshot instead of being
            # silently classified as "opinion".
            rows = verified_rows(run_dir)
            self.assertEqual(rows[0]["verdict"], "supported", rows[0])
            self.assertEqual(rows[0]["quote_match"], "exact")


# ---------------------------------------------------------------------------
# P0-2: fuzzy quotes are not "exact" and not "supported"
# ---------------------------------------------------------------------------

class FuzzyQuoteTests(unittest.TestCase):
    SNAPSHOT = (
        "公司2024年实现营业收入100亿元，同比增长10%，净利润20亿元，员工总数5000人，"
        "研发投入30亿元，市场份额提升至15%，海外收入达到12亿元，同比增长8%，"
        "经营活动现金流净额为18亿元，资产负债率下降至42%，全年新增客户1200家，"
        "研发人员占比提升至35%，授权专利累计达到860项，供应链合作伙伴超过300家。"
    )

    def _verify(self, claim_text: str, quote: str, value: float = 100) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp), self.SNAPSHOT)
            write_claims(
                run_dir,
                [make_claim(claim_text, quote, value=value, unit="亿元", period="2024")],
            )
            verify.verify_all(run_dir, CONFIG)
            return verified_rows(run_dir)[0]

    def test_verbatim_slice_is_exact_and_supported(self) -> None:
        quote = "2024年实现营业收入100亿元，同比增长10%"
        row = self._verify("2024年营业收入100亿元，同比增长10%", quote)
        self.assertEqual(row["quote_match"], "exact", row)
        self.assertEqual(row["verdict"], "supported", row)

    def test_inserted_sentence_is_not_supported(self) -> None:
        # A real paragraph plus one forged clause: the best window ratio stays
        # above 0.9, but the quote is no longer a verbatim slice.
        forged = self.SNAPSHOT.replace(
            "净利润20亿元", "净利润20亿元，另据内部消息净利润500亿元"
        )
        row = self._verify(
            "2024年营业收入100亿元，净利润500亿元",
            forged,
        )
        self.assertEqual(row["quote_match"], "fuzzy", row)
        self.assertNotEqual(row["verdict"], "supported", row)
        self.assertEqual(row["evidence_level"], "V1", row)

    def test_one_changed_digit_is_not_exact(self) -> None:
        altered = self.SNAPSHOT.replace("营业收入100亿元", "营业收入900亿元")
        row = self._verify("2024年营业收入900亿元", altered, value=900)
        self.assertEqual(row["quote_match"], "fuzzy", row)
        self.assertNotEqual(row["verdict"], "supported", row)
        self.assertIn("not a verbatim substring", row["notes"])


# ---------------------------------------------------------------------------
# P0-3: the manifest anchor participates in the evidence level
# ---------------------------------------------------------------------------

class AnchorLevelTests(unittest.TestCase):
    SNAPSHOT = "2024年公司营收达10亿元。"

    def _verify(self, **kwargs) -> tuple[dict, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp), self.SNAPSHOT, **kwargs)
            write_claims(
                run_dir,
                [make_claim("2024年公司营收达10亿元", self.SNAPSHOT, value=10,
                            unit="亿元", period="2024")],
            )
            summary = verify.verify_all(run_dir, CONFIG)
            return summary, verified_rows(run_dir)[0]

    def test_anchored_ledger_gives_v2(self) -> None:
        summary, row = self._verify(anchor=True, sources_sha256=True)
        self.assertEqual(row["evidence_level"], "V2", row["notes"])
        self.assertEqual(summary["manifest_anchors"]["anchored"], ["s1"])
        self.assertTrue(summary["manifest_anchors"]["sources_sha256_ok"])

    def test_missing_manifest_caps_at_v1(self) -> None:
        # Deleting manifest.json used to leave every claim at V2: the ledger was
        # self-certifying.
        summary, row = self._verify(anchor=False)
        self.assertEqual(row["verdict"], "supported")
        self.assertEqual(row["evidence_level"], "V1")
        self.assertEqual(summary["manifest_anchors"]["anchored"], [])
        self.assertIn("not anchored", row["notes"])

    def test_changed_sources_file_caps_at_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(Path(tmp), self.SNAPSHOT, anchor=True, sources_sha256=True)
            # Append a line after fetch: the ledger file no longer matches the
            # manifest's sources_sha256.
            with (run_dir / "sources.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("\n")
            write_claims(
                run_dir,
                [make_claim("2024年公司营收达10亿元", self.SNAPSHOT, value=10,
                            unit="亿元", period="2024")],
            )
            summary = verify.verify_all(run_dir, CONFIG)
            row = verified_rows(run_dir)[0]
            self.assertFalse(summary["manifest_anchors"]["sources_sha256_ok"])
            self.assertEqual(row["evidence_level"], "V1")
            self.assertIn("ledger not anchored", row["notes"])


# ---------------------------------------------------------------------------
# P0-4: V3 requires a freshly verified V2 chain
# ---------------------------------------------------------------------------

class V3GateTests(unittest.TestCase):
    SNAPSHOT = "2024年公司营收达10亿元。"

    def _run(self, root: Path, *, tamper: bool = False) -> Path:
        run_dir = make_run(root, self.SNAPSHOT, anchor=True, sources_sha256=True)
        write_claims(
            run_dir,
            [make_claim("2024年公司营收达10亿元", self.SNAPSHOT, value=10,
                        unit="亿元", period="2024")],
        )
        verify.verify_all(run_dir, CONFIG)
        if tamper:
            with (run_dir / "snapshots" / "s1.md").open("a", encoding="utf-8") as handle:
                handle.write("\nTAMPERED")
        return run_dir

    def _merge(self, run_dir: Path) -> dict:
        verdicts = run_dir / "verdicts.jsonl"
        verdicts.write_text(
            json.dumps({"claim_id": "c1", "verdict": "supported", "confidence": "high"},
                       ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        llm_verify.merge_host_verdicts(run_dir, verdicts, CONFIG)
        return util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")[0]

    def test_clean_v2_chain_can_reach_v3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            row = self._merge(self._run(Path(tmp)))
            self.assertEqual(row["evidence_level"], "V3", row["notes"])

    def test_tampered_snapshot_cannot_reach_v3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            row = self._merge(self._run(Path(tmp), tamper=True))
            self.assertNotEqual(row["evidence_level"], "V3", row["notes"])
            self.assertIn("evidence changed after verification", row["notes"])

    def test_pack_excludes_unverifiable_claims(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = self._run(Path(tmp), tamper=True)
            summary = llm_verify.build_host_pack(run_dir, CONFIG)
            self.assertEqual(summary["claims"], 0)
            self.assertEqual(len(summary["blocked"]), 1)
            self.assertNotIn("CLAIM:", (run_dir / "llm-verification" / "host" / "pack.md")
                             .read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# P0-5: one exit-code gate; "cannot audit" is 2
# ---------------------------------------------------------------------------

class ExitCodeTests(unittest.TestCase):
    WEAK_SNAPSHOT = "据全国50家重点网络文学平台数据统计，2024年网络文学营收规模约440亿元。"
    WEAK_REPORT = (
        "# 简报\n\n2024 年网络文学营收规模约 440 亿元[1]。\n\n"
        "## 参考来源\n\n1. 蓝皮书 https://example.org/a\n"
    )

    def test_weak_only_report_fails_both_entry_points(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = write_report(root, self.WEAK_REPORT)
            codes = []
            for index in range(2):
                run_dir = make_run(root / f"run{index}", self.WEAK_SNAPSHOT)
                argv = ["--report", str(report), "--run", str(run_dir),
                        "--no-fetch", "--llm", "none"]
                if index == 0:
                    codes.append(audit.main(argv))
                    self.assertGreater(audit_json(run_dir)["weak"], 0)
                else:
                    codes.append(run_mod.main(["audit", *argv]))
            self.assertEqual(codes, [1, 1], codes)

    def test_missing_report_is_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "nope.md")
            self.assertEqual(audit.main(["--report", missing]), 2)
            self.assertEqual(run_mod.main(["audit", "--report", missing]), 2)

    def test_no_sources_is_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "empty"
            (run_dir / "snapshots").mkdir(parents=True)
            util.write_jsonl(run_dir / "sources.jsonl", [])
            report = write_report(root, "# 空报告\n\n没有数字的句子。")
            argv = ["--report", str(report), "--run", str(run_dir), "--no-fetch"]
            self.assertEqual(audit.main(argv), 2)
            self.assertEqual(run_mod.main(["audit", *argv]), 2)


# ---------------------------------------------------------------------------
# P0-7: --run must not overwrite a research run by accident
# ---------------------------------------------------------------------------

class RunReuseGuardTests(unittest.TestCase):
    SNAPSHOT = "2024年公司营收达10亿元。"
    REPORT = (
        "# 简报\n\n2024 年公司营收达 10 亿元[1]。\n\n"
        "## 参考来源\n\n1. 年报 https://example.org/a\n"
    )

    def _research_run(self, root: Path) -> Path:
        run_dir = make_run(root, self.SNAPSHOT)
        (run_dir / "outputs" / "report.md").write_text("# 研究模式产物\n", encoding="utf-8")
        (run_dir / "claims" / "claims.verified.jsonl").write_text(
            '{"claim_id": "sentinel"}\n', encoding="utf-8"
        )
        return run_dir

    def test_research_run_is_protected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = self._research_run(root)
            report = write_report(root, self.REPORT)
            sentinel = run_dir / "claims" / "claims.verified.jsonl"
            before = sentinel.read_text(encoding="utf-8")
            code = audit.main(["--report", str(report), "--run", str(run_dir),
                              "--no-fetch", "--llm", "none"])
            self.assertEqual(code, 2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), before)

    def test_in_place_opt_in_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = self._research_run(root)
            report = write_report(root, self.REPORT)
            code = audit.main(["--report", str(report), "--run", str(run_dir),
                              "--no-fetch", "--llm", "none", "--in-place"])
            self.assertIn(code, (0, 1))


# ---------------------------------------------------------------------------
# P0-1: every redirect hop is re-validated (SSRF)
# ---------------------------------------------------------------------------

class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    paths: list[str] = []
    port = 0

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        type(self).paths.append(self.path)
        if self.path == "/go":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{type(self).port}/secret")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"INTERNAL-SECRET-TOKEN")

    def log_message(self, *_args) -> None:  # silence test output
        return


class RedirectSSRFTests(unittest.TestCase):
    def test_redirect_to_loopback_is_blocked(self) -> None:
        handler = type("TestRedirectHandler", (_RedirectHandler,), {"paths": [], "port": 0})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        handler.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        original = fetch.validate_url
        calls = {"n": 0}

        def first_hop_only(url, allow_private=False, use_proxy=False):
            # Simulate "the initial URL passed policy" (a public URL), then keep
            # the real validator for every redirect hop.
            calls["n"] += 1
            if calls["n"] == 1:
                return True, ""
            return original(url, allow_private=allow_private, use_proxy=use_proxy)

        fetch.validate_url = first_hop_only
        try:
            with tempfile.TemporaryDirectory() as tmp:
                row = fetch.fetch_one(
                    f"http://127.0.0.1:{server.server_port}/go",
                    Path(tmp) / "out", "s1",
                    {"fetch": {"tool": "none", "mode": "local"}},
                )
        finally:
            fetch.validate_url = original
            server.shutdown()
            server.server_close()
        self.assertFalse(row.get("snapshot"), row)
        self.assertIn(
            "blocked",
            (str(row.get("error") or "") + str(row.get("notes") or "")).lower(),
            row,
        )
        self.assertNotIn("/secret", handler.paths)

    def test_redirect_handler_rejects_private_target(self) -> None:
        handler = fetch._SafeRedirectHandler(allow_private=False, use_proxy=False)
        request = fetch.urllib.request.Request("http://example.com/a")
        for target in ("http://127.0.0.1/secret", "http://10.0.0.5/x", "ftp://example.com/x"):
            with self.subTest(target=target):
                with self.assertRaises(fetch.urllib.error.HTTPError):
                    handler.redirect_request(request, None, 302, "Found", {}, target)


if __name__ == "__main__":
    unittest.main()
