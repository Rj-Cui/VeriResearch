"""Regression tests for the 2026-11 P1 backfill trust-chain + command fixes.

Covers (each test encodes an attack that used to succeed):
1. One bad verdict line used to rewrite the ledger and downgrade every other
   claim to ``skipped``; the merge is now all-or-nothing.
2. A duplicate ``claim_id`` (last-wins) used to launder ``contradicted`` into
   ``supported``; duplicates are rejected and the first line is kept.
3. Verdicts not bound to the generated pack (stale/cross-run, out-of-pack,
   claim text edited after pack generation, missing/wrong claim_sha256).
4. A UTF-8 BOM (PowerShell default) dropped the first verdict line.
5. The openai backend used a bare urlopen: the system proxy saw the API key and
   the whole prompt.  It now defaults to ``ProxyHandler({})`` (direct) and only
   uses the system proxy with ``fetch.use_proxy=true``; errors are readable and
   never contain the key.
6. Windows command lines lost backslashes through ``shlex.split`` and
   ``subprocess.run(timeout=)`` did not kill grandchild processes.
7. ``parse_model_output`` grabbed the first ``{...}``: noise JSON in the model
   prose/snapshot could be mistaken for the verdict.
8. A missing verdict overwrote the deterministic ``checked_by`` provenance.
9. Sequential subagent merges (the documented sharding flow) used to rebuild
   from the deterministic ledger and silently drop the previous file's verdicts.
10. fanout: agent command splitting, ``outputs/<task-id>`` path traversal, and
    unbounded stdout.
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import config as config_mod  # noqa: E402
import fanout  # noqa: E402
import llm_verify  # noqa: E402
import util  # noqa: E402

REPORT = "\n".join(
    [
        "# 对比",
        "",
        "2024 年 B 公司营收 100 亿元，高于 A 公司的 120 亿元[1]。",
        "",
        "2024 年 A 公司营收 120 亿元[1]。",
        "",
        "## 参考来源",
        "",
        "1. 对比财报 https://example.org/a",
    ]
)
SNAPSHOT = "2024年A公司营收120亿元，高于B公司的100亿元。"


def make_run(root: Path) -> tuple[Path, Path]:
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True)
    text = SNAPSHOT
    (run_dir / "snapshots" / "s1.md").write_bytes(text.encode("utf-8"))
    util.write_jsonl(
        run_dir / "sources.jsonl",
        [
            {
                "source_id": "s1",
                "url": "https://example.org/a",
                "final_url": "https://example.org/a",
                "fetched_at": util.now_iso(),
                "status": 200,
                "content_hash": util.sha256_bytes(text.encode("utf-8")),
                "snapshot_path": "snapshots/s1.md",
                "title": "对比财报",
                # Relative to now, not a fixed date: freshness_months=18 would
                # eventually mark the fixture stale and fail unrelated tests.
                "published_at": util.now_iso(),
            }
        ],
    )
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "p1-llm",
            "status": "running",
            "snapshot_hashes": {"s1": util.sha256_bytes(text.encode("utf-8"))},
        },
    )
    report = root / "report.md"
    report.write_bytes(REPORT.encode("utf-8"))
    return run_dir, report


def make_checked_run(root: Path) -> tuple[Path, dict[str, dict]]:
    """Audit (deterministic only) + build the host pack; return job map."""
    run_dir, report = make_run(root)
    audit.audit_report(
        report, run_dir, config_mod.load_defaults(),
        allow_fetch=False, llm_mode="none",
    )
    llm_verify.build_host_pack(run_dir, config_mod.load_defaults())
    jobs_path = run_dir / "llm-verification" / "host" / "jobs.json"
    jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
    return run_dir, {job["claim_id"]: job for job in jobs["claims"]}


def write_verdicts(run_dir: Path, rows: list[dict] | list[str], *,
                   name: str = "verdicts.jsonl", bom: bool = False,
                   encoding: str = "utf-8") -> Path:
    path = run_dir / "llm-verification" / "host" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)
        for row in rows
    ]
    text = "\n".join(lines) + "\n"
    if bom:
        path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    else:
        path.write_text(text, encoding=encoding)
    return path


def verdict_row(job: dict, verdict: str, *, reason: str = "test",
                with_hash: bool = True, **extra) -> dict:
    row = {
        "claim_id": job["claim_id"],
        "verdict": verdict,
        "confidence": "high",
        "reason": reason,
    }
    if with_hash:
        row["claim_sha256"] = job["claim_sha256"]
    row.update(extra)
    return row


# ---------------------------------------------------------------------------
# 1-4: whole-file validation, duplicates, pack binding, BOM
# ---------------------------------------------------------------------------

class VerdictValidationTests(unittest.TestCase):
    def test_one_bad_line_rejects_the_whole_file_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            out_claims = run_dir / "claims" / "claims.llm-verified.jsonl"
            summary_json = run_dir / "outputs" / "llm-verification.json"
            before = summary_json.read_text(encoding="utf-8")
            verdicts = write_verdicts(
                run_dir,
                [verdict_row(jobs["c1"], "contradicted"), "{this is not json"],
            )
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            message = str(raised.exception)
            self.assertIn("verdicts rejected", message)
            self.assertIn("1 invalid line", message)
            self.assertFalse(out_claims.exists(), "rejection must not write a ledger")
            self.assertEqual(
                summary_json.read_text(encoding="utf-8"), before,
                "rejection must not rewrite the summary",
            )

    def test_duplicate_claim_id_is_rejected_and_first_line_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            verdicts = write_verdicts(
                run_dir,
                [
                    verdict_row(jobs["c1"], "contradicted", reason="方向相反"),
                    verdict_row(jobs["c1"], "supported", reason="洗白"),
                ],
            )
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            self.assertIn("duplicate claim_id", str(raised.exception))

            summary = llm_verify.merge_host_verdicts(
                run_dir, verdicts, config_mod.load_defaults(), allow_partial=True
            )
            self.assertEqual(len(summary["errors"]), 1)
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            by_id = {row["claim_id"]: row for row in merged}
            # The first (stricter) verdict must survive: last-wins is gone.
            self.assertEqual(by_id["c1"]["verdict"], "contradicted")
            self.assertEqual(by_id["c1"]["llm_verdict"], "contradicted")

    def test_verdict_outside_the_pack_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            # Simulate a pack that only covered c1 (e.g. a shard / only-unsafe
            # pack); a verdict for c2 is not bound to anything in that pack.
            jobs_path = run_dir / "llm-verification" / "host" / "jobs.json"
            data = json.loads(jobs_path.read_text(encoding="utf-8"))
            data["claims"] = [job for job in data["claims"] if job["claim_id"] == "c1"]
            jobs_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            verdicts = write_verdicts(run_dir, [verdict_row(jobs["c2"], "supported")])
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            self.assertIn("not in the verification pack", str(raised.exception))

    def test_claim_sha256_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            row = verdict_row(jobs["c1"], "supported")
            row["claim_sha256"] = "sha256:" + "0" * 64
            verdicts = write_verdicts(run_dir, [row])
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            self.assertIn("claim_sha256 mismatch", str(raised.exception))

    def test_verdict_without_claim_sha256_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            verdicts = write_verdicts(
                run_dir, [verdict_row(jobs["c1"], "supported", with_hash=False)]
            )
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            self.assertIn("claim_sha256", str(raised.exception))

    def test_claim_edited_after_pack_generation_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            claims_path = run_dir / "claims" / "claims.verified.jsonl"
            rows = util.read_jsonl(claims_path)
            for row in rows:
                if row["claim_id"] == "c1":
                    row["text"] = "2024 年 B 公司营收 100 亿元，高于 A 公司的 120 亿元（已改）"
            util.write_jsonl(claims_path, rows)
            verdicts = write_verdicts(run_dir, [verdict_row(jobs["c1"], "supported")])
            with self.assertRaises(SystemExit) as raised:
                llm_verify.merge_host_verdicts(
                    run_dir, verdicts, config_mod.load_defaults()
                )
            message = str(raised.exception)
            self.assertIn("changed after the pack was built", message)

    def test_bom_verdicts_first_line_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            verdicts = write_verdicts(
                run_dir, [verdict_row(jobs["c1"], "supported")], bom=True
            )
            summary = llm_verify.merge_host_verdicts(
                run_dir, verdicts, config_mod.load_defaults()
            )
            self.assertEqual(summary["provided"], 1, summary)
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            by_id = {row["claim_id"]: row for row in merged}
            self.assertEqual(by_id["c1"]["llm_verdict"], "supported")
            self.assertEqual(by_id["c2"]["llm_verdict"], "skipped")

    def test_missing_verdict_keeps_deterministic_checked_by(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            verdicts = write_verdicts(run_dir, [verdict_row(jobs["c1"], "supported")])
            llm_verify.merge_host_verdicts(run_dir, verdicts, config_mod.load_defaults())
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            skipped = {row["claim_id"]: row for row in merged}["c2"]
            self.assertEqual(skipped["llm_verdict"], "skipped")
            self.assertEqual(skipped["checked_by"], "deterministic-verifier")
            self.assertIsNotNone(skipped["checked_at"])


# ---------------------------------------------------------------------------
# 9: cumulative merges across subagent verdicts files
# ---------------------------------------------------------------------------

class CumulativeMergeTests(unittest.TestCase):
    def test_second_merge_keeps_the_first_files_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            file_a = write_verdicts(
                run_dir, [verdict_row(jobs["c1"], "contradicted")], name="a.jsonl"
            )
            first = llm_verify.merge_host_verdicts(
                run_dir, file_a, config_mod.load_defaults()
            )
            self.assertEqual(first["provided"], 1)

            file_b = write_verdicts(
                run_dir, [verdict_row(jobs["c2"], "supported")], name="b.jsonl"
            )
            second = llm_verify.merge_host_verdicts(
                run_dir, file_b, config_mod.load_defaults()
            )
            self.assertEqual(second["carried"], 1, second)
            rows = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            by_id = {row["claim_id"]: row for row in rows}
            self.assertEqual(by_id["c1"]["verdict"], "contradicted", by_id["c1"])
            self.assertEqual(by_id["c1"]["llm_verdict"], "contradicted")
            self.assertEqual(by_id["c2"]["llm_verdict"], "supported")
            self.assertIn("llm_verdict", by_id["c1"])
            self.assertIn("llm_verdict", by_id["c2"])

    def test_carried_verdict_is_downgraded_if_evidence_changed(self) -> None:
        # Cumulative merge must not become a way around the P0-4 V3 gate: if the
        # snapshot changes between shard A and shard B, the carried verdict is
        # re-applied to the current record and V3 is withheld.
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            file_a = write_verdicts(
                run_dir, [verdict_row(jobs["c1"], "supported")], name="a.jsonl"
            )
            llm_verify.merge_host_verdicts(run_dir, file_a, config_mod.load_defaults())
            first_rows = {
                row["claim_id"]: row
                for row in util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            }
            self.assertEqual(first_rows["c1"]["evidence_level"], "V3", first_rows["c1"])

            with (run_dir / "snapshots" / "s1.md").open("a", encoding="utf-8") as handle:
                handle.write("\nTAMPERED")
            file_b = write_verdicts(
                run_dir, [verdict_row(jobs["c2"], "supported")], name="b.jsonl"
            )
            llm_verify.merge_host_verdicts(run_dir, file_b, config_mod.load_defaults())
            rows = {
                row["claim_id"]: row
                for row in util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            }
            self.assertNotEqual(rows["c1"]["evidence_level"], "V3", rows["c1"])
            self.assertEqual(rows["c1"]["llm_verdict"], "supported")
            self.assertIn("evidence changed after verification", rows["c1"]["notes"])

    def test_remerging_the_same_file_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, jobs = make_checked_run(Path(tmp))
            file_a = write_verdicts(
                run_dir, [verdict_row(jobs["c1"], "contradicted")], name="a.jsonl"
            )
            first = llm_verify.merge_host_verdicts(
                run_dir, file_a, config_mod.load_defaults()
            )
            before = {
                row["claim_id"]: (
                    row["verdict"], row.get("llm_verdict"), row.get("evidence_level")
                )
                for row in util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            }
            second = llm_verify.merge_host_verdicts(
                run_dir, file_a, config_mod.load_defaults()
            )
            after = {
                row["claim_id"]: (
                    row["verdict"], row.get("llm_verdict"), row.get("evidence_level")
                )
                for row in util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            }
            self.assertEqual(before, after)
            self.assertEqual(first["provided"], second["provided"])
            # c1 is re-merged from this file; c2 was never judged and stays
            # skipped, so nothing needs carrying over on the second run.
            self.assertEqual(second["carried"], 0)


# ---------------------------------------------------------------------------
# 7: model output parsing with noise JSON
# ---------------------------------------------------------------------------

class ModelOutputParseTests(unittest.TestCase):
    def test_noise_json_with_claim_id_is_not_mistaken_for_the_verdict(self) -> None:
        raw = (
            'snapshot page data: {"products": [{"name": "x", "claim_id": "noise"}]}\n'
            'final answer: {"claim_id": "c1", "verdict": "contradicted", '
            '"confidence": "high", "reason": "方向相反"}\n'
        )
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["claim_id"], "c1")
        self.assertEqual(parsed["verdict"], "contradicted")

    def test_nested_noise_json_does_not_break_the_parser(self) -> None:
        raw = (
            'The page embeds {"a": {"b": [1, 2]}, "verdict": "supported"}\n'
            '{"claim_id": "c2", "verdict": "not_found", "confidence": "low", '
            '"reason": "引文不在快照"}'
        )
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["claim_id"], "c2")
        self.assertEqual(parsed["verdict"], "not_found")

    def test_trailing_object_without_claim_id_does_not_win(self) -> None:
        raw = (
            '{"claim_id": "c3", "verdict": "supported", "confidence": "high"}\n'
            '{"verdict": "not_found"}'
        )
        parsed = llm_verify.parse_model_output(raw)
        self.assertEqual(parsed["claim_id"], "c3")
        self.assertEqual(parsed["verdict"], "supported")


# ---------------------------------------------------------------------------
# 5: openai proxy policy + readable errors
# ---------------------------------------------------------------------------

class _MockHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append({  # type: ignore[attr-defined]
            "path": self.path,
            "headers": dict(self.headers),
            "body": body,
        })
        mode = self.server.mode  # type: ignore[attr-defined]
        if mode == "ok":
            payload = {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "claim_id": "c1",
                            "verdict": "supported",
                            "confidence": "high",
                            "reason": "ok",
                        })
                    }
                }]
            }
            self._reply(200, json.dumps(payload).encode("utf-8"))
        elif mode == "html":
            self._reply(200, b"<html>totally not json</html>")
        elif mode == "echo401":
            auth = (self.headers.get("Authorization") or "").encode("utf-8")
            self._reply(401, b"denied: " + auth)
        elif mode == "proxy502":
            self._reply(502, b"proxy reached")

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # silence the test log
        pass


class _MockServer:
    def __init__(self, mode: str) -> None:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.httpd.mode = mode  # type: ignore[attr-defined]
        self.httpd.requests = []  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list[dict]:
        return self.httpd.requests  # type: ignore[attr-defined]

    def __enter__(self) -> "_MockServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@contextlib.contextmanager
def proxy_env(http_proxy: str | None):
    keys = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
            "https_proxy", "all_proxy", "NO_PROXY", "no_proxy")
    saved = {key: os.environ.get(key) for key in keys}
    try:
        for key in keys:
            os.environ.pop(key, None)
        if http_proxy:
            os.environ["HTTP_PROXY"] = http_proxy
            os.environ["http_proxy"] = http_proxy
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class OpenAIBackendTests(unittest.TestCase):
    KEY = "sk-test-secret-key-do-not-log"

    def _config(self, base_url: str, *, use_proxy: bool = False) -> dict:
        return {
            "verification": {"llm": {
                "base_url": base_url,
                "model": "mock-model",
                "api_key_env": "OPENAI_API_KEY",
                "timeout_seconds": 20,
            }},
            "fetch": {"use_proxy": use_proxy},
        }

    def _call(self, config: dict) -> dict:
        old = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = self.KEY
        try:
            return llm_verify._call_openai("PROMPT", config)
        finally:
            if old is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old

    def test_default_opener_uses_empty_proxy_handler(self) -> None:
        captured: dict = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def read(self) -> bytes:
                payload = {"choices": [{"message": {"content": json.dumps(
                    {"claim_id": "c1", "verdict": "supported"}
                )}}]}
                return json.dumps(payload).encode("utf-8")

        class FakeOpener:
            def open(self, request, timeout=None):
                captured["request"] = request
                captured["timeout"] = timeout
                return FakeResponse()

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return FakeOpener()

        original = urllib.request.build_opener
        urllib.request.build_opener = fake_build_opener
        try:
            parsed = self._call(self._config("http://127.0.0.1:9/v1"))
        finally:
            urllib.request.build_opener = original
        self.assertEqual(parsed["verdict"], "supported")
        handlers = captured["handlers"]
        self.assertEqual(len(handlers), 1)
        self.assertIsInstance(handlers[0], urllib.request.ProxyHandler)
        # Empty mapping == direct connection: the construction path that was
        # missing (bare urlopen used the system proxy).
        self.assertEqual(handlers[0].proxies, {})

    def test_use_proxy_true_uses_system_proxy_handler(self) -> None:
        captured: dict = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def read(self) -> bytes:
                payload = {"choices": [{"message": {"content": json.dumps(
                    {"claim_id": "c1", "verdict": "supported"}
                )}}]}
                return json.dumps(payload).encode("utf-8")

        class FakeOpener:
            def open(self, request, timeout=None):
                return FakeResponse()

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return FakeOpener()

        original = urllib.request.build_opener
        urllib.request.build_opener = fake_build_opener
        try:
            with proxy_env("http://127.0.0.1:9"):
                self._call(self._config("http://127.0.0.1:9/v1", use_proxy=True))
        finally:
            urllib.request.build_opener = original
        proxies = captured["handlers"][0].proxies
        self.assertIn("http", proxies, proxies)
        self.assertIn("127.0.0.1", proxies["http"])

    def test_direct_request_ignores_system_proxy(self) -> None:
        with _MockServer("ok") as api, _MockServer("proxy502") as proxy:
            with proxy_env(proxy.base_url):
                parsed = self._call(self._config(api.base_url + "/v1"))
                self.assertEqual(parsed["verdict"], "supported")
                self.assertEqual(len(api.requests), 1)
                self.assertEqual(proxy.requests, [], "request went through the proxy")
                auth = api.requests[0]["headers"].get("Authorization", "")
                self.assertIn(self.KEY, auth)  # sanity: the request was real

    def test_use_proxy_true_routes_through_the_proxy(self) -> None:
        with _MockServer("ok") as api, _MockServer("proxy502") as proxy:
            with proxy_env(proxy.base_url):
                config = self._config(api.base_url + "/v1", use_proxy=True)
                with self.assertRaises(RuntimeError) as raised:
                    self._call(config)
                self.assertIn("HTTP 502", str(raised.exception))
                self.assertEqual(len(proxy.requests), 1, "proxy was bypassed")
                self.assertEqual(api.requests, [])

    def test_non_json_response_gives_a_readable_error_without_the_key(self) -> None:
        with _MockServer("html") as api:
            with self.assertRaises(RuntimeError) as raised:
                self._call(self._config(api.base_url + "/v1"))
        message = str(raised.exception)
        self.assertIn("non-JSON", message)
        self.assertNotIn(self.KEY, message)

    def test_http_error_is_readable_and_redacts_the_key(self) -> None:
        with _MockServer("echo401") as api:
            with self.assertRaises(RuntimeError) as raised:
                self._call(self._config(api.base_url + "/v1"))
        message = str(raised.exception)
        self.assertIn("HTTP 401", message)
        self.assertNotIn(self.KEY, message, "the API key leaked into the error")


# ---------------------------------------------------------------------------
# 6: command splitting / process-tree timeout
# ---------------------------------------------------------------------------

class CommandBackendTests(unittest.TestCase):
    def test_windows_style_paths_survive_split(self) -> None:
        command = r'"C:\Python311\python.exe" "D:\agent dir\run.py" --mode ""'
        parts = util.split_command(command)
        self.assertEqual(parts[0], r"C:\Python311\python.exe")
        self.assertEqual(parts[1], r"D:\agent dir\run.py")
        self.assertEqual(parts[-1], "")

    def test_call_command_uses_run_capture_and_reports_timeout(self) -> None:
        captured: dict = {}

        def fake_run_capture(command, **kwargs):
            captured["command"] = command
            captured.update(kwargs)
            raise subprocess.TimeoutExpired(cmd=command, timeout=1.5)

        original = util.run_capture
        util.run_capture = fake_run_capture
        try:
            with self.assertRaises(RuntimeError) as raised:
                llm_verify._call_command(
                    [r"C:\Python311\python.exe", "--tools", ""], "prompt", 1.5
                )
        finally:
            util.run_capture = original
        self.assertIn("timed out", str(raised.exception))
        self.assertIn("process tree killed", str(raised.exception))
        self.assertEqual(captured["command"][0], r"C:\Python311\python.exe")
        self.assertEqual(captured["input_text"], "prompt")

    def test_help_describes_dry_run_default(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit):
            llm_verify.main(["--help"])
        text = buffer.getvalue()
        self.assertIn("dry-run", text.lower())
        self.assertIn("only writes prompts", text)
        self.assertIn("--pack", text)
        self.assertIn("--verdicts", text)


# ---------------------------------------------------------------------------
# 10: fanout safety
# ---------------------------------------------------------------------------

class FanoutSafetyTests(unittest.TestCase):
    def test_default_output_is_slugged_against_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            task = fanout.normalize_task(
                {"id": "../../evil", "goal": "traversal"}, 1
            )
            self.assertEqual(task["output"], "outputs/evil.md")
            self.assertNotIn("..", task["output"])

    def test_agent_command_is_split_with_util_and_capture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            task = fanout.normalize_task({"id": "t1", "goal": "capture"}, 1)
            captured: dict = {}

            def fake_run_capture(command, **kwargs):
                captured["command"] = command
                captured.update(kwargs)
                return subprocess.CompletedProcess(
                    args=command, returncode=0, stdout="# ok\n", stderr="",
                )

            original = util.run_capture
            util.run_capture = fake_run_capture
            try:
                result = fanout.run_task(
                    task, run_dir,
                    r'"C:\Python311\python.exe" "D:\agent dir\run.py"',
                    timeout=7, retries=0,
                )
            finally:
                util.run_capture = original
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(captured["command"][0], r"C:\Python311\python.exe")
            self.assertEqual(captured["command"][1], r"D:\agent dir\run.py")
            self.assertEqual(captured["timeout"], 7)
            self.assertIn("SUPERAGENT-WORKER", captured["input_text"])

    def test_oversized_stdout_fails_instead_of_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            task = fanout.normalize_task({"id": "big", "goal": "flood"}, 1)
            command = (
                f'"{sys.executable}" -c '
                f'"import sys; sys.stdout.write(\'x\' * 200)"'
            )
            original = fanout.MAX_OUTPUT_BYTES
            fanout.MAX_OUTPUT_BYTES = 64
            try:
                result = fanout.run_task(task, run_dir, command, timeout=30, retries=0)
            finally:
                fanout.MAX_OUTPUT_BYTES = original
            self.assertEqual(result["status"], "failed", result)
            self.assertIn("over the", result["error"])
            self.assertFalse((run_dir / "outputs" / "big.md").exists())


if __name__ == "__main__":
    unittest.main()
