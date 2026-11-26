"""R5: unit + end-to-end tests for the ``fetch_one`` stage split.

The R5 refactor moved option parsing, the stage dispatch loop and the row
construction out of ``fetch_one`` into testable helpers.  These tests pin the
extracted contract:

* ``_resolve_fetch_plan`` option parsing (defaults, explicit values, cap);
* ``_stage_plan`` / ``_fetch_via_stages`` stage order and fallback semantics
  (``mode=agent`` calls the agent once, ``mode=local`` keeps it as the last
  fallback, the first successful stage wins);
* ``_finalize_fetch_row`` source-row fields (hash, bytes, snapshot path, title,
  notes, raw_html_sha256) and error-page rejection;
* one end-to-end fetch through a local HTTP server (no external network).

Each call passes an explicit config dict, so the developer machine's
``config/local.json`` cannot influence the result.
"""

from __future__ import annotations

import ast
import hashlib
import http.server
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch  # noqa: E402


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class ResolveFetchPlanTests(unittest.TestCase):
    def test_defaults_match_documented_fetch_config(self):
        plan = fetch._resolve_fetch_plan({})
        self.assertEqual(plan["timeout"], 45)
        self.assertEqual(plan["tool"], "auto")
        self.assertEqual(plan["mode"], "local")
        self.assertIsNone(plan["agent_command"])
        self.assertIsNone(plan["exe"])
        self.assertFalse(plan["allow_private"])
        self.assertFalse(plan["use_proxy"])
        self.assertEqual(plan["max_bytes"], fetch.DEFAULT_MAX_BYTES)

    def test_explicit_values_are_used(self):
        plan = fetch._resolve_fetch_plan({
            "fetch": {
                "timeout_seconds": 3,
                "tool": "none",
                "mode": "agent",
                "agent_command": "python mock.py",
                "allow_private_networks": True,
                "use_proxy": True,
                "max_bytes": 1234,
            },
            "_tools": {"scrapling": "scrapling.exe"},
        })
        self.assertEqual(plan["timeout"], 3)
        self.assertEqual(plan["tool"], "none")
        self.assertEqual(plan["mode"], "agent")
        self.assertEqual(plan["agent_command"], "python mock.py")
        self.assertEqual(plan["exe"], "scrapling.exe")
        self.assertTrue(plan["allow_private"])
        self.assertTrue(plan["use_proxy"])
        self.assertEqual(plan["max_bytes"], 1234)

    def test_bad_max_bytes_falls_back(self):
        self.assertEqual(
            fetch._resolve_fetch_plan({"fetch": {"max_bytes": "nope"}})["max_bytes"],
            fetch.DEFAULT_MAX_BYTES,
        )
        self.assertEqual(
            fetch._resolve_fetch_plan({"fetch": {"max_bytes": 0}})["max_bytes"], 1
        )

    def test_falsey_scrapling_entry_becomes_none(self):
        self.assertIsNone(
            fetch._resolve_fetch_plan({"_tools": {"scrapling": ""}})["exe"]
        )


class StageOrderTests(unittest.TestCase):
    """Stage-order semantics the split must keep (single dispatch per backend)."""

    def test_local_mode_keeps_agent_as_last_fallback(self):
        self.assertEqual(fetch._stage_plan("local", "auto", False, True),
                         ["urllib", "agent"])

    def test_agent_mode_calls_agent_once(self):
        plan = fetch._stage_plan("agent", "auto", True, True)
        self.assertEqual(plan, ["agent", "scrapling", "urllib"])
        self.assertEqual(plan.count("agent"), 1)

    def test_tool_none_never_selects_scrapling(self):
        self.assertEqual(fetch._stage_plan("local", "none", True, False),
                         ["urllib"])

    def test_missing_backends_are_dropped(self):
        self.assertEqual(fetch._stage_plan("agent", "auto", False, False),
                         ["urllib"])


class FetchViaStagesTests(unittest.TestCase):
    """The extracted dispatcher runs one pass in plan order, first success wins."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "snapshots"
        self.out.mkdir()
        self.calls: list[str] = []

    @staticmethod
    def _failure(method: str, error: str) -> dict:
        return {
            "snapshot": None, "method": method, "error": error,
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": "https://example.test/a",
            "final_url_source": "assumed", "metadata": {}, "notes": None,
        }

    def test_local_mode_urllib_then_agent_fallback(self):
        plan = fetch._resolve_fetch_plan({
            "fetch": {"mode": "local", "tool": "none", "agent_command": "mock"},
            "_tools": {"scrapling": None},
        })
        snapshot = self.out / "s1.md"
        snapshot.write_text("agent fallback", encoding="utf-8")

        def fake_urllib(url, out_dir, source_id, timeout, **kwargs):
            self.calls.append("urllib")
            return self._failure("urllib", "urllib boom")

        def fake_agent(url, out_dir, source_id, config, timeout):
            self.calls.append("agent")
            return {
                "snapshot": snapshot, "method": "agent:mock", "error": "",
                "status": None, "status_source": "unknown",
                "content_type": None, "final_url": url,
                "final_url_source": "assumed", "metadata": {}, "notes": None,
            }

        with mock.patch.object(fetch, "_urllib_fetch", side_effect=fake_urllib), \
                mock.patch.object(fetch, "_agent_outcome", side_effect=fake_agent):
            outcome, errors = fetch._fetch_via_stages(
                "https://example.test/a", self.out, "s1", {"fetch": {}}, plan
            )

        self.assertEqual(self.calls, ["urllib", "agent"])
        self.assertEqual(errors, ["urllib boom"])
        self.assertEqual(outcome["snapshot"], snapshot)

    def test_agent_mode_never_calls_agent_twice(self):
        plan = fetch._resolve_fetch_plan({
            "fetch": {"mode": "agent", "tool": "none", "agent_command": "mock"},
            "_tools": {"scrapling": None},
        })

        def fake_agent(url, out_dir, source_id, config, timeout):
            self.calls.append("agent")
            return self._failure("agent", "agent down")

        def fake_urllib(url, out_dir, source_id, timeout, **kwargs):
            self.calls.append("urllib")
            return self._failure("urllib", "urllib down")

        with mock.patch.object(fetch, "_agent_outcome", side_effect=fake_agent), \
                mock.patch.object(fetch, "_urllib_fetch", side_effect=fake_urllib):
            outcome, errors = fetch._fetch_via_stages(
                "https://example.test/a", self.out, "s1", {"fetch": {}}, plan
            )

        self.assertEqual(self.calls, ["agent", "urllib"])
        self.assertEqual(errors, ["agent down", "urllib down"])
        self.assertIsNone(outcome.get("snapshot"))

    def test_first_success_stops_the_loop(self):
        plan = fetch._resolve_fetch_plan({
            "fetch": {"mode": "local", "tool": "none", "agent_command": "mock"},
            "_tools": {"scrapling": None},
        })
        snapshot = self.out / "s1.txt"
        snapshot.write_text("ok", encoding="utf-8")
        urllib_outcome = {
            "snapshot": snapshot, "method": "urllib", "error": "",
            "status": 200, "status_source": "http", "content_type": "text/plain",
            "final_url": "https://example.test/a", "final_url_source": "http",
            "metadata": {}, "notes": None,
        }

        def fake_urllib(url, out_dir, source_id, timeout, **kwargs):
            self.calls.append("urllib")
            return urllib_outcome

        def fake_agent(url, out_dir, source_id, config, timeout):
            self.calls.append("agent")
            return self._failure("agent", "must not run")

        with mock.patch.object(fetch, "_urllib_fetch", side_effect=fake_urllib), \
                mock.patch.object(fetch, "_agent_outcome", side_effect=fake_agent):
            outcome, errors = fetch._fetch_via_stages(
                "https://example.test/a", self.out, "s1", {"fetch": {}}, plan
            )

        self.assertEqual(self.calls, ["urllib"])
        self.assertEqual(errors, [])
        self.assertEqual(outcome, urllib_outcome)

    def test_expired_deadline_is_reported_not_fetched(self):
        plan = fetch._resolve_fetch_plan({"fetch": {"tool": "none"}})
        with mock.patch.object(fetch, "_Deadline") as deadline_cls, \
                mock.patch.object(fetch, "_urllib_fetch") as urllib_mock:
            deadline_cls.return_value.stage_timeout.return_value = None
            outcome, errors = fetch._fetch_via_stages(
                "https://example.test/a", self.out, "s1",
                {"fetch": {"deadline_seconds": 1}}, plan,
            )
        urllib_mock.assert_not_called()
        self.assertEqual(outcome, {})
        self.assertTrue(errors)
        self.assertIn("fetch deadline", errors[0])
        self.assertIn("urllib", errors[0])


class FinalizeFetchRowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / "run"
        self.out = self.run_dir / "snapshots"
        self.out.mkdir(parents=True)
        self.url = "https://example.test/a"

    def _make_outcome(self, **overrides) -> dict:
        outcome = {
            "snapshot": self.out / "s1.txt", "method": "urllib", "error": "",
            "status": 200, "status_source": "http",
            "content_type": "text/html; charset=utf-8",
            "final_url": "https://example.test/final",
            "final_url_source": "http", "metadata": {}, "notes": None,
        }
        outcome.update(overrides)
        return outcome

    def test_success_row_fields(self):
        text = "第一行标题内容足够长\n营业收入 440 亿元。"
        snapshot = self.out / "s1.txt"
        # Write bytes (not text mode): text-mode newline translation would add
        # a platform-dependent CR and make the byte/hash assertions wrong.
        snapshot.write_bytes(text.encode("utf-8"))
        raw = b"<html><head><title>document title</title></head><body>x</body></html>"
        (self.out / "s1.html").write_bytes(raw)
        outcome = self._make_outcome(
            metadata={"publisher": "示例出版社", "published_at": "2025-07-18"}
        )

        row = fetch._finalize_fetch_row(self.url, self.out, "s1", outcome, [], None)

        self.assertEqual(row["source_id"], "s1")
        self.assertEqual(row["url"], self.url)
        self.assertEqual(row["final_url"], "https://example.test/final")
        self.assertEqual(row["final_url_source"], "http")
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["status_source"], "http")
        self.assertEqual(row["method"], "urllib")
        self.assertEqual(row["content_type"], "text/html; charset=utf-8")
        self.assertEqual(row["snapshot_path"], "snapshots/s1.txt")
        self.assertEqual(row["bytes"], len(text.encode("utf-8")))
        self.assertEqual(row["content_hash"], _sha256(text.encode("utf-8")))
        self.assertEqual(row["publisher"], "示例出版社")
        self.assertEqual(row["published_at"], "2025-07-18")
        self.assertEqual(row["title"], "第一行标题内容足够长")
        self.assertEqual(row["raw_html_sha256"], _sha256(raw))
        self.assertIn("raw_html_sha256 recorded", row["notes"])
        self.assertIn("fetched_at", row)

    def test_notes_merge_stage_errors_and_backend_notes(self):
        (self.out / "s1.txt").write_text("正文内容足够长的一段文字。", encoding="utf-8")
        outcome = self._make_outcome(notes="truncated at 100 bytes", status=None,
                                status_source=None)
        row = fetch._finalize_fetch_row(
            self.url, self.out, "s1", outcome, ["HTTP 500: boom", ""], None
        )
        self.assertEqual(row["notes"], "HTTP 500: boom; truncated at 100 bytes")
        self.assertEqual(row["status_source"], "unknown")
        self.assertNotIn("raw_html_sha256", row)

    def test_title_override_wins(self):
        (self.out / "s1.txt").write_text("第一行内容足够长了\n正文。", encoding="utf-8")
        row = fetch._finalize_fetch_row(
            self.url, self.out, "s1", self._make_outcome(), [], "自定义标题"
        )
        self.assertEqual(row["title"], "自定义标题")

    def test_error_page_is_rejected_and_reported_as_failure(self):
        snapshot = self.out / "s1.txt"
        body = "页面不存在\n抱歉，您访问的页面不存在。"
        snapshot.write_bytes(body.encode("utf-8"))
        (self.out / "s1.html").write_bytes(b"<title>404 Not Found</title>")

        row = fetch._finalize_fetch_row(
            self.url, self.out, "s1", self._make_outcome(), [], None
        )

        self.assertEqual(row["snapshot_path"], "")
        self.assertEqual(row["status"], 200)  # real HTTP status is kept
        self.assertEqual(row["status_source"], "http")
        self.assertIn("error page detected", row["notes"])
        self.assertEqual(row["bytes"], len(body.encode("utf-8")))
        self.assertFalse(snapshot.exists())
        self.assertTrue((self.out / "s1.txt.rejected").is_file())
        self.assertTrue((self.out / "s1.html.rejected").is_file())

    def test_unknown_status_becomes_canonical_404_when_rejecting(self):
        snapshot = self.out / "s1.md"
        snapshot.write_text("安全验证\n请完成安全验证。", encoding="utf-8")
        outcome = self._make_outcome(
            snapshot=snapshot, method="agent:mock", status=None,
            status_source="unknown", content_type=None,
        )
        row = fetch._finalize_fetch_row(self.url, self.out, "s1", outcome, [], None)
        self.assertEqual(row["snapshot_path"], "")
        self.assertEqual(row["status"], 404)
        self.assertEqual(row["status_source"], "unknown")
        self.assertIn("error page detected", row["notes"])


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    server_version = "R5FetchTest/1.0"

    def log_message(self, format, *args):  # noqa: A002 - silence test noise
        pass

    def _send(self, status: int, body: bytes,
              content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - stdlib callback
        path = self.path.split("?", 1)[0]
        self.server.hits[path] = self.server.hits.get(path, 0) + 1
        if path == "/ok":
            self._send(200, (
                "<html><head><title>R5 本地服务器页面</title></head><body>"
                "<p>本地测试正文，包含数字 440。</p></body></html>"
            ).encode("utf-8"))
        elif path == "/missing":
            self._send(404, b"<html><title>404 Not Found</title></html>")
        elif path == "/flaky":
            attempt = self.server.flaky
            self.server.flaky += 1
            if attempt < 2:
                self._send(500, b"<html><title>500</title></html>")
            else:
                self._send(200, (
                    "<html><head><title>R5 flaky ok</title></head><body>"
                    "<p>第三次请求成功，营收 440 亿元。</p></body></html>"
                ).encode("utf-8"))
        else:
            self._send(404, b"<html><title>404 Not Found</title></html>")


class LocalServerEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
        cls.httpd.hits = {}
        cls.httpd.flaky = 0
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / "run"
        self.snapshots = self.run_dir / "snapshots"
        self.snapshots.mkdir(parents=True)
        self.httpd.hits.clear()
        self.httpd.flaky = 0

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def test_fetch_urls_real_404_retry_and_snapshot(self):
        config = {
            "fetch": {
                "tool": "none", "mode": "local", "timeout_seconds": 5,
                "allow_private_networks": True, "use_proxy": False,
            },
            "_tools": {"scrapling": None},
        }
        with mock.patch.object(fetch, "_sleep", lambda seconds: None):
            results = fetch.fetch_urls(
                self.run_dir,
                [
                    {"url": self._url("/ok")},
                    {"url": self._url("/missing")},
                    {"url": self._url("/flaky")},
                ],
                config,
                max_parallel=1, per_domain=1, retries=2, reuse=False,
            )
        by_path = {row["url"]: row for row in results}

        ok = by_path[self._url("/ok")]
        self.assertTrue(ok["snapshot_path"])
        self.assertEqual(ok["status"], 200)
        self.assertEqual(ok["status_source"], "http")
        self.assertIn("本地测试正文", ok["title"] or "")
        snapshot = self.run_dir / ok["snapshot_path"]
        self.assertEqual(ok["content_hash"], _sha256(snapshot.read_bytes()))
        self.assertTrue(ok.get("raw_html_sha256"))

        missing = by_path[self._url("/missing")]
        self.assertEqual(missing["snapshot_path"], "")
        self.assertEqual(missing["status"], 404)
        self.assertIn("HTTP 404", missing["notes"])
        self.assertEqual(self.httpd.hits.get("/missing"), 1)  # 4xx is final

        flaky = by_path[self._url("/flaky")]
        self.assertTrue(flaky["snapshot_path"])
        self.assertEqual(flaky["status"], 200)
        self.assertEqual(self.httpd.hits.get("/flaky"), 3)  # two 5xx retried


class FetchOneSizeTests(unittest.TestCase):
    """The refactor contract: ``fetch_one`` is a small orchestrator."""

    def test_fetch_one_and_extracted_helpers_stay_small(self):
        source = (ROOT / "scripts" / "fetch.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        lengths = {
            node.name: (node.end_lineno or node.lineno) - node.lineno + 1
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertLessEqual(lengths["fetch_one"], 80)
        for name in (
            "_resolve_fetch_plan", "_fetch_via_stages", "_finalize_fetch_row",
            "_read_snapshot_artifacts", "_error_page_row",
        ):
            self.assertLessEqual(lengths[name], 60, f"{name} is too long")


if __name__ == "__main__":
    unittest.main()
