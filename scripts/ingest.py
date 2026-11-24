"""Read a report of any supported format as plain text for ``vr audit``.

The core must stay dependency-free: optional parsers are used only when they
are already installed, and every format either works with the standard library
or fails with an actionable Chinese message instead of a raw exception.

Format support
--------------
* ``.md`` / ``.markdown`` / ``.txt``: UTF-8 (BOM tolerated), newlines normalized.
* ``.html`` / ``.htm``: visible text via ``scripts/fetch.py``'s ``_html_to_text``.
* ``.docx``: stdlib only -- the file is a zip and the body is the sequence of
  ``<w:t>`` runs, with ``<w:p>``/``<w:br>`` as line breaks and ``<w:tab/>`` as a
  tab.
* ``.pdf``: optional backends first (pypdf -> PyPDF2 -> PyMuPDF/fitz ->
  pdfminer.six), then the ``pdftotext`` CLI, then a pure-stdlib best effort that
  inflates ``/FlateDecode`` streams (optionally wrapped in ``/ASCII85Decode``)
  and keeps literal strings from ``Tj``/``TJ`` operators. The backend used is
  announced on stderr as ``[ingest] pdf_backend=<name>``; when the extraction is
  mostly unreadable (CID/CJK encodings, scanned pages) the read fails with
  guidance instead of returning mojibake.
* ``.doc`` (legacy binary Word): not parsed; the user is asked to save it as
  ``.docx`` or ``.txt``.
"""

from __future__ import annotations

import base64
import importlib.util
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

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
_PDF_STREAM_HEADER_LOOKBACK = 4096


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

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

    kind = detect_kind(report_path)
    if kind in ("markdown", "text"):
        text = _normalize_newlines(_decode_utf8(_read_bytes_checked(report_path), report_path))
        if not text.strip():
            raise SystemExit(f"文件为空: {report_path}")
        return text
    if kind == "html":
        html = _decode_utf8(_read_bytes_checked(report_path), report_path)
        text, _title = fetch._html_to_text(html)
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


def _read_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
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


def _find_pdftotext() -> str | None:
    try:
        return shutil.which("pdftotext")
    except OSError:
        return None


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
    return completed.stdout.decode("utf-8", "replace")


_PDF_LIB_EXTRACTORS: dict[str, Callable[[Path], str]] = {
    "pypdf": _extract_with_pypdf,
    "PyPDF2": _extract_with_pypdf2,
    "fitz": _extract_with_fitz,
    "pdfminer": _extract_with_pdfminer,
}


def _inflate_stream(raw: bytes) -> bytes:
    """Inflate a FlateDecode stream, tolerating a truncated tail and raw deflate."""
    errors: list[zlib.error] = []
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            return zlib.decompress(raw, wbits)
        except zlib.error as exc:  # pragma: no cover - branch depends on file data
            errors.append(exc)
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            decompressor = zlib.decompressobj(wbits)
            partial = decompressor.decompress(raw) + decompressor.flush()
            if partial:
                return partial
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


def _decode_pdf_stream(header: bytes, stream: bytes) -> bytes | None:
    """Apply the stream's filter chain; None when a filter is not supported."""
    filters = _PDF_FILTER_RE.findall(header)
    if not filters:
        # An explicit /Filter we cannot name is safer to skip than to guess.
        return None if b"/Filter" in header else stream
    data = stream
    for filter_name in filters:
        if filter_name == b"FlateDecode":
            try:
                data = _inflate_stream(data)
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


def _extract_with_stdlib_pdf(path: Path) -> str:
    data = _read_bytes_checked(path)
    pieces: list[str] = []
    for header, stream in _iter_pdf_streams(data):
        content = _decode_pdf_stream(header, stream)
        if content is None:
            continue
        if b"BT" not in content or (b"Tj" not in content and b"TJ" not in content):
            continue
        try:
            text = _ContentStreamParser(content).parse()
        except Exception:  # noqa: BLE001 - a damaged page must not kill the whole read
            continue
        if text.strip():
            pieces.append(text)
    return _clean_pdf_text("\n".join(pieces))


def _readable_ratio(text: str) -> float:
    if not text:
        return 0.0
    readable = sum(
        1 for char in text
        if char.isalnum() or char.isspace() or char in _READABLE_PUNCT
    )
    return readable / len(text)


def _pdf_failure_message(path: Path, attempted: list[str], poor: list[tuple[str, float]],
                         failures: list[tuple[str, str]]) -> str:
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
        if text and ratio >= _MIN_READABLE_RATIO:
            _announce_pdf_backend(path, name)
            return text
        poor.append((name, ratio))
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

    raise SystemExit(_pdf_failure_message(path, attempted, poor, failures))


if __name__ == "__main__":  # pragma: no cover - small manual diagnostic helper
    for argument in sys.argv[1:]:
        print(read_report_text(argument))
