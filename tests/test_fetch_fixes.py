"""Regression tests for the six confirmed fetch-layer defects.

Everything runs against a local ``http.server``: no external network, and no
dependency on the developer machine's ``config/local.json`` (every call passes
an explicit config dict).  Covers:

1. real HTTP 404 => failed source, honest status;
2. normal HTML => published_at/publisher/status=200/status_source=http;
3. binary content-type => archived as .bin, never decoded into a text snapshot;
4. max_bytes read cap => truncated note;
5. proxy bypass is the default opener behaviour;
6. source_id append/reuse across two fetch_urls calls.
"""

from __future__ import annotations

import http.server
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch  # noqa: E402
import util  # noqa: E402


NORMAL_HTML = (
    "<html><head><title>2025 年度报告发布</title>"
    '<meta property="article:published_time" content="2025-07-18T10:00:00+08:00">'
    '<meta property="og:site_name" content="示例新闻">'
    "</head><body><h1>2025 年度报告发布</h1>"
    "<p>本报告公布了主要经营数据，正文足够长，不应被误判为错误页。</p></body></html>"
)


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    server_version = "FetchFixTest/1.0"

    def log_message(self, format, *args):  # noqa: A002 - silence test noise
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        self.server.hits[self.path] = self.server.hits.get(self.path, 0) + 1
        path = self.path.split("?", 1)[0]
        if path == "/not-found":
            body = (
                "<html><head><title>404 Not Found</title></head><body>"
                "<h1>404 Not Found</h1>"
                "<p>The requested URL was not found on this server.</p>"
                "</body></html>"
            ).encode("utf-8")
            self._send(404, body, "text/html; charset=utf-8")
        elif path == "/soft-404":
            body = (
                "<html><head><title>404 Not Found</title></head>"
                "<body><p>404 Not Found</p></body></html>"
            ).encode("utf-8")
            self._send(200, body, "text/html; charset=utf-8")
        elif path == "/normal":
            self._send(200, NORMAL_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/pdf":
            body = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"
            self._send(200, body, "application/pdf")
        elif path == "/big":
            body = (
                "<html><head><title>Big Page</title></head><body><p>"
                + ("数据" * 800)
                + "</p></body></html>"
            ).encode("utf-8")
            self._send(200, body, "text/html; charset=utf-8")
        elif path in ("/counted", "/counted2"):
            self._send(200, NORMAL_HTML.encode("utf-8"), "text/html; charset=utf-8")
        else:
            body = b"<title>404 Not Found</title><h1>404 Not Found</h1>"
            self._send(404, body, "text/html; charset=utf-8")


class FetchFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
        cls.httpd.hits = {}
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        self.snapshots = self.run_dir / "snapshots"
        self.snapshots.mkdir(parents=True)
        self.httpd.hits.clear()

    # -- helpers ---------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _config(self, **overrides) -> dict:
        fetch_cfg = {
            "tool": "urllib",
            "mode": "local",
            "timeout_seconds": 5,
            "allow_private_networks": True,
            "use_proxy": False,
        }
        fetch_cfg.update(overrides)
        return {"fetch": fetch_cfg, "_tools": {"scrapling": None}}

    def _fetch_one(self, path: str, **overrides) -> dict:
        return fetch.fetch_one(
            self._url(path), self.snapshots, "s1", self._config(**overrides)
        )

    # -- 1. honest status for a real HTTP 404 ----------------------------
    def test_real_404_is_failed_and_honest(self):
        row = self._fetch_one("/not-found")
        self.assertEqual(row["snapshot_path"], "")
        self.assertEqual(row["status"], 404)
        self.assertEqual(row["status_source"], "http")
        self.assertIn("404", row["notes"])
        self.assertFalse((self.snapshots / "s1.txt").exists())

    def test_soft_404_served_as_200_is_rejected(self):
        row = self._fetch_one("/soft-404")
        self.assertEqual(row["snapshot_path"], "")
        self.assertIn("error page detected", row["notes"])
        self.assertFalse((self.snapshots / "s1.txt").exists())
        self.assertTrue((self.snapshots / "s1.txt.rejected").exists())
        self.assertTrue((self.snapshots / "s1.html.rejected").exists())

    def test_error_page_detection_is_conservative(self):
        self.assertTrue(
            fetch._looks_like_error_page(
                "404 Not Found\n=============\n\nThe requested URL was not found.",
                "404 Not Found",
            )
        )
        self.assertTrue(fetch._looks_like_error_page("页面不存在，请返回首页。", None))
        self.assertFalse(
            fetch._looks_like_error_page("最新公告：公司发布 2025 年度报告。", "最新公告")
        )
        long_text = "这是一篇正常报道。" * 60 + " Not Found in passing."
        self.assertFalse(fetch._looks_like_error_page(long_text, "正常报道"))

    # -- 2. metadata from a normal HTML page -----------------------------
    def test_normal_html_metadata_and_status(self):
        row = self._fetch_one("/normal")
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["status_source"], "http")
        self.assertEqual(row["final_url_source"], "http")
        self.assertEqual(row["published_at"], "2025-07-18T10:00:00+08:00")
        self.assertEqual(row["publisher"], "示例新闻")
        self.assertTrue(row["snapshot_path"].endswith(".txt"))
        self.assertTrue((self.run_dir / row["snapshot_path"]).is_file())
        self.assertEqual(self.httpd.hits.get("/normal"), 1)

    # -- 3. binary content-type ------------------------------------------
    def test_binary_content_type_is_archived_not_decoded(self):
        row = self._fetch_one("/pdf")
        self.assertEqual(row["snapshot_path"], "")
        self.assertEqual(row["content_type"], "application/pdf")
        self.assertIn("unsupported content-type: application/pdf", row["notes"])
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["status_source"], "http")
        self.assertGreater(row["bytes"], 0)
        self.assertFalse((self.snapshots / "s1.txt").exists())
        self.assertFalse((self.snapshots / "s1.html").exists())
        binary = self.snapshots / "s1.bin"
        self.assertTrue(binary.is_file())
        self.assertTrue(binary.read_bytes().startswith(b"%PDF-1.4"))

    # -- 4. max_bytes read cap -------------------------------------------
    def test_max_bytes_truncates_and_notes_it(self):
        row = self._fetch_one("/big", max_bytes=100)
        self.assertTrue(row["snapshot_path"])
        self.assertIn("truncated at 100 bytes", row["notes"])
        self.assertLessEqual(row["bytes"], 100)
        self.assertLessEqual((self.run_dir / row["snapshot_path"]).stat().st_size, 100)

    # -- 5. proxy bypass -------------------------------------------------
    def test_proxy_bypassed_by_default(self):
        dead_proxy = {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
        original = urllib.request.getproxies
        urllib.request.getproxies = lambda: dict(dead_proxy)
        try:
            opener = fetch._opener()
            self.assertNotIn(
                "ProxyHandler", [handler.__class__.__name__ for handler in opener.handlers]
            )
            self.assertFalse(
                [handler for handler in opener.handlers
                 if isinstance(handler, urllib.request.ProxyHandler)
                 and getattr(handler, "proxies", None)]
            )
            direct = fetch.fetch_one(
                self._url("/normal"), self.snapshots, "s1", self._config()
            )
            self.assertTrue(direct.get("snapshot_path"), direct.get("notes"))
            proxied = fetch.fetch_one(
                self._url("/counted2"), self.snapshots, "s2",
                self._config(use_proxy=True),
            )
            self.assertEqual(proxied["snapshot_path"], "")
        finally:
            urllib.request.getproxies = original

    # -- 6. stable source_id, append and reuse ---------------------------
    def test_source_ids_append_and_reuse(self):
        first = fetch.fetch_urls(
            self.run_dir, [{"url": self._url("/counted")}], self._config(), retries=0
        )
        self.assertEqual([row["source_id"] for row in first], ["s1"])
        self.assertEqual(self.httpd.hits.get("/counted"), 1)

        second = fetch.fetch_urls(
            self.run_dir,
            [{"url": self._url("/counted")}, {"url": self._url("/normal")}],
            self._config(),
            retries=0,
        )
        self.assertEqual([row["source_id"] for row in second], ["s1", "s2"])
        self.assertTrue(all(row.get("snapshot_path") for row in second))
        self.assertEqual(self.httpd.hits.get("/counted"), 1)  # reused, not re-fetched
        self.assertEqual(self.httpd.hits.get("/normal"), 1)

        rows = util.read_jsonl(self.run_dir / "sources.jsonl")
        self.assertEqual([row["source_id"] for row in rows], ["s1", "s2"])

        third = fetch.fetch_urls(
            self.run_dir, [{"url": self._url("/counted")}], self._config(),
            retries=0, reuse=False,
        )
        self.assertEqual([row["source_id"] for row in third], ["s3"])
        self.assertEqual(self.httpd.hits.get("/counted"), 2)
        rows = util.read_jsonl(self.run_dir / "sources.jsonl")
        self.assertEqual([row["source_id"] for row in rows], ["s1", "s2", "s3"])
        self.assertTrue(all(row.get("snapshot_path") for row in rows))

    # -- extra: agent fallback must fire in the default local mode -------
    def test_agent_fallback_runs_in_local_mode(self):
        mock_agent = ROOT / "tests" / "mock_fetch_agent.py"
        command = f'"{sys.executable}" "{mock_agent}"'
        row = fetch.fetch_one(
            "http://127.0.0.1:1/unreachable", self.snapshots, "s1",
            self._config(agent_command=command),
        )
        self.assertTrue(str(row["method"]).startswith("agent:"))
        self.assertTrue(row["snapshot_path"])
        self.assertEqual(row["status_source"], "unknown")
        self.assertEqual(row["final_url_source"], "assumed")

    # -- extra: Scrapling timeouts + status honesty + HTML metadata ------
    def test_scrapling_timeouts_status_and_metadata(self):
        calls: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            calls.append(list(cmd))
            if cmd[1:3] == ["extract", "get"]:
                return subprocess.CompletedProcess(cmd, 1, "", "get failed")
            Path(cmd[4]).write_text(
                "<html><head><title>抓取页</title>"
                '<meta property="article:published_time" content="2025-01-02">'
                "</head><body><p>正文。</p></body></html>",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(fetch.subprocess, "run", side_effect=fake_run):
            outcome = fetch._run_scrapling(
                "fake-scrapling", self._url("/normal"), self.snapshots, "s1", 7
            )
        self.assertEqual([call[1:3] for call in calls],
                         [["extract", "get"], ["extract", "fetch"]])
        self.assertIn("--timeout", calls[0])
        self.assertEqual(calls[0][calls[0].index("--timeout") + 1], "7")
        self.assertIn("--timeout", calls[1])
        self.assertEqual(calls[1][calls[1].index("--timeout") + 1], "7000")
        self.assertIsNone(outcome["status"])
        self.assertEqual(outcome["status_source"], "unknown")
        self.assertEqual(outcome["metadata"]["published_at"], "2025-01-02")

    def test_scrapling_get_success_keeps_status_unknown(self):
        def fake_run(cmd, **_kwargs):
            Path(cmd[4]).write_text("# 正常来源\n\n正文内容。", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(fetch.subprocess, "run", side_effect=fake_run):
            outcome = fetch._run_scrapling(
                "fake-scrapling", self._url("/normal"), self.snapshots, "s1", 5
            )
        self.assertEqual(outcome["method"], "scrapling:get")
        self.assertIsNone(outcome["status"])
        self.assertEqual(outcome["status_source"], "unknown")
        self.assertEqual(outcome["snapshot"], self.snapshots / "s1.md")


if __name__ == "__main__":
    unittest.main()
