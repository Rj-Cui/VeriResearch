from __future__ import annotations

import http.server
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch  # noqa: E402
import util  # noqa: E402


class FetchTests(unittest.TestCase):
    def test_normalize_urls_dedup(self):
        rows = fetch._normalize_urls([
            {"title": "a", "url": "https://example.com/a"},
            {"title": "b", "url": "https://example.com/a"},
            {"title": "c", "url": "https://example.com/b"},
        ])
        self.assertEqual([row["url"] for row in rows], [
            "https://example.com/a", "https://example.com/b"
        ])

    def test_extract_metadata(self):
        html = """
        <html><head>
        <meta property="og:site_name" content="Example News">
        <meta property="article:published_time" content="2025-07-18T10:00:00+08:00">
        </head></html>
        """
        metadata = fetch._extract_metadata(html)
        self.assertEqual(metadata["publisher"], "Example News")
        self.assertEqual(metadata["published_at"], "2025-07-18T10:00:00+08:00")

    def test_validate_url_blocks_private(self):
        ok, reason = fetch.validate_url("http://127.0.0.1:8000/a")
        self.assertFalse(ok)
        self.assertIn("private", reason)
        ok, _reason = fetch.validate_url("http://127.0.0.1:8000/a", allow_private=True)
        self.assertTrue(ok)
        ok, reason = fetch.validate_url("file:///C:/secret.txt")
        self.assertFalse(ok)
        self.assertIn("scheme", reason)

    def test_fetch_one_blocks_private_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "snapshots"
            row = fetch.fetch_one(
                "http://127.0.0.1:1/a", out, "s1",
                {"fetch": {"tool": "urllib", "allow_private_networks": False}},
            )
            self.assertEqual(row["snapshot_path"], "")
            self.assertIn("blocked URL", row["notes"])

    def test_agent_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "snapshots"
            out.mkdir()
            mock = ROOT / "tests" / "mock_fetch_agent.py"
            command = f'"{sys.executable}" "{mock}"'
            path, method, error = fetch._agent_fetch(
                "https://example.com/a", out, "s1",
                {"fetch": {"agent_command": command, "timeout_seconds": 10}}, 10,
            )
            self.assertIsNotNone(path)
            self.assertEqual(error, "")
            self.assertIn("mock agent", path.read_text(encoding="utf-8"))
            self.assertTrue(method.startswith("agent:"))

    def test_fetch_urls_agent_mode_parallel(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            mock = ROOT / "tests" / "mock_fetch_agent.py"
            command = f'"{sys.executable}" "{mock}"'
            results = fetch.fetch_urls(
                run_dir,
                [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}],
                {
                    "fetch": {
                        "mode": "agent",
                        "agent_command": command,
                        "timeout_seconds": 10,
                        "allow_private_networks": True,
                    },
                    "_tools": {"scrapling": None},
                },
                max_parallel=2, per_domain=2, retries=0,
            )
            self.assertEqual(len(results), 2)
            self.assertTrue(all(row.get("snapshot_path") for row in results))
            self.assertTrue(all(str(row.get("method", "")).startswith("agent:") for row in results))

    def test_dedup_same_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            site.mkdir()
            (site / "a.html").write_text("<title>A</title><p>same</p>", encoding="utf-8")
            (site / "b.html").write_text("<title>B</title><p>same</p>", encoding="utf-8")
            handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(
                *a, directory=str(site), **kw
            )
            httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                run_dir = Path(tmp) / "run"
                run_dir.mkdir()
                urls = [
                    {"url": f"http://127.0.0.1:{port}/a.html"},
                    {"url": f"http://127.0.0.1:{port}/b.html"},
                ]
                results = fetch.fetch_urls(
                    run_dir, urls,
                    {"fetch": {"tool": "urllib", "mode": "local", "timeout_seconds": 5,
                               "allow_private_networks": True},
                     "_tools": {"scrapling": None}},
                    max_parallel=2, per_domain=2, retries=0,
                )
                self.assertEqual(len(results), 2)
                self.assertTrue(all(row.get("snapshot_path") for row in results))
                hashes = {row["content_hash"] for row in results}
                self.assertEqual(len(hashes), 1)
                self.assertTrue(any("duplicate of" in (row.get("notes") or "") for row in results))
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
