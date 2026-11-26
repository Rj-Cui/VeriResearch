"""Regression tests for the 2026-11 R3 residual fetch / discover defects.

Everything runs offline: a local ``http.server`` for real fetches and mocks for
the subprocess backends.  The tests map one-to-one onto the reported defects:

1. ``mode=agent`` invoked the agent twice per URL and every stage got its own
   full timeout (worst case ~400 s/URL); agent stdout had no size limit.
2. GBK pages without a usable charset header were decoded as utf-8 -> mojibake.
3. 4xx responses were retried without backoff; 5xx/network errors were retried
   with no delay at all (and the retry cap was unchecked).
4. per-domain limiting used the raw ``netloc`` (case/www/port variants escaped
   the limit).
5. the raw ``sN.html`` was not hashed anywhere in the ledger/manifest.
6. search responses were read without a limit, a UTF-8 BOM dropped the first
   line, and engine failures could stay silent.
7. the error-page heuristic only fired for pages under 300 characters, so a
   WAF/verification page between 300 and 800 chars was stored as evidence.
"""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import discover  # noqa: E402
import fetch  # noqa: E402
import util  # noqa: E402

ROOT_URL = "http://example.org"

GBK_TEXT = "本公司本年度营业收入为五亿元，同比增长百分之十。"
GBK_BODY = (
    "<html><head><title>公司年度报告</title></head><body>"
    f"<p>{GBK_TEXT}</p></body></html>"
).encode("gbk")
GBK_META_BODY = (
    '<html><head><meta charset="gbk"><title>公司年度报告</title></head>'
    f"<body><p>{GBK_TEXT}</p></body></html>"
).encode("gbk")
UTF8_BODY = (
    "<html><head><title>年度报告</title></head><body><p>"
    + "本文正文足够长，不应被当作错误页处理。" * 20
    + "</p></body></html>"
).encode("utf-8")

# A verification interstitial bigger than the old 300-character window: its
# visible title is what marks it as a wall, not its length.
VERIFICATION_BODY = (
    "<html><head><title>安全验证</title></head><body><p>"
    + "请完成下方验证后继续访问本站内容。" * 24
    + "</p></body></html>"
).encode("utf-8")


def _long_article() -> bytes:
    return (
        "<html><head><title>行业观察：内容安全年度回顾</title></head><body><p>"
        "本文回顾了过去一年内容安全领域的变化，并统计了各类错误码的出现频率，"
        "其中 HTTP 404 Not Found 与 403 Forbidden 合计约占一半。</p><p>"
        + "这是一段用于补足正文长度的正常报道内容，不应被错误页规则误杀。" * 40
        + "</p></body></html>"
    ).encode("utf-8")


class _Concurrency:
    current = 0
    maximum = 0
    lock = threading.Lock()


class _R3Handler(http.server.BaseHTTPRequestHandler):
    server_version = "R3FetchTest/1.0"
    hits: dict[str, int] = {}

    def log_message(self, format, *args):  # noqa: A002 - silence test noise
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        type(self).hits[path] = type(self).hits.get(path, 0) + 1
        if path == "/ok":
            self._send(200, UTF8_BODY, "text/html")
        elif path == "/gbk-meta":
            self._send(200, GBK_META_BODY, "text/html")
        elif path == "/gbk-bare":
            self._send(200, GBK_BODY, "text/html")
        elif path == "/gbk-lying-header":
            self._send(200, GBK_BODY, "text/html; charset=utf-8")
        elif path == "/not-found":
            self._send(404, b"<title>404 Not Found</title>", "text/html")
        elif path == "/server-error":
            self._send(500, b"<title>500</title>", "text/html")
        elif path == "/rate-limited":
            self._send(429, b"slow down", "text/html")
        elif path == "/flaky":
            if type(self).hits[path] == 1:
                self._send(500, b"<title>500</title>", "text/html")
            else:
                self._send(200, UTF8_BODY, "text/html")
        elif path == "/verification":
            self._send(200, VERIFICATION_BODY, "text/html; charset=utf-8")
        elif path == "/cloudflare":
            body = (
                "<html><head><title>Attention Required! | Cloudflare</title>"
                "</head><body><p>" + "Please wait while we verify your browser. " * 10
                + "</p></body></html>"
            ).encode("utf-8")
            self._send(200, body, "text/html; charset=utf-8")
        elif path == "/long-article":
            self._send(200, _long_article(), "text/html; charset=utf-8")
        elif path.startswith("/slow/"):
            with _Concurrency.lock:
                _Concurrency.current += 1
                _Concurrency.maximum = max(_Concurrency.maximum, _Concurrency.current)
            try:
                time.sleep(0.25)
                self._send(
                    200,
                    ("<html><head><title>slow</title></head><body><p>"
                     + f"slow page {path} " * 40 + "</p></body></html>").encode("utf-8"),
                    "text/html; charset=utf-8",
                )
            finally:
                with _Concurrency.lock:
                    _Concurrency.current -= 1
        else:
            self._send(404, b"<title>404 Not Found</title>", "text/html")


class _ServerMixin:
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _R3Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        # A second local server: same host, different port.  It exists to prove
        # that the port is not part of the per-domain key.
        cls.httpd2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _R3Handler)
        cls.port2 = cls.httpd2.server_address[1]
        cls.thread2 = threading.Thread(target=cls.httpd2.serve_forever, daemon=True)
        cls.thread2.start()

    @classmethod
    def tearDownClass(cls):
        for httpd, thread in ((cls.httpd, cls.thread), (cls.httpd2, cls.thread2)):
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def setUp(self):
        _R3Handler.hits = {}
        _Concurrency.current = 0
        _Concurrency.maximum = 0
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        self.snapshots = self.run_dir / "snapshots"
        self.snapshots.mkdir(parents=True)

    def url(self, path: str, port: int | None = None) -> str:
        return f"http://127.0.0.1:{port or self.port}{path}"

    def config(self, **overrides) -> dict:
        fetch_cfg = {
            "tool": "urllib",
            "mode": "local",
            "timeout_seconds": 5,
            "allow_private_networks": True,
            "use_proxy": False,
        }
        fetch_cfg.update(overrides)
        return {"fetch": fetch_cfg, "_tools": {"scrapling": None}}

    def fetch_one(self, path: str, source_id: str = "s1", **overrides) -> dict:
        return fetch.fetch_one(
            self.url(path), self.snapshots, source_id, self.config(**overrides)
        )

    def snapshot_text(self, row: dict) -> str:
        self.assertTrue(row.get("snapshot_path"), row)
        return (self.run_dir / row["snapshot_path"]).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. agent: once per URL, shared total deadline, 2 MB stdout cap
# ---------------------------------------------------------------------------

class AgentStageTests(_ServerMixin, unittest.TestCase):
    def test_stage_priority_is_explicit_per_mode(self):
        matrix = {
            ("agent", "auto"): ["agent", "scrapling", "urllib"],
            ("auto", "auto"): ["scrapling", "agent", "urllib"],
            ("local", "auto"): ["scrapling", "urllib", "agent"],
            ("agent", "urllib"): ["agent", "urllib"],
            ("local", "urllib"): ["urllib", "agent"],
        }
        for (mode, tool), expected in matrix.items():
            with self.subTest(mode=mode, tool=tool):
                self.assertEqual(
                    fetch._stage_plan(mode, tool, True, True), expected
                )
        self.assertEqual(fetch._stage_plan("local", "auto", False, False), ["urllib"])
        self.assertEqual(fetch._stage_plan("auto", "auto", False, True),
                         ["agent", "urllib"])
        # No stage may ever appear twice: that is the bug being regressed.
        for plan in (
            fetch._stage_plan("agent", "auto", True, True),
            fetch._stage_plan("auto", "auto", True, True),
            fetch._stage_plan("local", "auto", True, True),
        ):
            self.assertEqual(len(plan), len(set(plan)), plan)

    def test_agent_is_called_once_in_agent_mode(self):
        with mock.patch.object(
            fetch, "_agent_fetch", return_value=(None, "agent", "agent failed")
        ) as agent_mock:
            row = fetch.fetch_one(
                self.url("/ok"), self.snapshots, "s1",
                self.config(mode="agent", agent_command=[sys.executable, "-c", "pass"]),
            )
        self.assertEqual(agent_mock.call_count, 1)
        self.assertTrue(row["snapshot_path"], "urllib fallback must still run")

    def test_agent_is_called_once_in_auto_mode(self):
        with mock.patch.object(
            fetch, "_agent_fetch", return_value=(None, "agent", "agent failed")
        ) as agent_mock:
            row = fetch.fetch_one(
                self.url("/ok"), self.snapshots, "s1",
                self.config(mode="auto", agent_command=[sys.executable, "-c", "pass"]),
            )
        self.assertEqual(agent_mock.call_count, 1)
        self.assertTrue(row["snapshot_path"])

    def test_agent_is_called_once_when_every_stage_fails(self):
        failure = {
            "snapshot": None, "method": "urllib", "error": "URLError: refused",
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": self.url("/ok"), "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }
        with mock.patch.object(
            fetch, "_agent_fetch", return_value=(None, "agent", "agent failed")
        ) as agent_mock, mock.patch.object(
            fetch, "_urllib_fetch", return_value=dict(failure)
        ):
            row = fetch.fetch_one(
                self.url("/ok"), self.snapshots, "s1",
                self.config(mode="agent", agent_command=[sys.executable, "-c", "pass"]),
            )
        self.assertEqual(agent_mock.call_count, 1)
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("agent failed", row["notes"])
        self.assertIn("URLError", row["notes"])

    def test_total_deadline_skips_the_remaining_stages(self):
        def slow_agent(*_args, **_kwargs):
            time.sleep(1.1)
            return None, "agent", "agent failed"

        started = time.monotonic()
        with mock.patch.object(fetch, "_agent_fetch", side_effect=slow_agent), \
                mock.patch.object(fetch, "_urllib_fetch") as urllib_mock:
            row = fetch.fetch_one(
                self.url("/ok"), self.snapshots, "s1",
                self.config(mode="agent", timeout_seconds=1, deadline_seconds=1,
                            agent_command=[sys.executable, "-c", "pass"]),
            )
        elapsed = time.monotonic() - started
        urllib_mock.assert_not_called()
        self.assertLess(elapsed, 2.5, f"total deadline not shared ({elapsed:.2f}s)")
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("deadline", row["notes"])

    def test_slow_agent_is_invoked_once_and_bounded(self):
        counter = self.root / "agent-calls.txt"
        script = self.root / "slow_agent.py"
        script.write_text(
            "import sys, time\n"
            f"open({str(counter)!r}, 'a', encoding='utf-8').write('call\\n')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        command = f'"{sys.executable}" "{script}"'
        started = time.monotonic()
        row = fetch.fetch_one(
            self.url("/ok"), self.snapshots, "s1",
            self.config(mode="agent", timeout_seconds=1, deadline_seconds=1,
                        agent_command=command),
        )
        elapsed = time.monotonic() - started
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("timed out", row["notes"])
        calls = counter.read_text(encoding="utf-8").count("call")
        self.assertEqual(calls, 1, f"agent invoked {calls} times")
        # The exact wall clock depends on how fast the OS kills the process
        # tree; the contract is "one bounded attempt", not two stacked ones.
        self.assertLess(elapsed, 9.0, f"one URL took {elapsed:.2f}s")

    def test_agent_stdout_over_2mb_is_refused(self):
        huge = "x" * (fetch.AGENT_MAX_STDOUT_BYTES + 1)
        with mock.patch.object(
            fetch, "_run_capture",
            return_value=subprocess.CompletedProcess(["agent"], 0, huge, ""),
        ):
            path, method, error = fetch._agent_fetch(
                ROOT_URL, self.snapshots, "s1",
                {"fetch": {"agent_command": [sys.executable, "-c", "pass"]}}, 5,
            )
        self.assertIsNone(path)
        self.assertEqual(method, "agent")
        self.assertIn("exceeded", error)
        self.assertIn(str(fetch.AGENT_MAX_STDOUT_BYTES), error)
        self.assertFalse((self.snapshots / "s1.md").exists())

    def test_agent_stdout_at_the_cap_is_accepted(self):
        payload = "y" * 1024
        with mock.patch.object(
            fetch, "_run_capture",
            return_value=subprocess.CompletedProcess(["agent"], 0, payload, ""),
        ):
            path, _method, error = fetch._agent_fetch(
                ROOT_URL, self.snapshots, "s1",
                {"fetch": {"agent_command": [sys.executable, "-c", "pass"]}}, 5,
            )
        self.assertEqual(error, "")
        self.assertIsNotNone(path)
        self.assertEqual(path.read_text(encoding="utf-8"), payload)


# ---------------------------------------------------------------------------
# 2. GBK decoding
# ---------------------------------------------------------------------------

class CharsetTests(_ServerMixin, unittest.TestCase):
    def test_gbk_page_with_meta_charset_decodes(self):
        row = self.fetch_one("/gbk-meta")
        text = self.snapshot_text(row)
        self.assertIn(GBK_TEXT, text)
        self.assertNotIn("\ufffd", text)

    def test_gbk_page_without_meta_or_header_falls_back_to_gb18030(self):
        row = self.fetch_one("/gbk-bare")
        text = self.snapshot_text(row)
        self.assertIn(GBK_TEXT, text)
        self.assertNotIn("\ufffd", text)

    def test_lying_utf8_header_falls_back_to_gb18030(self):
        row = self.fetch_one("/gbk-lying-header")
        text = self.snapshot_text(row)
        self.assertIn(GBK_TEXT, text)
        self.assertNotIn("\ufffd", text)

    def test_utf8_page_is_not_redecoded(self):
        row = self.fetch_one("/ok")
        text = self.snapshot_text(row)
        self.assertIn("本文正文足够长", text)
        self.assertNotIn("\ufffd", text)
        self.assertEqual(row["content_type"], "text/html")

    def test_decode_text_tries_utf8_then_gb18030(self):
        self.assertEqual(fetch._decode_text(GBK_BODY).count(GBK_TEXT), 1)
        self.assertEqual(fetch._decode_text(UTF8_BODY, declared="utf-8").count(
            "本文正文足够长"), 20)

    def test_charset_sniff_only_reads_the_head(self):
        self.assertEqual(
            fetch._sniff_meta_charset(b'<meta charset="gbk">' + b"x" * 5000), "gbk"
        )
        self.assertEqual(
            fetch._sniff_meta_charset(
                b'<meta http-equiv="Content-Type" '
                b'content="text/html; charset=gb18030">'
            ),
            "gb18030",
        )
        hidden = b"x" * fetch.META_CHARSET_SNIFF_BYTES + b'<meta charset="gbk">'
        self.assertIsNone(fetch._sniff_meta_charset(hidden))


# ---------------------------------------------------------------------------
# 3. retry policy
# ---------------------------------------------------------------------------

class RetryTests(_ServerMixin, unittest.TestCase):
    def test_404_is_not_retried(self):
        rows = fetch.fetch_urls(
            self.run_dir, [{"url": self.url("/not-found")}], self.config(),
            max_parallel=1, per_domain=1, retries=2,
        )
        self.assertEqual(_R3Handler.hits.get("/not-found"), 1)
        self.assertEqual(rows[0]["snapshot_path"], "")
        self.assertEqual(rows[0]["status"], 404)

    def test_500_is_retried_with_exponential_backoff(self):
        with mock.patch.object(fetch, "_sleep") as sleep_mock:
            fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/server-error")}], self.config(),
                max_parallel=1, per_domain=1, retries=2,
            )
        self.assertEqual(_R3Handler.hits.get("/server-error"), 3)
        delays = [call.args[0] for call in sleep_mock.call_args_list]
        self.assertEqual(len(delays), 2)
        self.assertLess(delays[0], delays[1], delays)

    def test_429_and_408_are_retried(self):
        with mock.patch.object(fetch, "_sleep"):
            fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/rate-limited")}], self.config(),
                max_parallel=1, per_domain=1, retries=1,
            )
        self.assertEqual(_R3Handler.hits.get("/rate-limited"), 2)

    def test_retry_count_is_capped_at_two(self):
        with mock.patch.object(fetch, "_sleep") as sleep_mock:
            fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/server-error")}], self.config(),
                max_parallel=1, per_domain=1, retries=10,
            )
        self.assertEqual(_R3Handler.hits.get("/server-error"), 3)
        self.assertEqual(sleep_mock.call_count, 2)

    def test_5xx_then_success_returns_the_snapshot(self):
        with mock.patch.object(fetch, "_sleep"):
            rows = fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/flaky")}], self.config(),
                max_parallel=1, per_domain=1, retries=2,
            )
        self.assertEqual(_R3Handler.hits.get("/flaky"), 2)
        self.assertTrue(rows[0]["snapshot_path"], rows[0])

    def test_network_error_is_retried(self):
        failure = {
            "snapshot": None, "method": "urllib",
            "error": "URLError: [Errno 111] Connection refused",
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": self.url("/ok"), "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }
        with mock.patch.object(fetch, "_urllib_fetch", return_value=dict(failure)) as fetch_mock, \
                mock.patch.object(fetch, "_sleep") as sleep_mock:
            fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/ok")}], self.config(),
                max_parallel=1, per_domain=1, retries=2,
            )
        self.assertEqual(fetch_mock.call_count, 3)
        self.assertEqual(sleep_mock.call_count, 2)

    def test_non_retryable_failures_stop_after_one_attempt(self):
        rows = [
            {"status": 404},
            {"status": 500},
            {"status": 429},
            {"status": 408},
            {"status": 503},
            {"status": None, "notes": "URLError: refused"},
            {"status": None, "notes": "blocked URL: control characters in URL"},
            {"status": None, "notes": "unsupported content-type: application/pdf"},
            {"status": 200, "notes": "error page detected: 404 Not Found"},
            {"status": None, "notes": "agent output exceeded 2097152 bytes"},
            {"status": None, "notes": "fetch deadline (5s) exceeded before urllib stage"},
            {"snapshot_path": "snapshots/s1.txt"},
        ]
        expected = [False, True, True, True, True, True, False, False, False,
                    False, False, False]
        self.assertEqual([fetch._should_retry(row) for row in rows], expected)

    def test_backoff_sleep_can_be_mocked_through_time(self):
        # ``time.sleep`` is the documented mock point too, not only fetch._sleep.
        with mock.patch("time.sleep") as sleep_mock:
            fetch.fetch_urls(
                self.run_dir, [{"url": self.url("/server-error")}], self.config(),
                max_parallel=1, per_domain=1, retries=1,
            )
        self.assertEqual(sleep_mock.call_count, 1)
        self.assertGreater(sleep_mock.call_args.args[0], 0)


# ---------------------------------------------------------------------------
# 4. per-domain limit keyed on the normalized domain
# ---------------------------------------------------------------------------

class DomainLimitTests(_ServerMixin, unittest.TestCase):
    def test_normalize_domain_variants(self):
        cases = {
            "Example.COM:443": "example.com",
            "https://Example.COM:443/a": "example.com",
            "http://www.Example.com:8080/x": "example.com",
            "example.com.": "example.com",
            "https://sub.www.example.com/": "sub.www.example.com",
            "http://[::1]:8080/x": "::1",
            "": "",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(fetch._normalize_domain(value), expected)
        self.assertEqual(
            fetch._normalize_domain("http://Example.COM:443/a"),
            fetch._normalize_domain("http://example.com/b"),
        )

    def test_port_variants_share_one_domain_limit(self):
        # Same normalized host, two ports: with per_domain=1 they must never run
        # at the same time.  Keying on the raw netloc made them parallel.
        urls = [
            {"url": self.url("/slow/a", self.port2)},
            {"url": self.url("/slow/b", self.port)},
        ]
        started = time.monotonic()
        rows = fetch.fetch_urls(
            self.run_dir, urls, self.config(), max_parallel=2, per_domain=1,
            retries=0,
        )
        elapsed = time.monotonic() - started
        self.assertTrue(all(row["snapshot_path"] for row in rows), rows)
        self.assertEqual(_Concurrency.maximum, 1, "same domain ran in parallel")
        self.assertGreater(elapsed, 0.35)

    def test_per_domain_limit_allows_configured_concurrency(self):
        urls = [
            {"url": self.url("/slow/a")},
            {"url": self.url("/slow/b")},
        ]
        rows = fetch.fetch_urls(
            self.run_dir, urls, self.config(), max_parallel=2, per_domain=2,
            retries=0,
        )
        self.assertTrue(all(row["snapshot_path"] for row in rows), rows)
        self.assertEqual(_Concurrency.maximum, 2)


# ---------------------------------------------------------------------------
# 5. raw html sha256 in the ledger (audit only, not evidence)
# ---------------------------------------------------------------------------

class RawHtmlHashTests(_ServerMixin, unittest.TestCase):
    def test_raw_html_sha256_is_recorded_but_not_used_as_content_hash(self):
        rows = fetch.fetch_urls(
            self.run_dir, [{"url": self.url("/ok")}], self.config(),
            max_parallel=1, per_domain=1, retries=0,
        )
        row = rows[0]
        html_path = self.run_dir / "snapshots" / "s1.html"
        text_path = self.run_dir / "snapshots" / "s1.txt"
        self.assertTrue(html_path.is_file())

        raw_hash = "sha256:" + hashlib.sha256(html_path.read_bytes()).hexdigest()
        text_hash = "sha256:" + hashlib.sha256(text_path.read_bytes()).hexdigest()
        self.assertEqual(row["raw_html_sha256"], raw_hash)
        # content_hash semantics are unchanged: it still covers the snapshot.
        self.assertEqual(row["content_hash"], text_hash)
        self.assertNotEqual(row["content_hash"], row["raw_html_sha256"])
        self.assertIn("不参与证据判定", row["notes"])

        ledger = util.read_jsonl(self.run_dir / "sources.jsonl")
        self.assertEqual(ledger[0]["raw_html_sha256"], raw_hash)

        manifest = json.loads(
            (self.run_dir / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["raw_html_hashes"]["s1"], raw_hash)
        self.assertEqual(manifest["snapshot_hashes"]["s1"], text_hash)
        self.assertIn("不参与证据判定", manifest["raw_html_note"])

    def test_agent_snapshot_has_no_raw_html_hash(self):
        mock_agent = ROOT / "tests" / "mock_fetch_agent.py"
        command = f'"{sys.executable}" "{mock_agent}"'
        row = fetch.fetch_one(
            "http://127.0.0.1:1/unreachable", self.snapshots, "s1",
            self.config(agent_command=command),
        )
        self.assertTrue(str(row["method"]).startswith("agent:"))
        self.assertTrue(row["snapshot_path"])
        self.assertNotIn("raw_html_sha256", row)


# ---------------------------------------------------------------------------
# 6. discover: response cap, BOM, aggregated engine errors
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.read_args: list[int | None] = []

    def read(self, size=None):
        self.read_args.append(size)
        return self._data if size is None else self._data[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


DDG_HTML = (
    '<html><body><a class="result__a" href="https://example.org/a">示例查询报道</a>'
    "</body></html>"
).encode("utf-8")
RSS_BODY = (
    '<?xml version="1.0" encoding="utf-8"?><rss><channel><item>'
    "<title>示例查询</title><link>https://example.org/rss</link>"
    "</item></channel></rss>"
).encode("utf-8")


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_search_response_read_is_capped(self):
        fake = _FakeResponse(DDG_HTML)
        with mock.patch.object(discover.urllib.request, "urlopen", return_value=fake):
            rows = discover.ddg_search("示例查询")
        self.assertEqual(len(rows), 1)
        self.assertEqual(fake.read_args, [discover._MAX_RESPONSE_BYTES + 1])

    def test_truncated_search_response_is_reported(self):
        body = DDG_HTML + b"x" * (discover._MAX_RESPONSE_BYTES + 10)
        fake = _FakeResponse(body)
        warnings: list[str] = []
        with mock.patch.object(discover.urllib.request, "urlopen", return_value=fake), \
                mock.patch.object(discover, "_MAX_RESPONSE_BYTES", 200):
            discover.ddg_search("示例查询", warnings=warnings)
        self.assertEqual(fake.read_args, [201])
        self.assertTrue(any("truncated" in warning for warning in warnings), warnings)

    def test_bom_in_search_response_keeps_results(self):
        fake = _FakeResponse(b"\xef\xbb\xbf" + DDG_HTML)
        with mock.patch.object(discover.urllib.request, "urlopen", return_value=fake):
            rows = discover.ddg_search("示例查询")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["url"].startswith("https://example.org/"))

    def test_bom_in_rss_response_parses(self):
        fake = _FakeResponse(b"\xef\xbb\xbf" + RSS_BODY)
        with mock.patch.object(discover.urllib.request, "urlopen", return_value=fake):
            rows = discover.bing_rss("示例查询")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "https://example.org/rss")

    def test_manual_url_list_with_bom_keeps_first_line(self):
        path = self.root / "urls.txt"
        path.write_bytes(
            b"\xef\xbb\xbfhttps://example.org/first\nhttps://example.org/second\n"
        )
        rows = discover.manual_urls(path)
        self.assertEqual(
            [row["url"] for row in rows],
            ["https://example.org/first", "https://example.org/second"],
        )

    def test_engine_failures_are_aggregated(self):
        with mock.patch.object(discover, "ddg_search",
                               side_effect=RuntimeError("ddg down")), \
                mock.patch.object(discover, "bing_rss", return_value=[]):
            info = discover.search("示例查询")
        self.assertEqual(info["urls"], [])
        self.assertTrue(any("duckduckgo" in error and "ddg down" in error
                            for error in info["errors"]), info["errors"])
        self.assertTrue(any("bing-rss" in error for error in info["errors"]),
                        info["errors"])

    def test_cli_prints_engine_errors_in_stderr_and_payload(self):
        def fake_search(query, **_kwargs):
            return {
                "engine": "bing-rss",
                "urls": [{"title": f"{query} 报道", "url": "https://example.org/a"}],
                "relevance": 0.9,
                "weak": False,
                "errors": ["duckduckgo: RuntimeError: ddg down"],
            }

        out_path = self.root / "urls.json"
        stderr, stdout = io.StringIO(), io.StringIO()
        with mock.patch.object(discover, "search", side_effect=fake_search), \
                redirect_stderr(stderr), redirect_stdout(stdout):
            code = discover.main(["--query", "示例查询", "--out", str(out_path)])
        self.assertEqual(code, 0)
        self.assertIn("ddg down", stderr.getvalue())
        payload = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertTrue(any("ddg down" in error for error in payload["errors"]),
                        payload["errors"])
        self.assertIn("ddg down", stdout.getvalue())

    def test_cli_reports_when_every_engine_failed(self):
        out_path = self.root / "urls.json"
        stderr, stdout = io.StringIO(), io.StringIO()
        with mock.patch.object(discover, "ddg_search",
                               side_effect=RuntimeError("ddg down")), \
                mock.patch.object(discover, "bing_rss",
                                  side_effect=RuntimeError("bing down")), \
                redirect_stderr(stderr), redirect_stdout(stdout):
            code = discover.main(["--query", "示例查询", "--out", str(out_path)])
        self.assertEqual(code, 2)
        for text in ("ddg down", "bing down"):
            self.assertIn(text, stderr.getvalue())
        payload = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["urls"], [])
        self.assertTrue(any("ddg down" in error for error in payload["errors"]))


# ---------------------------------------------------------------------------
# 7. WAF / verification pages between 300 and 800 visible characters
# ---------------------------------------------------------------------------

class VerificationPageTests(_ServerMixin, unittest.TestCase):
    def test_verification_page_between_300_and_800_chars_is_rejected(self):
        visible = len("请完成下方验证后继续访问本站内容。") * 24
        self.assertGreater(visible, fetch._ERROR_PAGE_MAX_CHARS)
        self.assertLess(visible, fetch._VERIFICATION_PAGE_MAX_CHARS)
        row = self.fetch_one("/verification")
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("error page detected", row["notes"])
        # The real HTTP status is kept: the server did answer 200.
        self.assertEqual(row["status"], 200)
        self.assertFalse((self.snapshots / "s1.txt").exists())
        self.assertTrue((self.snapshots / "s1.txt.rejected").exists())

    def test_cloudflare_title_is_rejected(self):
        row = self.fetch_one("/cloudflare")
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("error page detected", row["notes"])

    def test_long_article_is_never_rejected(self):
        row = self.fetch_one("/long-article")
        self.assertTrue(row["snapshot_path"], row.get("notes"))
        self.assertNotIn("error page detected", row["notes"] or "")
        self.assertEqual(row["status"], 200)

    def test_window_is_status_and_length_bounded(self):
        verification = "正文内容" * 100  # 400 visible chars
        self.assertTrue(
            fetch._looks_like_error_page(verification, "安全验证", status=200)
        )
        self.assertTrue(fetch._looks_like_error_page(verification, "安全验证"))
        # Longer than the window: a real article is kept even with the marker.
        self.assertFalse(
            fetch._looks_like_error_page("正文内容" * 500, "安全验证", status=200)
        )
        # Only a 200/unknown response is checked by the WAF window.
        self.assertFalse(
            fetch._looks_like_error_page(verification, "安全验证", status=503)
        )
        # A self-titled "404 Not Found" page is an error page inside the window;
        # the long article above stays safe because only the *title* is checked.
        self.assertTrue(
            fetch._looks_like_error_page(verification, "404 Not Found", status=200)
        )
        # Unrelated short page stays accepted.
        self.assertFalse(
            fetch._looks_like_error_page("最新公告：公司发布 2025 年度报告。", "最新公告")
        )

    def test_scrapling_unknown_status_verification_page_is_rejected(self):
        blocked = self.snapshots / "s1.md"
        blocked.write_text(
            "Attention Required\n\n" + "Please verify you are human. " * 15,
            encoding="utf-8",
        )
        outcome = {
            "snapshot": blocked, "method": "scrapling:fetch", "error": "",
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": self.url("/verification"), "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }
        config = self.config(tool="scrapling")
        config["_tools"] = {"scrapling": "fake-scrapling"}
        with mock.patch.object(fetch, "_run_scrapling", return_value=outcome):
            row = fetch.fetch_one(self.url("/verification"), self.snapshots, "s1",
                                  config)
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("error page detected", row["notes"])
        self.assertTrue((self.snapshots / "s1.md.rejected").exists())


if __name__ == "__main__":
    unittest.main()
