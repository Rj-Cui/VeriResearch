"""Round-3 P2 regressions for ``scripts/ingest.py`` (input parsing).

Every fixture is built in memory / in a ``TemporaryDirectory`` with the
standard library (``zipfile`` / ``zlib``): no network, no checked-in binary and
nothing written to ``runs/``.  Covered:

* ``.docx`` zip bombs -- entry count / single entry / total size / compression
  ratio are checked from ``ZipInfo`` metadata *before* parsing;
* stdlib ``.pdf`` Flate bombs -- decompressed output cap, compression ratio and
  page-count cap;
* ``pdftotext`` discovery -- a shim in the current directory is never executed;
  only absolute executables in absolute PATH directories are accepted;
* HTML ``<script>``/``<style>`` state machine -- ``</script>`` inside a JS
  string no longer leaks code, an unterminated block keeps the remaining page;
* cp1252 mojibake is no longer accepted as the report body (readability ratio
  downgrade + explicit failure with encoding guidance);
* oversized report files fail readably.
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ingest  # noqa: E402

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------

def _docx_document(text: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>'
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
        "</w:body></w:document>"
    ).encode("utf-8")


def _write_zip(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)


def _write_docx(path: Path, text: str = "第一段：营收 12.35 亿元") -> None:
    _write_zip(
        path,
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": _docx_document(text),
        },
    )


def _pdf_stream_pdf(content: bytes, *, flate: bool = False) -> bytes:
    """Minimal one-page PDF; the stdlib parser scans ``stream`` blocks."""
    stream = zlib.compress(content) if flate else content
    filter_entry = b" /Filter [/FlateDecode]" if flate else b""
    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Length " + str(len(stream)).encode() + filter_entry
        + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n"
        b"trailer\n<< /Size 5 /Root 1 0 R >>\n%%EOF\n"
    )


def _many_pages_pdf(count: int) -> bytes:
    pages = b"".join(
        f"{index} 0 obj\n<< /Type /Page >>\nendobj\n".encode()
        for index in range(1, count + 1)
    )
    return b"%PDF-1.4\n" + pages + b"%%EOF\n"


def _plain_text_pdf() -> bytes:
    return _pdf_stream_pdf(
        b"BT /F1 12 Tf 72 720 Td (Revenue 12.35 billion) Tj ET"
    )


def _fake_pdftotext(directory: Path) -> Path:
    name = "pdftotext.exe" if os.name == "nt" else "pdftotext"
    target = directory / name
    target.write_bytes(b"MZ-fake-binary\n" if os.name == "nt" else b"#!/bin/sh\nexit 1\n")
    if os.name != "nt":
        target.chmod(0o755)
    return target


@contextlib.contextmanager
def _chdir(target: Path):
    previous = os.getcwd()
    os.chdir(target)
    try:
        yield
    finally:
        os.chdir(previous)


@contextlib.contextmanager
def _stdlib_pdf_only():
    """Force the stdlib PDF backend regardless of installed optional libraries."""
    with mock.patch.object(ingest, "_module_available", return_value=False), \
            mock.patch.object(ingest, "_find_pdftotext", return_value=None):
        yield


def _read_ok(path: Path) -> tuple[str, str]:
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        text = ingest.read_report_text(path)
    return text, stderr.getvalue()


def _read_rejected(testcase: unittest.TestCase, path: Path) -> tuple[SystemExit, str]:
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        with testcase.assertRaises(SystemExit) as caught:
            ingest.read_report_text(path)
    return caught.exception, stderr.getvalue()


def _assert_rc2(testcase: unittest.TestCase, exc: SystemExit, stderr: str,
                message: str, fragments: tuple[str, ...], path: Path) -> None:
    testcase.assertEqual(getattr(exc, "code", None), 2, message)
    for fragment in fragments:
        testcase.assertIn(fragment, message)
        testcase.assertIn(fragment, stderr)
    testcase.assertIn(str(path), message)
    testcase.assertNotIn("Traceback", message)


class _TempMixin(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vr-r3-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def path(self, name: str) -> Path:
        return self.tmp / name


# ---------------------------------------------------------------------------
# 6. read_report_text: missing / empty / oversized inputs
# ---------------------------------------------------------------------------

class ReportSizeTests(_TempMixin):
    def test_oversized_report_is_rejected_readably(self) -> None:
        path = self.path("huge.txt")
        path.write_bytes(b"a" * 4096)
        with mock.patch.object(ingest, "_MAX_REPORT_BYTES", 1024):
            exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("过大", "上限"), path)

    def test_missing_and_empty_reports_still_readable(self) -> None:
        missing = self.path("nope.md")
        empty = self.path("empty.md")
        empty.write_bytes(b"")
        with self.assertRaises(SystemExit) as missing_exc:
            ingest.read_report_text(missing)
        self.assertIn("文件不存在", str(missing_exc.exception))
        with self.assertRaises(SystemExit) as empty_exc:
            ingest.read_report_text(empty)
        self.assertIn("文件为空", str(empty_exc.exception))


# ---------------------------------------------------------------------------
# 1. .docx zip bombs
# ---------------------------------------------------------------------------

class DocxBombTests(_TempMixin):
    def test_compression_ratio_bomb_30kb_to_31mb(self) -> None:
        # The reported bomb: ~30 KB of zip that claims 31 MB uncompressed.
        path = self.path("bomb.docx")
        _write_zip(
            path,
            {
                "word/document.xml": _docx_document("正文"),
                "word/pad.bin": b"\0" * (31 * 1024 * 1024),
            },
        )
        self.assertLess(path.stat().st_size, 64 * 1024, "夹具本身应远小于解压后大小")
        exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc),
                    ("压缩比", "zip 炸弹", "docx"), path)

    def test_single_entry_over_50mb_is_rejected(self) -> None:
        path = self.path("big-entry.docx")
        _write_zip(
            path,
            {
                "word/document.xml": _docx_document("正文"),
                "word/pad.bin": b"\0" * (51 * 1024 * 1024),
            },
        )
        exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("单条目", "上限"), path)

    def test_total_uncompressed_over_200mb_is_rejected(self) -> None:
        path = self.path("big-total.docx")
        padding = b"\0" * (45 * 1024 * 1024)
        entries = {"word/document.xml": _docx_document("正文")}
        for index in range(5):
            entries[f"word/pad{index}.bin"] = padding
        _write_zip(path, entries)
        exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("总大小", "上限"), path)

    def test_too_many_entries_is_rejected_before_parsing(self) -> None:
        # No word/document.xml on purpose: the limit check must run first and
        # report the bomb, not a missing entry.
        path = self.path("many-entries.docx")
        _write_zip(path, {f"word/part{index}.xml": b"<x/>" for index in range(2001)})
        exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("条目过多", "上限"), path)
        self.assertNotIn("word/document.xml", str(exc))

    def test_normal_docx_still_parses(self) -> None:
        path = self.path("report.docx")
        _write_docx(path)
        text, _stderr = _read_ok(path)
        self.assertIn("12.35 亿元", text)


# ---------------------------------------------------------------------------
# 2. stdlib PDF Flate output / page caps
# ---------------------------------------------------------------------------

class PdfLimitTests(_TempMixin):
    def test_flate_bomb_output_cap(self) -> None:
        # 2 MB output against a patched 1 MB cap: the process must fail before
        # allocating the whole stream.
        path = self.path("flate-bomb.pdf")
        path.write_bytes(_pdf_stream_pdf(
            b"BT (" + b"1" * (2 * 1024 * 1024) + b") Tj ET", flate=True
        ))
        with _stdlib_pdf_only(), \
                mock.patch.object(ingest, "_PDF_MAX_DECOMPRESSED_BYTES", 1 << 20):
            exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("解压超限", "PDF 炸弹"), path)

    def test_flate_ratio_bomb_20kb_pdf_to_20mb(self) -> None:
        # The reported exploit: a ~20 KB PDF whose Flate stream inflates to
        # 20 MB.  Default (100 MB) output cap alone would allow it, so the
        # per-stream ratio guard must reject it.
        content = b"BT (" + b"0" * (20 * 1024 * 1024) + b") Tj ET"
        path = self.path("ratio-bomb.pdf")
        path.write_bytes(_pdf_stream_pdf(content, flate=True))
        self.assertLess(path.stat().st_size, 64 * 1024, "夹具本身应只有 ~20 KB")
        with _stdlib_pdf_only():
            exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc),
                    ("压缩比", "PDF 炸弹"), path)

    def test_page_count_over_500_is_rejected(self) -> None:
        path = self.path("many-pages.pdf")
        path.write_bytes(_many_pages_pdf(501))
        with _stdlib_pdf_only():
            exc, stderr = _read_rejected(self, path)
        _assert_rc2(self, exc, stderr, str(exc), ("页数 501", "上限 500"), path)

    def test_500_pages_is_not_rejected_by_page_cap(self) -> None:
        path = self.path("pages-500.pdf")
        path.write_bytes(_many_pages_pdf(500))
        with _stdlib_pdf_only():
            exc, _stderr = _read_rejected(self, path)
        self.assertNotEqual(getattr(exc, "code", None), 2)
        self.assertNotIn("页数 500 超过", str(exc))

    def test_page_counter_ignores_page_objects_inside_streams(self) -> None:
        data = _pdf_stream_pdf(b"BT (/Type /Page) Tj ET")
        # One real page object outside the stream + one marker inside it.
        self.assertEqual(ingest._count_pdf_pages(data), 1)

    def test_normal_flate_pdf_still_extracts(self) -> None:
        path = self.path("ok.pdf")
        path.write_bytes(_pdf_stream_pdf(
            b"BT /F1 12 Tf 72 720 Td (Revenue 12.35 billion) Tj ET", flate=True
        ))
        text, stderr = _read_ok(path)
        self.assertIn("Revenue 12.35", text)
        self.assertIn("pdf_backend=", stderr)


# ---------------------------------------------------------------------------
# 3. pdftotext discovery must not execute CWD code
# ---------------------------------------------------------------------------

class PdftotextDiscoveryTests(_TempMixin):
    def test_relative_which_hit_is_rejected(self) -> None:
        with mock.patch.object(ingest.shutil, "which",
                               return_value=os.path.join(".", "pdftotext.bat")):
            self.assertIsNone(ingest._find_pdftotext())

    def test_which_hit_outside_absolute_path_dirs_is_rejected(self) -> None:
        elsewhere = self.tmp / "not-on-path"
        elsewhere.mkdir()
        fake = _fake_pdftotext(elsewhere)
        on_path = self.tmp / "empty-path-dir"
        on_path.mkdir()
        with mock.patch.object(ingest.shutil, "which", return_value=str(fake)), \
                mock.patch.dict(os.environ, {"PATH": str(on_path)}):
            self.assertIsNone(ingest._find_pdftotext())

    def test_which_hit_in_absolute_path_dir_is_accepted(self) -> None:
        bindir = self.tmp / "bin"
        bindir.mkdir()
        fake = _fake_pdftotext(bindir)
        with mock.patch.object(ingest.shutil, "which", return_value=str(fake)), \
                mock.patch.dict(os.environ, {"PATH": str(bindir)}):
            found = ingest._find_pdftotext()
        self.assertIsNotNone(found)
        self.assertEqual(Path(found), fake.resolve())

    def test_absolute_cwd_hit_is_rejected(self) -> None:
        # Even when the CWD appears on PATH as an absolute directory, a
        # binary located in the CWD itself is not trusted.
        bindir = self.tmp / "cwd-bin"
        bindir.mkdir()
        fake = _fake_pdftotext(bindir)
        with _chdir(bindir), \
                mock.patch.object(ingest.shutil, "which", return_value=str(fake)), \
                mock.patch.dict(os.environ, {"PATH": str(bindir)}):
            self.assertIsNone(ingest._find_pdftotext())

    @unittest.skipUnless(os.name == "nt", "仅 Windows 需要拒绝 .bat shim")
    def test_batch_shim_in_path_dir_is_rejected(self) -> None:
        bindir = self.tmp / "bat-bin"
        bindir.mkdir()
        shim = bindir / "pdftotext.bat"
        shim.write_text("@echo off\r\necho HIJACKED\r\n", encoding="utf-8")
        with mock.patch.object(ingest.shutil, "which", return_value=str(shim)), \
                mock.patch.dict(os.environ, {"PATH": str(bindir)}):
            self.assertIsNone(ingest._find_pdftotext())

    def test_pdftotext_shim_in_cwd_is_never_executed(self) -> None:
        cwd = self.tmp / "report-dir"
        cwd.mkdir()
        shim = cwd / "pdftotext.bat"
        shim.write_text("@echo off\r\necho HIJACKED\r\n", encoding="utf-8")
        pdf = cwd / "report.pdf"
        pdf.write_bytes(_plain_text_pdf())
        with _chdir(cwd), mock.patch.object(ingest.subprocess, "run") as run:
            self.assertIsNone(ingest._find_pdftotext())
            text, _stderr = _read_ok(pdf)
        run.assert_not_called()
        self.assertIn("Revenue 12.35", text)

    def test_available_backends_ignore_relative_which_hit(self) -> None:
        with mock.patch.object(ingest.shutil, "which",
                               return_value=os.path.join(".", "pdftotext.bat")):
            backends = ingest._available_pdf_backends()
        self.assertNotIn("pdftotext", backends)
        self.assertEqual(backends[-1], "stdlib")


# ---------------------------------------------------------------------------
# 4. HTML <script>/<style> state machine
# ---------------------------------------------------------------------------

class HtmlStateMachineTests(_TempMixin):
    def _write(self, html: str) -> Path:
        path = self.path("report.html")
        path.write_text(html, encoding="utf-8")
        return path

    def test_script_close_tag_inside_string_does_not_leak(self) -> None:
        path = self._write(
            "<html><body><p>正文一</p>"
            '<script>var close = "</script>"; var secret = 42; alert(secret);</script>'
            "<p>正文二</p></body></html>"
        )
        text, _stderr = _read_ok(path)
        self.assertIn("正文一", text)
        self.assertIn("正文二", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("alert", text)
        self.assertNotIn("var close", text)

    def test_unclosed_script_keeps_remaining_text(self) -> None:
        path = self._write(
            "<html><body><p>开头</p><script>var x = 1;<p>正文二</p></body></html>"
        )
        text, stderr = _read_ok(path)
        self.assertIn("开头", text)
        self.assertIn("正文二", text, "未闭合 <script> 之后的内容不得被静默丢弃")
        self.assertIn("未闭合", stderr)
        self.assertIn("<script>", stderr)

    def test_unclosed_style_keeps_remaining_text(self) -> None:
        path = self._write(
            "<html><body><p>开头</p><style>.x{color:red}<p>样式后正文</p></body></html>"
        )
        text, stderr = _read_ok(path)
        self.assertIn("样式后正文", text)
        self.assertIn("未闭合", stderr)

    def test_script_open_tag_attributes_are_skipped(self) -> None:
        path = self._write(
            '<html><body><script type="text/javascript" data-close="</script>">'
            "var a = 1;</script><p>属性正文</p></body></html>"
        )
        text, _stderr = _read_ok(path)
        self.assertIn("属性正文", text)
        self.assertNotIn("var a", text)

    def test_style_string_close_tag_does_not_leak(self) -> None:
        path = self._write(
            '<html><body><style media="screen">.x{content:"</style>"}</style>'
            "<p>样式后正文</p></body></html>"
        )
        text, _stderr = _read_ok(path)
        self.assertIn("样式后正文", text)
        self.assertNotIn("content:", text)

    def test_script_close_tag_inside_js_comments_does_not_end_block(self) -> None:
        path = self._write(
            "<p>前文</p><script>// </script> in a line comment\n"
            "/* </script> in a block comment */ var s = 1;</script><p>后文</p>"
        )
        text, _stderr = _read_ok(path)
        self.assertIn("前文", text)
        self.assertIn("后文", text)
        self.assertNotIn("var s", text)

    def test_script_inside_html_comment_is_ignored(self) -> None:
        path = self._write(
            "<!-- <script>var hidden = 1;</script> --><p>注释后正文</p>"
        )
        text, _stderr = _read_ok(path)
        self.assertIn("注释后正文", text)
        self.assertNotIn("hidden", text)

    def test_sanitizer_contract(self) -> None:
        cleaned, unclosed = ingest._strip_script_style(
            '<p>a</p><script>var x = 1;</script><p>b</p>'
        )
        self.assertEqual(unclosed, [])
        self.assertNotIn("var x", cleaned)
        self.assertIn("<p>a</p>", cleaned)
        self.assertIn("<p>b</p>", cleaned)
        _cleaned, unclosed = ingest._strip_script_style("<script>var x")
        self.assertEqual(unclosed, ["script"])


# ---------------------------------------------------------------------------
# 5. cp1252 mojibake must not pass as the body
# ---------------------------------------------------------------------------

class MojibakeTests(_TempMixin):
    _MOJIBAKE = "äåæçèéêëìíîï".encode("latin-1")

    def test_cp1252_mojibake_pdf_fails_with_encoding_guidance(self) -> None:
        content = b"BT /F1 12 Tf 72 720 Td (" + self._MOJIBAKE * 8 + b") Tj ET"
        path = self.path("mojibake.pdf")
        path.write_bytes(_pdf_stream_pdf(content))
        with _stdlib_pdf_only():
            exc, stderr = _read_rejected(self, path)
        message = str(exc)
        self.assertIn("mojibake", message)
        self.assertIn("编码", message)
        self.assertIn("pip install pypdf", message)
        self.assertIn(str(path), message)
        self.assertIn("乱码", stderr)
        self.assertNotIn("Traceback", message)

    def test_mojibake_heuristic_triggers_only_for_latin1_density(self) -> None:
        self.assertTrue(ingest._looks_like_mojibake(self._MOJIBAKE.decode("cp1252") * 8))
        chinese_as_cp1252 = (
            "2024年公司营业收入12.35亿元，同比增长8.2%，净利润同比下降3%。"
            .encode("utf-8").decode("cp1252", "replace")
        )
        self.assertTrue(ingest._looks_like_mojibake(chinese_as_cp1252))
        self.assertFalse(ingest._looks_like_mojibake("2024年营业收入12.35亿元，同比增长8.2%。"))
        self.assertFalse(ingest._looks_like_mojibake("Revenue 12.35 billion, up 8.2%."))
        self.assertFalse(ingest._looks_like_mojibake(
            "Résultats préliminaires de l'étude 2024: 12,35 milliards."
        ))

    def test_readable_ratio_downgrades_replacement_characters(self) -> None:
        clean = "abc"
        damaged = "abc\ufffd\ufffd\ufffd"
        self.assertGreater(ingest._readable_ratio(clean), ingest._readable_ratio(damaged))
        self.assertEqual(ingest._readable_ratio("\ufffd" * 8), 0.0)

    def test_readable_ratio_downgrades_mojibake(self) -> None:
        mojibake = self._MOJIBAKE.decode("cp1252") * 8
        self.assertLess(ingest._readable_ratio(mojibake), ingest._MIN_READABLE_RATIO)

    def test_normal_pdf_readability_is_not_downgraded(self) -> None:
        path = self.path("ok.pdf")
        path.write_bytes(_plain_text_pdf())
        text, _stderr = _read_ok(path)
        self.assertGreaterEqual(ingest._readable_ratio(text), ingest._MIN_READABLE_RATIO)
        self.assertFalse(ingest._looks_like_mojibake(text))


# ---------------------------------------------------------------------------
# 1-2 (CLI contract): resource-limit rejection maps to exit code 2
# ---------------------------------------------------------------------------

class CliExitCodeTests(_TempMixin):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "scripts.cli", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )

    def test_docx_zip_bomb_audit_exits_2(self) -> None:
        bomb = self.path("bomb.docx")
        _write_zip(
            bomb,
            {
                "word/document.xml": _docx_document("正文"),
                "word/pad.bin": b"\0" * (31 * 1024 * 1024),
            },
        )
        run_dir = self.path("run")
        run_dir.mkdir()
        (run_dir / "manifest.json").write_text('{"run_id": "r3-e2e"}', encoding="utf-8")
        proc = self._run_cli(
            "audit", "--report", str(bomb), "--run", str(run_dir),
            "--no-fetch", "--llm", "none",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("zip 炸弹", proc.stderr)
        self.assertIn(str(bomb), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "", "诊断只能走 stderr")

    def test_cli_does_not_execute_pdftotext_shim_from_cwd(self) -> None:
        # The reported attack: put pdftotext.bat in the working directory and
        # run the audit from there.  The shim must never run.
        work = self.path("attack-cwd")
        work.mkdir()
        shim = work / "pdftotext.bat"
        shim.write_text(
            "@echo off\r\necho HIJACKED > marker.txt\r\n", encoding="utf-8"
        )
        marker = work / "marker.txt"
        pdf = work / "report.pdf"
        pdf.write_bytes(_plain_text_pdf())
        run_dir = self.path("attack-run")
        run_dir.mkdir()
        (run_dir / "manifest.json").write_text('{"run_id": "r3-cwd"}', encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            [
                sys.executable, "-m", "scripts.cli", "audit",
                "--report", str(pdf), "--run", str(run_dir),
                "--no-fetch", "--llm", "none",
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertFalse(marker.exists(), "CWD 中的 pdftotext.bat 被命令行执行了")
        self.assertNotIn("HIJACKED", proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
