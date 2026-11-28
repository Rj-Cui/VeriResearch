"""Read a report of any supported format as plain text for ``vr audit``.

The core must stay dependency-free: optional parsers are used only when they
are already installed, and every format either works with the standard library
or fails with an actionable Chinese message instead of a raw exception.

Format support
--------------
* ``.md`` / ``.markdown`` / ``.txt``: UTF-8 (BOM tolerated), newlines normalized.
* ``.html`` / ``.htm``: ``<script>``/``<style>`` blocks are removed by a state
  machine first (a ``</script>`` inside a JS string is not the end of the block;
  an unterminated block keeps the remaining page as body text), then the visible
  text comes from ``scripts/fetch.py``'s ``_html_to_text``.
* ``.docx``: stdlib only -- the file is a zip and the body is the sequence of
  ``<w:t>`` runs, with ``<w:p>``/``<w:br>`` as line breaks and ``<w:tab/>`` as a
  tab.  Zip-bomb limits (entry count, per-entry/total uncompressed size,
  compression ratio) are checked from ``ZipInfo`` metadata before parsing.
* ``.pdf``: optional backends first (pypdf -> PyPDF2 -> PyMuPDF/fitz ->
  pdfminer.six), then the ``pdftotext`` CLI (only an absolute executable from an
  absolute PATH directory, never a relative/current-directory hit), then a
  pure-stdlib best effort that inflates ``/FlateDecode`` streams (optionally
  wrapped in ``/ASCII85Decode``) and keeps literal strings from
  ``Tj``/``TJ`` operators.  The stdlib path caps decompressed output (100 MB,
  200:1 per stream) and page count (500).  The backend used is announced on
  stderr as ``[ingest] pdf_backend=<name>``; when the extraction is mostly
  unreadable (CID/CJK encodings, scanned pages, cp1252 mojibake) the read fails
  with guidance instead of returning mojibake.
* ``.doc`` (legacy binary Word): not parsed; the user is asked to save it as
  ``.docx`` or ``.txt``.

Untrusted input: a report whose whole size exceeds ``_MAX_REPORT_BYTES`` or whose
container exceeds the limits above is rejected with a readable message and exit
code 2 ("无法核查"), never parsed.
"""

from __future__ import annotations

import base64
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch  # noqa: E402

SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".html", ".htm", ".docx", ".pdf", ".doc"}

_KIND_BY_SUFFIX = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".html": "html",
    ".htm": "html",
    ".docx": "docx",
    ".pdf": "pdf",
}

# Below this share of letters/digits/CJK/common punctuation a PDF extraction is
# treated as garbage (CID/CJK font encodings or a scanned page), not as a report.
_MIN_READABLE_RATIO = 0.30

_READABLE_PUNCT = frozenset(
    " \t\n\r.,;:!?%‰$€£¥+-=*/\\|_()[]{}<>'\"“”‘’·•…—–、。，；：！？（）《》【】〔〕「」『』〈〉@#&^~`"
)

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

# cp1252-fallback mojibake signature: no CJK plus a dense run of Latin-1 high
# characters (a French/English report stays far below this share).
_MOJIBAKE_MIN_CHARS = 12
_MOJIBAKE_HIGH_SHARE = 0.15

# ---------------------------------------------------------------------------
# Untrusted input limits
# ---------------------------------------------------------------------------
# A report is attacker-controlled input.  Without hard limits a 30 KB .docx can
# inflate to hundreds of megabytes (zip bomb), a 20 KB PDF Flate stream to tens
# of megabytes, and a page tree with millions of pages can make the stdlib PDF
# scanner spin.  The audit must reject such input with a readable error instead
# of exhausting memory.  The .docx checks only read ``ZipInfo`` metadata, so a
# bomb is refused before a single entry is inflated.
_MAX_REPORT_BYTES = 256 * 1024 * 1024          # whole input file
_DOCX_MAX_ENTRIES = 2000
_DOCX_MAX_ENTRY_BYTES = 50 * 1024 * 1024
_DOCX_MAX_TOTAL_BYTES = 200 * 1024 * 1024
_DOCX_MAX_RATIO = 200
_PDF_MAX_DECOMPRESSED_BYTES = 100 * 1024 * 1024
_PDF_MAX_STREAM_RATIO = 200
# The ratio guard only applies to streams big enough to matter: a tiny metadata
# or font stream can legitimately compress hundreds-to-one, a multi-megabyte
# one cannot (a real page content stream compresses ~5:1).
_PDF_RATIO_CHECK_MIN_BYTES = 1024 * 1024
_PDF_MAX_PAGES = 500

_DOCX_DOCUMENT_ENTRY = "word/document.xml"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_P = f"{{{_W_NS}}}p"
_W_T = f"{{{_W_NS}}}t"
_W_TAB = f"{{{_W_NS}}}tab"
_W_BR = f"{{{_W_NS}}}br"
_W_CR = f"{{{_W_NS}}}cr"

_PDF_LIB_BACKENDS = ("pypdf", "PyPDF2", "fitz", "pdfminer")
_PDF_WS = b"\x00\t\n\x0c\r "
_PDF_DELIMS = b"()<>[]{}/%"
_PDF_NUMBER_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)\Z")
_PDF_NEWLINE_OPS = frozenset({"Td", "TD", "T*", "Tm"})
_PDF_SHOW_OPS = frozenset({"Tj", "TJ"})
_PDF_SHOW_NEWLINE_OPS = frozenset({"'", '"'})
_PDF_ESCAPE_MAP = {
    0x6E: 0x0A,  # \n
    0x72: 0x0D,  # \r
    0x74: 0x09,  # \t
    0x62: 0x08,  # \b
    0x66: 0x0C,  # \f
    0x28: 0x28,  # \(
    0x29: 0x29,  # \)
    0x5C: 0x5C,  # backslash
}
_PDF_OBJECT_RE = re.compile(rb"\d+\s+\d+\s+obj\b")
_PDF_FILTER_RE = re.compile(rb"/([A-Za-z0-9]+Decode)\b")
# ``/Type /Page`` but not ``/Type /Pages`` (the tree node), so the stdlib
# backend can refuse an absurd page count before it scans every stream.
_PDF_PAGE_TYPE_RE = re.compile(rb"/Type\s*/Page\b")
_PDF_STREAM_HEADER_LOOKBACK = 4096


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

class _ReportRejected(SystemExit):
    """The input is unsafe or impossible to parse; exit code 2 ("无法核查").

    A *string* ``SystemExit`` is normalised to exit code 1 by the CLI
    dispatcher, which means "the audit ran and found problems" -- wrong for an
    input that was never audited.  Carrying code ``2`` therefore needs a class:
    ``str(exc)`` stays readable for direct callers/tests, ``exc.code`` is ``2``
    for the dispatchers, and the message is also printed to stderr because an
    uncaught ``SystemExit(2)`` prints nothing.
    """

    def __init__(self, message: str) -> None:
        super().__init__(2)
        self.message = message
        print(f"[ingest] {message}", file=sys.stderr)

    def __str__(self) -> str:
        return self.message


def _fail_unreadable(message: str) -> NoReturn:
    """Reject an unreadable/oversized input with a readable message (exit 2)."""
    raise _ReportRejected(message)


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_bytes_checked(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise SystemExit(f"无法读取文件: {path}（{exc}）") from exc


def _decode_utf8(raw: bytes, path: Path) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SystemExit(
            f"无法读取报告: {path} 不是 UTF-8 编码（{exc}）；"
            "请将文件另存为 UTF-8（可带 BOM）后重试"
        ) from exc


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def detect_kind(path: str | Path) -> str:
    """Return 'markdown' | 'text' | 'html' | 'docx' | 'pdf'; unknown -> 'unknown'."""
    try:
        suffix = Path(path).suffix.lower()
    except (TypeError, ValueError):
        return "unknown"
    return _KIND_BY_SUFFIX.get(suffix, "unknown")


def read_report_text(path: str | Path) -> str:
    """把任意受支持的文档读成纯文本（Markdown 或纯文本），失败抛 SystemExit(可读信息)。"""
    report_path = Path(path)
    if not report_path.exists():
        raise SystemExit(f"文件不存在: {report_path}")
    if not report_path.is_file():
        raise SystemExit(f"不是普通文件: {report_path}")
    suffix = report_path.suffix.lower()
    if suffix == ".doc":
        raise SystemExit(f"不支持 .doc（旧版 Word 二进制格式），请另存为 .docx 或 .txt: {report_path}")
    if suffix not in SUPPORTED_SUFFIXES:
        supported = "、".join(sorted(SUPPORTED_SUFFIXES))
        raise SystemExit(
            f"不支持的报告类型 {'（无扩展名）' if not suffix else suffix}: {report_path}；"
            f"支持的扩展名: {supported}"
        )
    try:
        size = report_path.stat().st_size
    except OSError as exc:
        raise SystemExit(f"无法读取文件: {report_path}（{exc}）") from exc
    if size == 0:
        raise SystemExit(f"文件为空: {report_path}")
    if size > _MAX_REPORT_BYTES:
        _fail_unreadable(
            f"报告文件过大，拒绝解析: {report_path}"
            f"（{size} 字节 > 安全上限 {_MAX_REPORT_BYTES} 字节，疑似异常输入）"
        )

    kind = detect_kind(report_path)
    if kind in ("markdown", "text"):
        text = _normalize_newlines(_decode_utf8(_read_bytes_checked(report_path), report_path))
        if not text.strip():
            raise SystemExit(f"文件为空: {report_path}")
        return text
    if kind == "html":
        html = _decode_utf8(_read_bytes_checked(report_path), report_path)
        sanitized, unclosed = _strip_script_style(html)
        if unclosed:
            # A truncated page must not silently lose everything after the
            # unterminated block: keep the remaining text as body text.
            print(
                f"[ingest] HTML 存在未闭合的 {'、'.join('<' + name + '>' for name in unclosed)}"
                f" 标签，已把其后的剩余内容按正文处理: {report_path}",
                file=sys.stderr,
            )
        text, _title = fetch._html_to_text(sanitized)
        text = _normalize_newlines(text)
        if not text.strip():
            raise SystemExit(f"无法从 HTML 提取正文（页面可能只有脚本或样式）: {report_path}")
        return text
    if kind == "docx":
        return _read_docx_text(report_path)
    if kind == "pdf":
        return _read_pdf_text(report_path)
    raise SystemExit(f"不支持的报告类型: {report_path}")


def describe_capabilities() -> dict[str, object]:
    """诊断用：{'docx': 'stdlib'|'python-docx', 'pdf': [...可用后端], 'suffixes': [...]}"""
    return {
        "docx": "stdlib",
        "pdf": _available_pdf_backends(),
        "suffixes": sorted(SUPPORTED_SUFFIXES),
    }


# ---------------------------------------------------------------------------
# HTML -- strip <script>/<style> with a state machine
# ---------------------------------------------------------------------------
# ``html.parser`` (behind ``fetch._html_to_text``) ends a ``<script>`` element
# at the first ``</script>`` even when that text is inside a JavaScript string,
# so the rest of the script leaks into the visible body.  The reverse case (an
# unterminated ``<script>``) silently drops the whole rest of the page.  The
# sanitizer below removes script/style blocks before they reach the extractor:
# only a closing tag found in code context ends a block, and an unterminated
# block keeps the remaining page as body text (reported on stderr).

_HTML_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.I)
_HTML_STYLE_CLOSE_RE = re.compile(r"</style\s*>", re.I)
_HTML_TAG_NAME_RE = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9:_-]*)")
_HTML_SPECIAL_TAGS = frozenset({"script", "style"})


def _find_tag_end(html: str, start: int) -> int | None:
    """Return the index just past the ``>`` of the tag at ``html[start]``.

    Quoted attribute values may contain ``>``; ``None`` means the input ends in
    the middle of a tag.
    """
    quote = ""
    index = start + 1
    length = len(html)
    while index < length:
        char = html[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == ">":
            return index + 1
        index += 1
    return None


def _parse_tag_name(tag: str) -> tuple[str, bool]:
    """Return ``(lowercase_tag_name, is_closing_tag)`` for a raw tag string."""
    match = _HTML_TAG_NAME_RE.match(tag)
    if match is None:
        return "", False
    return match.group(2).lower(), bool(match.group(1))


def _skip_quoted_literal(text: str, start: int) -> int:
    """Skip a quoted JS string/CSS string starting at ``start``; return its end."""
    quote = text[start]
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return length


def _find_script_end(html: str, start: int) -> int | None:
    """Index just past the first *real* ``</script>`` after ``start``.

    A closing tag inside a quoted JS string or comment is script data, not the
    end of the element; only one seen in code context closes the block.  This
    is deliberately stricter than the HTML specification: the audit must keep
    script code out of the report body.
    """
    index = start
    length = len(html)
    while index < length:
        char = html[index]
        if char in ("'", '"', "`"):
            index = _skip_quoted_literal(html, index)
            continue
        if char == "/":
            following = html[index + 1:index + 2]
            if following == "/":
                newline = html.find("\n", index + 2)
                index = length if newline < 0 else newline + 1
                continue
            if following == "*":
                comment_end = html.find("*/", index + 2)
                index = length if comment_end < 0 else comment_end + 2
                continue
        if char == "<":
            match = _HTML_SCRIPT_CLOSE_RE.match(html, index)
            if match is not None:
                return match.end()
        index += 1
    return None


def _find_style_end(html: str, start: int) -> int | None:
    """Index just past the first *real* ``</style>`` after ``start``."""
    index = start
    length = len(html)
    while index < length:
        char = html[index]
        if char == "/" and html[index + 1:index + 2] == "*":
            comment_end = html.find("*/", index + 2)
            index = length if comment_end < 0 else comment_end + 2
            continue
        if char in ("'", '"'):
            index = _skip_quoted_literal(html, index)
            continue
        if char == "<":
            match = _HTML_STYLE_CLOSE_RE.match(html, index)
            if match is not None:
                return match.end()
        index += 1
    return None


def _strip_script_style(html: str) -> tuple[str, list[str]]:
    """Remove script/style blocks, returning ``(remaining_html, unclosed_tags)``.

    ``unclosed_tags`` lists the special tags whose closing tag never appeared;
    their content is kept in the output so a truncated page does not silently
    lose its body text.
    """
    parts: list[str] = []
    unclosed: list[str] = []
    index = 0
    length = len(html)
    while index < length:
        if html[index] != "<":
            # Copy the plain-text run in one slice: a big report must not be
            # rebuilt one character at a time.
            next_tag = html.find("<", index)
            if next_tag < 0:
                parts.append(html[index:])
                break
            parts.append(html[index:next_tag])
            index = next_tag
            continue
        if html.startswith("<!--", index):
            end = html.find("-->", index + 4)
            end = length if end < 0 else end + 3
            parts.append(html[index:end])
            index = end
            continue
        if html.startswith("<![CDATA[", index):
            end = html.find("]]>", index + 9)
            end = length if end < 0 else end + 3
            parts.append(html[index:end])
            index = end
            continue
        tag_end = _find_tag_end(html, index)
        if tag_end is None:
            # A tag cut off by the end of the file: keep it as visible text.
            parts.append(html[index:])
            break
        tag = html[index:tag_end]
        name, closing = _parse_tag_name(tag)
        if (name in _HTML_SPECIAL_TAGS and not closing
                and not tag.rstrip().endswith("/>")):
            # Drop the opening tag as well: leaving it in would make the
            # html.parser-based extractor skip everything that follows.
            parts.append(" ")
            index = tag_end
            finder = _find_script_end if name == "script" else _find_style_end
            end = finder(html, index)
            if end is None:
                unclosed.append(name)
                parts.append(html[index:])
                break
            parts.append(" ")
            index = end
            continue
        parts.append(tag)
        index = tag_end
    return "".join(parts), unclosed


# ---------------------------------------------------------------------------
# Word (.docx) -- standard library only
# ---------------------------------------------------------------------------

def _extract_word_text(root: ET.Element) -> str:
    """Flatten a ``word/document.xml`` tree: <w:t> text, tabs, paragraph breaks."""
    chunks: list[str] = []

    def walk(element: ET.Element) -> None:
        tag = element.tag
        if tag == _W_P:
            for child in element:
                walk(child)
            chunks.append("\n")
            return
        if tag == _W_T:
            chunks.append(element.text or "")
            return
        if tag == _W_TAB:
            chunks.append("\t")
            return
        if tag in (_W_BR, _W_CR):
            chunks.append("\n")
            return
        for child in element:
            walk(child)

    walk(root)
    return "".join(chunks)


def _size_hint(size: int) -> str:
    return f"{size} 字节（约 {size / (1024 * 1024):.1f} MB）"


def _check_docx_limits(archive: zipfile.ZipFile, path: Path) -> None:
    """Refuse zip bombs using central-directory metadata only.

    Every value here comes from ``ZipInfo``, so the check runs *before* any
    entry is inflated: a 30 KB .docx claiming 31 MB is rejected without
    allocating it.  The limits are intentionally generous for real reports (a
    100-page .docx is far below 50 MB).
    """
    infos = archive.infolist()
    if len(infos) > _DOCX_MAX_ENTRIES:
        _fail_unreadable(
            f"无法解析 docx: 压缩包条目过多（{len(infos)} 个 > 上限 {_DOCX_MAX_ENTRIES} 个），"
            f"疑似 zip 炸弹，拒绝解析: {path}"
        )
    total_size = 0
    total_compressed = 0
    for info in infos:
        if info.file_size > _DOCX_MAX_ENTRY_BYTES:
            _fail_unreadable(
                f"无法解析 docx: 单条目解压后大小超限（{info.filename}: "
                f"{_size_hint(info.file_size)} > 上限 {_size_hint(_DOCX_MAX_ENTRY_BYTES)}），"
                f"疑似 zip 炸弹，拒绝解析: {path}"
            )
        total_size += info.file_size
        total_compressed += max(info.compress_size, 1)
        if total_size > _DOCX_MAX_TOTAL_BYTES:
            _fail_unreadable(
                f"无法解析 docx: 解压后总大小超限（已累计 {_size_hint(total_size)} > "
                f"上限 {_size_hint(_DOCX_MAX_TOTAL_BYTES)}），疑似 zip 炸弹，拒绝解析: {path}"
            )
    ratio = total_size / total_compressed
    if ratio > _DOCX_MAX_RATIO:
        _fail_unreadable(
            f"无法解析 docx: 压缩比 {ratio:.0f}:1 超过上限 {_DOCX_MAX_RATIO}:1，"
            f"疑似 zip 炸弹，拒绝解析: {path}"
        )


def _read_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            _check_docx_limits(archive, path)
            if _DOCX_DOCUMENT_ENTRY not in archive.namelist():
                raise SystemExit(f"无法解析 docx: 压缩包内缺少 word/document.xml: {path}")
            document_xml = archive.read(_DOCX_DOCUMENT_ENTRY)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - zip/zlib 底层异常必须转成可读信息
        raise SystemExit(f"无法解析 docx: 不是有效的 .docx（zip）文件: {path}（{exc}）") from exc
    try:
        root = ET.fromstring(document_xml)
    except (ET.ParseError, ValueError) as exc:
        raise SystemExit(f"无法解析 docx: word/document.xml 不是合法 XML: {path}（{exc}）") from exc
    try:
        text = _extract_word_text(root)
    except Exception as exc:  # noqa: BLE001 - 损坏的 XML 结构不得把底层异常抛给用户
        raise SystemExit(f"无法解析 docx: 提取正文失败: {path}（{exc}）") from exc
    text = _normalize_newlines(text).strip()
    if not text:
        raise SystemExit(f"无法解析 docx: 文档中没有可读文本: {path}")
    return text


# ---------------------------------------------------------------------------
# PDF -- optional backends first, stdlib best effort last
# ---------------------------------------------------------------------------

def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _path_key(path: str | Path) -> str:
    """Normalise a path for comparison (Windows is case-insensitive)."""
    return os.path.normcase(os.path.normpath(str(path)))


def _absolute_path_directories() -> set[str]:
    """Absolute directories listed on PATH; relative entries are ignored."""
    directories: set[str] = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip()
        if not entry or not os.path.isabs(entry):
            continue
        try:
            directories.add(_path_key(Path(entry).resolve()))
        except (OSError, RuntimeError):
            continue
    return directories


def _is_executable_file(path: Path) -> bool:
    """True only for a regular executable; Windows also requires a native suffix."""
    if not path.is_file():
        return False
    if os.name == "nt" and path.suffix.lower() not in (".exe", ".com"):
        # A .bat/.cmd shim is code too; poppler ships pdftotext.exe.
        return False
    return os.access(path, os.X_OK)


def _find_pdftotext() -> str | None:
    """Locate a *trusted* ``pdftotext`` binary, or return None (backend skipped).

    ``shutil.which`` on Windows answers ``.\\pdftotext.bat`` when the current
    directory contains that file (the CWD is searched before PATH), so an audit
    could execute local code planted next to the report.  Only an absolute
    executable living in an absolute PATH directory and outside the current
    directory is accepted; anything else means "skip this backend".
    """
    try:
        located = shutil.which("pdftotext")
    except (OSError, ValueError):
        return None
    if not located or not os.path.isabs(located):
        # Relative result = discovered through "." / the current directory.
        return None
    try:
        candidate = Path(located).resolve()
    except (OSError, RuntimeError):
        return None
    if not _is_executable_file(candidate):
        return None
    directories = _absolute_path_directories()
    if _path_key(candidate.parent) not in directories:
        return None
    try:
        cwd = Path.cwd().resolve()
    except (OSError, RuntimeError):
        return None
    if _path_key(candidate.parent) == _path_key(cwd):
        return None
    return str(candidate)


def _available_pdf_backends() -> list[str]:
    backends = [name for name in _PDF_LIB_BACKENDS if _module_available(name)]
    if _find_pdftotext():
        backends.append("pdftotext")
    backends.append("stdlib")
    return backends


def _announce_pdf_backend(path: Path, backend: str) -> None:
    print(f"[ingest] pdf_backend={backend} file={path}", file=sys.stderr)


def _warn_pdf_backend(path: Path, backend: str, message: str) -> None:
    print(f"[ingest] PDF 后端 {backend} {message}: {path}", file=sys.stderr)


def _extract_with_pypdf(path: Path) -> str:
    from pypdf import PdfReader  # type: ignore[import-not-found]  # optional dependency

    reader = PdfReader(str(path))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _extract_with_pypdf2(path: Path) -> str:
    try:
        from PyPDF2 import PdfReader
    except ImportError:  # PyPDF2 < 1.28 only ships the legacy reader
        from PyPDF2 import PdfFileReader

        reader = PdfFileReader(str(path))
        return "\n".join(
            (reader.getPage(index).extractText() or "")
            for index in range(reader.getNumPages())
        )
    reader = PdfReader(str(path))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _extract_with_fitz(path: Path) -> str:
    import fitz  # type: ignore[import-not-found]  # PyMuPDF, optional dependency

    document = fitz.open(str(path))
    try:
        return "\n".join(page.get_text("text") for page in document)
    finally:
        document.close()


def _extract_with_pdfminer(path: Path) -> str:
    from pdfminer.high_level import extract_text  # type: ignore[import-not-found]

    return extract_text(str(path))


def _extract_with_pdftotext(executable: str, path: Path) -> str:
    try:
        completed = subprocess.run(
            [executable, "-enc", "UTF-8", "-layout", str(path), "-"],
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"无法运行 pdftotext: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        last_line = detail.splitlines()[-1] if detail else "没有错误输出"
        raise RuntimeError(f"pdftotext 退出码 {completed.returncode}: {last_line}")
    if len(completed.stdout) > _PDF_MAX_DECOMPRESSED_BYTES:
        raise RuntimeError(
            f"pdftotext 输出过大（{_size_hint(len(completed.stdout))} > 上限 "
            f"{_size_hint(_PDF_MAX_DECOMPRESSED_BYTES)}），拒绝加载"
        )
    return completed.stdout.decode("utf-8", "replace")


_PDF_LIB_EXTRACTORS: dict[str, Callable[[Path], str]] = {
    "pypdf": _extract_with_pypdf,
    "PyPDF2": _extract_with_pypdf2,
    "fitz": _extract_with_fitz,
    "pdfminer": _extract_with_pdfminer,
}


class _PdfLimitError(Exception):
    """Internal: a stdlib PDF stream exceeded the expansion budget."""


def _inflate_with_limit(raw: bytes, wbits: int, max_output: int | None,
                        max_ratio: float | None) -> bytes:
    decompressor = zlib.decompressobj(wbits)
    if max_output is None:
        out = decompressor.decompress(raw) + decompressor.flush()
    else:
        # ``max_length`` bounds the allocation; the +1 detects "there is more".
        out = decompressor.decompress(raw, max_output + 1)
        if len(out) > max_output:
            raise _PdfLimitError(f"输出超过 {_size_hint(max_output)}")
        if decompressor.unconsumed_tail:
            raise _PdfLimitError(f"输出超过 {_size_hint(max_output)}（仍有未解压数据）")
        out += decompressor.flush()
        if len(out) > max_output:
            raise _PdfLimitError(f"输出超过 {_size_hint(max_output)}")
    if (max_ratio is not None and raw and len(out) >= _PDF_RATIO_CHECK_MIN_BYTES
            and len(out) / len(raw) > max_ratio):
        raise _PdfLimitError(
            f"压缩比 {len(out) / len(raw):.0f}:1 超过上限 {max_ratio}:1"
        )
    return out


def _inflate_stream(raw: bytes, max_output: int | None = None,
                    max_ratio: float | None = None) -> bytes:
    """Inflate a FlateDecode stream, tolerating a truncated tail and raw deflate.

    ``max_output`` / ``max_ratio`` cap the decompressed size: a 20 KB PDF stream
    that inflates to 20 MB (or a 100 MB+ one) must fail readably instead of
    exhausting memory.  A bounded ``decompressobj`` keeps the allocation at
    ``max_output`` even when the stream claims much more.
    """
    errors: list[zlib.error] = []
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            return _inflate_with_limit(raw, wbits, max_output, max_ratio)
        except _PdfLimitError:
            raise
        except zlib.error as exc:  # pragma: no cover - branch depends on file data
            errors.append(exc)
    raise errors[0]


def _iter_pdf_streams(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """Yield ``(object_header, stream_bytes)`` pairs from raw PDF bytes."""
    position = 0
    while True:
        index = data.find(b"stream", position)
        if index < 0:
            return
        if index > 0 and data[index - 1:index].isalpha():
            position = index + len(b"stream")
            continue
        after = data[index + len(b"stream"):index + len(b"stream") + 2]
        if after.startswith(b"\r\n"):
            start = index + len(b"stream") + 2
        elif after.startswith(b"\n") or after.startswith(b"\r"):
            start = index + len(b"stream") + 1
        else:
            # Conformant PDFs put an EOL after the keyword. Hand-written fixtures
            # often use "stream BT ...", so accept a whitespace run only when the
            # stream visibly starts like page content (never for binary filters).
            probe = index + len(b"stream")
            while probe < len(data) and data[probe] in b" \t":
                probe += 1
            if not data.startswith((b"BT", b"q", b"%"), probe):
                position = index + len(b"stream")
                continue
            start = probe
        end = data.find(b"endstream", start)
        if end < 0:
            return
        lookback = max(0, index - _PDF_STREAM_HEADER_LOOKBACK)
        window = data[lookback:index]
        header_start = lookback
        for match in _PDF_OBJECT_RE.finditer(window):
            header_start = lookback + match.start()
        yield data[header_start:index], data[start:end]
        position = end + len(b"endstream")


def _decode_ascii85(raw: bytes) -> bytes:
    body = raw.strip()
    if not body.startswith(b"<~"):
        body = b"<~" + body
    if not body.endswith(b"~>"):
        body = body + b"~>"
    try:
        return base64.a85decode(body, adobe=True)
    except ValueError as exc:
        raise ValueError(f"ASCII85 解码失败: {exc}") from exc


def _decode_pdf_stream(header: bytes, stream: bytes,
                       max_output: int | None = None) -> bytes | None:
    """Apply the stream's filter chain; None when a filter is not supported.

    ``max_output`` is the remaining expansion budget for the stdlib backend;
    ``_PdfLimitError`` propagates so the caller can turn it into a readable
    "PDF 炸弹" failure instead of silently skipping the page.
    """
    filters = _PDF_FILTER_RE.findall(header)
    if not filters:
        # An explicit /Filter we cannot name is safer to skip than to guess.
        return None if b"/Filter" in header else stream
    data = stream
    for filter_name in filters:
        if filter_name == b"FlateDecode":
            try:
                data = _inflate_stream(
                    data, max_output=max_output, max_ratio=_PDF_MAX_STREAM_RATIO
                )
            except _PdfLimitError:
                raise
            except zlib.error:
                return None
        elif filter_name == b"ASCII85Decode":
            try:
                data = _decode_ascii85(data)
            except ValueError:
                return None
        else:
            # LZW / DCT / JPX / CCITT and friends are out of scope for the stdlib path.
            return None
    return data


def _decode_pdf_literal(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


class _ContentStreamParser:
    """Best-effort text extraction from a PDF content stream.

    Supports literal strings in ``(...)Tj`` / ``[...]TJ`` (with ``\\(``, ``\\)``,
    backslash and octal escapes), plus line breaks for ``Td``/``TD``/``T*``/``Tm``.
    Hex strings and CID-encoded text are deliberately ignored: without the font
    CMap a stdlib parser cannot decode them reliably.
    """

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0
        self._length = len(data)
        self._parts: list[str] = []
        self._operands: list[tuple[str, str]] = []

    def parse(self) -> str:
        while self._pos < self._length:
            byte = self._data[self._pos]
            if byte in _PDF_WS:
                self._pos += 1
            elif byte == 0x25:  # % comment
                newline = self._data.find(b"\n", self._pos)
                self._pos = self._length if newline < 0 else newline + 1
            elif byte == 0x28:  # (
                self._operands.append(("str", _decode_pdf_literal(self._literal_string())))
            elif byte == 0x5B:  # [
                self._operands.append(("array", self._array()))
            elif byte == 0x3C:  # <  (hex string or dictionary)
                self._skip_angle()
            elif byte == 0x2F:  # /Name
                self._skip_name()
            elif byte in b")>]}{":
                self._pos += 1
            else:
                token = self._bare_token()
                if token is not None:
                    self._operator(token)
        return "".join(self._parts)

    def _literal_string(self) -> bytes:
        data = self._data
        position = self._pos + 1
        depth = 1
        out = bytearray()
        while position < self._length:
            byte = data[position]
            if byte == 0x5C:  # backslash escape
                position += 1
                if position >= self._length:
                    break
                escape = data[position]
                if escape in _PDF_ESCAPE_MAP:
                    out.append(_PDF_ESCAPE_MAP[escape])
                    position += 1
                elif 0x30 <= escape <= 0x37:  # octal \ddd (1-3 digits)
                    digits = 0
                    value = 0
                    while (position < self._length and digits < 3
                           and 0x30 <= data[position] <= 0x37):
                        value = value * 8 + (data[position] - 0x30)
                        position += 1
                        digits += 1
                    out.append(value & 0xFF)
                elif escape in (0x0A, 0x0D):  # escaped line continuation
                    position += 1
                    if escape == 0x0D and position < self._length and data[position] == 0x0A:
                        position += 1
                else:
                    out.append(escape)
                    position += 1
            elif byte == 0x28:  # balanced nested (
                depth += 1
                out.append(byte)
                position += 1
            elif byte == 0x29:  # )
                depth -= 1
                position += 1
                if depth == 0:
                    break
                out.append(byte)
            else:
                out.append(byte)
                position += 1
        self._pos = position
        return bytes(out)

    def _array(self) -> str:
        self._pos += 1  # [
        pieces: list[str] = []
        while self._pos < self._length:
            byte = self._data[self._pos]
            if byte == 0x5D:  # ]
                self._pos += 1
                break
            if byte in _PDF_WS:
                self._pos += 1
            elif byte == 0x28:
                pieces.append(_decode_pdf_literal(self._literal_string()))
            elif byte == 0x3C:
                self._skip_angle()
            elif byte == 0x2F:
                self._skip_name()
            else:
                self._bare_token()
        return "".join(pieces)

    def _skip_angle(self) -> None:
        if self._data[self._pos + 1:self._pos + 2] == b"<":
            self._pos += 2
            depth = 1
            while self._pos < self._length and depth:
                if self._data.startswith(b"<<", self._pos):
                    depth += 1
                    self._pos += 2
                elif self._data.startswith(b">>", self._pos):
                    depth -= 1
                    self._pos += 2
                elif self._data[self._pos] == 0x28:
                    self._literal_string()
                else:
                    self._pos += 1
            return
        end = self._data.find(b">", self._pos + 1)
        self._pos = self._length if end < 0 else end + 1

    def _skip_name(self) -> None:
        self._pos += 1  # /
        while self._pos < self._length:
            byte = self._data[self._pos]
            if byte in _PDF_WS or byte in _PDF_DELIMS:
                break
            self._pos += 1

    def _bare_token(self) -> str | None:
        start = self._pos
        while self._pos < self._length:
            byte = self._data[self._pos]
            if byte in _PDF_WS or byte in _PDF_DELIMS:
                break
            self._pos += 1
        if self._pos == start:
            self._pos += 1
            return None
        return self._data[start:self._pos].decode("latin-1")

    def _operator(self, token: str) -> None:
        if _PDF_NUMBER_RE.match(token):
            self._operands.append(("num", token))
            return
        if token in _PDF_SHOW_OPS:
            self._emit_last()
        elif token in _PDF_NEWLINE_OPS:
            self._newline()
        elif token in _PDF_SHOW_NEWLINE_OPS:
            self._emit_last()
            self._newline()
        self._operands = []

    def _emit_last(self) -> None:
        if not self._operands:
            return
        kind, value = self._operands[-1]
        if kind in ("str", "array") and value:
            self._parts.append(value)

    def _newline(self) -> None:
        if self._parts and not self._parts[-1].endswith("\n"):
            self._parts.append("\n")


def _clean_pdf_text(text: str) -> str:
    text = _normalize_newlines(text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _count_pdf_pages(data: bytes) -> int:
    """Count ``/Type /Page`` objects outside stream bodies.

    A cheap pre-parse budget check: stream payloads are skipped so escaped
    program text cannot inflate the count.
    """
    count = 0
    position = 0
    while position < len(data):
        index = data.find(b"stream", position)
        segment_end = len(data) if index < 0 else index
        count += len(_PDF_PAGE_TYPE_RE.findall(data[position:segment_end]))
        if index < 0:
            break
        end = data.find(b"endstream", index)
        if end < 0:
            break
        position = end + len(b"endstream")
    return count


def _extract_with_stdlib_pdf(path: Path) -> str:
    data = _read_bytes_checked(path)
    pages = _count_pdf_pages(data)
    if pages > _PDF_MAX_PAGES:
        _fail_unreadable(
            f"无法从 PDF 提取文本: 页数 {pages} 超过纯标准库后端上限 {_PDF_MAX_PAGES} 页"
            f"（疑似异常/炸弹 PDF），拒绝解析: {path}"
        )
    pieces: list[str] = []
    decoded_bytes = 0
    for header, stream in _iter_pdf_streams(data):
        remaining = _PDF_MAX_DECOMPRESSED_BYTES - decoded_bytes
        if remaining <= 0:
            _fail_unreadable(
                f"无法从 PDF 提取文本: 解压后总输出超过上限 "
                f"{_size_hint(_PDF_MAX_DECOMPRESSED_BYTES)}（疑似 PDF 炸弹）: {path}"
            )
        try:
            content = _decode_pdf_stream(header, stream, max_output=remaining)
        except _PdfLimitError as exc:
            _fail_unreadable(
                f"无法从 PDF 提取文本: Flate 流解压超限（{exc}；"
                f"总输出上限 {_size_hint(_PDF_MAX_DECOMPRESSED_BYTES)}、"
                f"压缩比上限 {_PDF_MAX_STREAM_RATIO}:1），疑似 PDF 炸弹: {path}"
            )
        if content is None:
            continue
        decoded_bytes += len(content)
        if b"BT" not in content or (b"Tj" not in content and b"TJ" not in content):
            continue
        try:
            text = _ContentStreamParser(content).parse()
        except Exception:  # noqa: BLE001 - a damaged page must not kill the whole read
            continue
        if text.strip():
            pieces.append(text)
    return _clean_pdf_text("\n".join(pieces))


def _is_suspicious_unicode(char: str) -> bool:
    """Control/format/private-use/unassigned characters are never report text."""
    code = ord(char)
    if 0x80 <= code <= 0x9F:  # C1 controls never appear in a real report
        return True
    return unicodedata.category(char) in ("Cc", "Cf", "Co", "Cs", "Cn")


def _looks_like_mojibake(text: str) -> bool:
    """Detect cp1252-fallback mojibake: many Latin-1 high chars and no CJK.

    ``_decode_pdf_literal`` falls back to cp1252 when the bytes are not valid
    UTF-8.  For a CJK/English report that turns a run of high bytes into
    "printable" Latin-1 letters (äåæç...), which a naive readability ratio
    scores at 100%; it has to be rejected explicitly, with encoding guidance.
    """
    sample = text[:100_000]
    if _CJK_RE.search(sample):
        return False
    characters = [char for char in sample if not char.isspace()]
    if len(characters) < _MOJIBAKE_MIN_CHARS:
        return False
    high = sum(1 for char in characters if 0x80 <= ord(char) <= 0xFF)
    return high / len(characters) >= _MOJIBAKE_HIGH_SHARE


def _readable_ratio(text: str) -> float:
    """Share of readable characters; U+FFFD and anomalous codepoints score 0.

    Mojibake is "printable" but meaningless, so its ratio is capped below the
    acceptance threshold: a 100% Latin-1 high-character string must never pass
    as the report body.
    """
    if not text:
        return 0.0
    readable = 0.0
    for char in text:
        if char == "\ufffd":
            continue  # replacement char = decode failure, never evidence
        if char.isspace():
            readable += 1.0
            continue
        if _is_suspicious_unicode(char):
            continue
        if char.isalnum() or char in _READABLE_PUNCT:
            readable += 1.0
    ratio = readable / len(text)
    if _looks_like_mojibake(text):
        ratio = min(ratio, _MIN_READABLE_RATIO / 2)
    return ratio


def _pdf_failure_message(path: Path, attempted: list[str], poor: list[tuple[str, float]],
                         failures: list[tuple[str, str]],
                         mojibake: list[str] | None = None) -> str:
    lines = [f"无法从 PDF 提取可读文本: {path}"]
    if attempted:
        lines.append(f"  已尝试后端: {', '.join(attempted)}")
    if failures:
        lines.append("  后端错误: " + "; ".join(f"{name}: {detail}" for name, detail in failures))
    if poor:
        best_backend, best_ratio = max(poor, key=lambda item: item[1])
        lines.append(
            f"  最佳结果来自 {best_backend}，可读字符比例仅 {best_ratio:.0%}"
            f"（要求 ≥{_MIN_READABLE_RATIO:.0%}）"
        )
    if mojibake:
        lines.append(
            "  提取结果疑似编码错误（mojibake）：后端 "
            f"{', '.join(mojibake)} 输出大量 Latin-1 高位字符且不含 CJK，不是报告正文。"
        )
        lines.append(
            "  请检查 PDF 源文件的编码（不要用 cp1252/GBK 强转）；"
            "安装 pypdf/PyMuPDF 以按字体编码解码后重试: pip install pypdf"
        )
    lines.extend([
        "  该 PDF 可能使用了 CID/CJK 编码或非常见字体编码，也可能是扫描件；纯标准库无法可靠解码。",
        "  建议: pip install pypdf（或 PyMuPDF），或先用 pdftotext / Adobe Acrobat / Word 等工具"
        "把 PDF 转成 .txt 后再审计。",
        f"  当前可用 PDF 后端: {', '.join(_available_pdf_backends())}",
    ])
    return "\n".join(lines)


def _read_pdf_text(path: Path) -> str:
    attempted: list[str] = []
    poor: list[tuple[str, float]] = []
    failures: list[tuple[str, str]] = []
    mojibake: list[str] = []

    def attempt(name: str, extract: Callable[[], str]) -> str | None:
        attempted.append(name)
        try:
            raw_text = extract()
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - 第三方库/外部命令异常统一降级到下一个后端
            failures.append((name, str(exc)))
            _warn_pdf_backend(path, name, f"提取失败（{exc}），继续尝试下一个后端")
            return None
        text = _normalize_newlines(raw_text or "").strip()
        ratio = _readable_ratio(text)
        is_mojibake = _looks_like_mojibake(text)
        if text and ratio >= _MIN_READABLE_RATIO and not is_mojibake:
            _announce_pdf_backend(path, name)
            return text
        poor.append((name, ratio))
        if is_mojibake:
            mojibake.append(name)
            _warn_pdf_backend(
                path, name,
                "提取结果疑似乱码（mojibake：大量 Latin-1 高位字符且无 CJK），"
                "继续尝试下一个后端",
            )
        else:
            _warn_pdf_backend(
                path, name,
                f"可读字符比例仅 {ratio:.0%}（低于 {_MIN_READABLE_RATIO:.0%}），继续尝试下一个后端",
            )
        return None

    for name in _PDF_LIB_BACKENDS:
        if not _module_available(name):
            continue
        text = attempt(name, lambda name=name: _PDF_LIB_EXTRACTORS[name](path))
        if text is not None:
            return text

    pdftotext = _find_pdftotext()
    if pdftotext:
        text = attempt("pdftotext", lambda: _extract_with_pdftotext(pdftotext, path))
        if text is not None:
            return text

    text = attempt("stdlib", lambda: _extract_with_stdlib_pdf(path))
    if text is not None:
        return text

    raise SystemExit(_pdf_failure_message(path, attempted, poor, failures, mojibake))


if __name__ == "__main__":  # pragma: no cover - small manual diagnostic helper
    for argument in sys.argv[1:]:
        print(read_report_text(argument))
