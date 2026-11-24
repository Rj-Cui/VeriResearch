"""Tests for ``scripts/ingest.py``.

All fixtures are built in memory with the standard library (``zipfile`` /
``zlib``): no network access, no third-party PDF library and no checked-in
binary fixture is needed. Everything that writes uses
``tempfile.TemporaryDirectory`` so ``runs/`` is never touched.
"""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import re
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch  # noqa: E402
import ingest  # noqa: E402

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_OPTIONAL_PDF_MODULES = ("pypdf", "PyPDF2", "fitz", "pdfminer")


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


_HAS_OPTIONAL_PDF = any(_module_available(name) for name in _OPTIONAL_PDF_MODULES)
_STDLIB_ONLY = ingest.describe_capabilities()["pdf"] == ["stdlib"]

_PDF_CONTENT = (
    b"BT\n"
    b"/F1 12 Tf\n"
    b"72 720 Td\n"
    b"(Revenue 12.35 billion) Tj\n"
    b"ET\n"
)


def _build_docx_bytes(include_document: bool = True) -> dict[str, bytes]:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>'
        "<w:p><w:r><w:t>第一段：营收</w:t></w:r>"
        "<w:r><w:tab/></w:r>"
        "<w:r><w:t>12.35 亿元</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>第二段：结论</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    entries = {"docProps/core.xml": b"<core/>"}
    if include_document:
        entries["word/document.xml"] = document.encode("utf-8")
    return entries


def _write_docx(path: Path, *, include_document: bool = True,
                document_xml: bytes | None = None) -> None:
    entries = _build_docx_bytes(include_document=include_document)
    if document_xml is not None:
        entries["word/document.xml"] = document_xml
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)


def _build_pdf(content_stream: bytes, *, flate: bool = False,
               ascii85: bool = False) -> bytes:
    """Minimal page PDF; the stdlib parser scans for ``stream`` blocks (no xref needed)."""
    stream_data = content_stream
    decode_filters = []
    if flate:
        stream_data = zlib.compress(stream_data)
        decode_filters.insert(0, b"FlateDecode")
    if ascii85:
        # PDF ASCII85 streams are not framed with <~ (only the ~> EOD marker).
        stream_data = base64.a85encode(stream_data, adobe=True)[2:]
        decode_filters.insert(0, b"ASCII85Decode")
    filter_entry = (
        b" /Filter [" + b" ".join(b"/" + name for name in decode_filters) + b"]"
        if decode_filters else b""
    )
    parts = [
        b"%PDF-1.4\n",
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(stream_data)).encode()
        + filter_entry + b" >>\nstream\n" + stream_data + b"\nendstream\nendobj\n",
        b"trailer\n<< /Size 5 /Root 1 0 R >>\n%%EOF\n",
    ]
    return b"".join(parts)


class _TempFileMixin(unittest.TestCase):
    def temp_path(self, name: str) -> tuple[tempfile.TemporaryDirectory, Path]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory, Path(directory.name) / name


class DetectKindTests(unittest.TestCase):
    def test_detect_kind_by_suffix(self):
        cases = {
            "report.md": "markdown",
            "report.markdown": "markdown",
            "report.TXT": "text",
            "report.html": "html",
            "report.htm": "html",
            "report.docx": "docx",
            "report.PDF": "pdf",
            "report.doc": "unknown",
            "report.rtf": "unknown",
            "report": "unknown",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(ingest.detect_kind(name), expected)

    def test_supported_suffixes_exact_contract(self):
        self.assertEqual(
            ingest.SUPPORTED_SUFFIXES,
            {".md", ".markdown", ".txt", ".html", ".htm", ".docx", ".pdf", ".doc"},
        )


class TextReadTests(_TempFileMixin):
    def test_txt_bom_and_crlf_normalized(self):
        _directory, path = self.temp_path("report.txt")
        path.write_bytes(b"\xef\xbb\xbfLine one\r\nLine two\r\n")
        text = ingest.read_report_text(str(path))
        self.assertEqual(text, "Line one\nLine two\n")
        self.assertNotIn("\ufeff", text)
        self.assertNotIn("\r", text)

    def test_markdown_kept_verbatim_except_newlines(self):
        _directory, path = self.temp_path("report.md")
        path.write_bytes("# 标题\r\n\r\n正文\r结尾".encode("utf-8"))
        self.assertEqual(ingest.read_report_text(path), "# 标题\n\n正文\n结尾")

    def test_empty_file_raises_with_path(self):
        _directory, path = self.temp_path("empty.txt")
        path.write_bytes(b"")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("文件为空", message)
        self.assertIn(str(path), message)

    def test_missing_file_raises_with_path(self):
        _directory, path = self.temp_path("does-not-exist.md")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("文件不存在", message)
        self.assertIn(str(path), message)

    def test_unknown_suffix_lists_supported_suffixes(self):
        _directory, path = self.temp_path("report.rtf")
        path.write_text("plain", encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn(str(path), message)
        for suffix in (".md", ".txt", ".html", ".docx", ".pdf"):
            self.assertIn(suffix, message)

    def test_legacy_doc_is_rejected_with_conversion_hint(self):
        _directory, path = self.temp_path("legacy.doc")
        path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("不支持 .doc", message)
        self.assertIn("另存为 .docx 或 .txt", message)
        self.assertIn(str(path), message)


class HtmlReadTests(_TempFileMixin):
    def test_html_uses_fetch_extractor_and_drops_scripts(self):
        _directory, path = self.temp_path("report.html")
        path.write_text(
            "<html><head><title>报告标题</title>"
            "<script>var secret = 'should-not-appear'; alert(1);</script>"
            "<style>.x{color:red}</style></head>"
            "<body><p>正文第一段</p><p>正文第二段</p></body></html>",
            encoding="utf-8",
        )
        text = ingest.read_report_text(path)
        self.assertIn("正文第一段", text)
        self.assertIn("正文第二段", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("alert", text)

    def test_html_delegates_to_fetch_html_to_text(self):
        _directory, path = self.temp_path("report.htm")
        path.write_text("<html><body><p>原文</p></body></html>", encoding="utf-8")
        with mock.patch.object(fetch, "_html_to_text", return_value=("仅正文", "标题")) as patched:
            text = ingest.read_report_text(path)
        patched.assert_called_once()
        self.assertIn("原文", patched.call_args.args[0])
        self.assertEqual(text, "仅正文")


class DocxReadTests(_TempFileMixin):
    def test_docx_paragraphs_chinese_and_tab(self):
        _directory, path = self.temp_path("report.docx")
        _write_docx(path)
        text = ingest.read_report_text(path)
        self.assertIn("第一段", text)
        self.assertIn("12.35 亿元", text)
        self.assertIn("第二段", text)
        self.assertIn("\t", text)
        first = text.index("第一段")
        second = text.index("第二段")
        self.assertGreater(second, first)
        self.assertIn("\n", text[first:second], "两个 <w:p> 之间应有换行")

    def test_docx_without_document_xml_raises(self):
        _directory, path = self.temp_path("report.docx")
        _write_docx(path, include_document=False)
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("word/document.xml", message)
        self.assertIn(str(path), message)

    def test_docx_not_a_zip_raises_readable_error(self):
        _directory, path = self.temp_path("report.docx")
        path.write_bytes(b"definitely not a zip archive")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("无法解析 docx", message)
        self.assertIn(str(path), message)
        self.assertNotIn("BadZipFile", message)
        self.assertNotIn("Traceback", message)

    def test_docx_malformed_xml_raises_readable_error(self):
        _directory, path = self.temp_path("report.docx")
        _write_docx(path, document_xml=b"<w:document><broken")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("无法解析 docx", message)
        self.assertIn("XML", message)
        self.assertIn(str(path), message)


class PdfReadTests(_TempFileMixin):
    def _read_capturing_stderr(self, path: Path) -> tuple[str, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            text = ingest.read_report_text(path)
        return text, stderr.getvalue()

    def test_plain_pdf_extracts_literal_text(self):
        _directory, path = self.temp_path("report.pdf")
        path.write_bytes(_build_pdf(_PDF_CONTENT))
        text, stderr = self._read_capturing_stderr(path)
        self.assertIn("Revenue 12.35", text)
        self.assertIn("pdf_backend=", stderr)
        match = re.search(r"pdf_backend=(\w+)", stderr)
        self.assertIsNotNone(match)
        self.assertIn(match.group(1), ingest.describe_capabilities()["pdf"])

    def test_flate_pdf_extracts_literal_text(self):
        _directory, path = self.temp_path("report.pdf")
        path.write_bytes(_build_pdf(_PDF_CONTENT, flate=True))
        text, stderr = self._read_capturing_stderr(path)
        self.assertIn("Revenue 12.35", text)
        self.assertIn("pdf_backend=", stderr)

    def test_ascii85_flate_pdf_extracts_literal_text(self):
        _directory, path = self.temp_path("report.pdf")
        path.write_bytes(_build_pdf(_PDF_CONTENT, flate=True, ascii85=True))
        text, stderr = self._read_capturing_stderr(path)
        self.assertIn("Revenue 12.35", text)
        self.assertIn("pdf_backend=", stderr)

    def test_compact_stream_keyword_is_tolerated(self):
        # Some hand-written minimal PDFs write "stream BT ..." without an EOL.
        pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page /Contents 2 0 R>>\n"
            b"stream BT /F1 12 Tf 72 720 Td (Revenue 12.35 billion) Tj ET endstream\n"
            b"endobj\n%%EOF\n"
        )
        _directory, path = self.temp_path("compact.pdf")
        path.write_bytes(pdf)
        text = ingest.read_report_text(path)
        self.assertIn("Revenue 12.35", text)

    def test_content_parser_adds_line_breaks_for_td(self):
        parser = ingest._ContentStreamParser(
            b"BT /F1 12 Tf 72 720 Td (Line one) Tj 72 700 Td (Line two) Tj ET"
        )
        self.assertEqual(parser.parse(), "Line one\nLine two")

    def test_content_parser_handles_escapes(self):
        parser = ingest._ContentStreamParser(b"BT (A\\050B\\051 C\\\\D \\101) Tj ET")
        self.assertEqual(parser.parse(), "A(B) C\\D A")

    @unittest.skipUnless(_STDLIB_ONLY, "需要纯标准库 PDF 后端（本机装有可选 PDF 库）")
    def test_cid_like_garbage_fails_with_actionable_message(self):
        garbage = bytes([0, 1, 2, 3, 4, 5, 6, 7, 14, 15, 16, 17,
                         18, 19, 20, 21, 22, 23, 24, 25, 26, 27]) * 40
        content = b"BT\n/F1 12 Tf\n72 720 Td\n(" + garbage + b") Tj\nET\n"
        _directory, path = self.temp_path("scanned.pdf")
        path.write_bytes(_build_pdf(content))
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn(str(path), message)
        self.assertIn("CID", message)
        self.assertIn("扫描件", message)
        self.assertIn("pip install pypdf", message)
        self.assertIn("stdlib", message)
        self.assertNotIn("zlib.error", message)
        self.assertNotIn("Traceback", message)

    def test_pdf_without_stream_fails_with_path(self):
        _directory, path = self.temp_path("not-a-pdf.pdf")
        path.write_bytes(b"this is not really a pdf file")
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn("无法从 PDF 提取可读文本", message)
        self.assertIn(str(path), message)
        self.assertIn("pip install pypdf", message)

    @unittest.skipUnless(_STDLIB_ONLY, "需要纯标准库 PDF 后端（本机装有可选 PDF 库）")
    def test_hex_encoded_cid_text_fails_with_actionable_message(self):
        # Hex strings need the embedded font CMap; the stdlib path must not guess.
        content = b"BT /F1 12 Tf 72 720 Td <00430049004400200074006500780074> Tj ET"
        _directory, path = self.temp_path("cid.pdf")
        path.write_bytes(_build_pdf(content))
        with self.assertRaises(SystemExit) as ctx:
            ingest.read_report_text(path)
        message = str(ctx.exception)
        self.assertIn(str(path), message)
        self.assertIn("CID", message)
        self.assertIn("pip install pypdf", message)

    @unittest.skipUnless(_HAS_OPTIONAL_PDF, "本机没有可选 PDF 解析库，跳过可选后端测试")
    def test_optional_pdf_backend_listed_and_still_extracts(self):
        capabilities = ingest.describe_capabilities()
        self.assertTrue(set(capabilities["pdf"]) - {"stdlib"})
        _directory, path = self.temp_path("report.pdf")
        path.write_bytes(_build_pdf(_PDF_CONTENT))
        text = ingest.read_report_text(path)
        self.assertIn("Revenue 12.35", text)


class CapabilityTests(unittest.TestCase):
    def test_describe_capabilities_shape(self):
        capabilities = ingest.describe_capabilities()
        self.assertIn("docx", capabilities)
        self.assertIn("pdf", capabilities)
        self.assertIn(capabilities["docx"], {"stdlib", "python-docx"})
        self.assertIsInstance(capabilities["pdf"], list)
        self.assertIn("stdlib", capabilities["pdf"])
        self.assertEqual(capabilities["pdf"][-1], "stdlib")
        self.assertEqual(sorted(capabilities["suffixes"]), list(capabilities["suffixes"]))
        self.assertEqual(set(capabilities["suffixes"]), set(ingest.SUPPORTED_SUFFIXES))


if __name__ == "__main__":
    unittest.main()
