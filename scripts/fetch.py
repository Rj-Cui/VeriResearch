"""Deterministic fetch and snapshot.

Per-URL stage order is explicit and each stage runs at most once (see
:func:`_stage_plan`):

* ``mode=agent``  -- agent, then Scrapling, then urllib;
* ``mode=auto``   -- Scrapling, then agent, then urllib;
* ``mode=local``  -- Scrapling, then urllib, then the agent fallback that the
  README documents for ``--agent-command`` (this is the default mode).

All stages of one URL share a single wall-clock deadline
(:class:`_Deadline`, ``fetch.timeout_seconds`` or ``fetch.deadline_seconds``),
so the worst case is bounded per URL instead of adding every stage timeout.
Transient failures (5xx / network / agent) are retried with exponential
backoff; 4xx responses are final except 408/429.

No agent turns by default. Every fetched source gets a snapshot and a sha256
hash. The result row records where its facts came from: ``status_source`` is
``"http"`` only for a real urllib response and ``"unknown"`` for Scrapling /
agent paths, and ``final_url_source`` is ``"http"`` only when a real redirect
target was observed. When the raw HTML body is kept beside the decoded text its
sha256 is recorded as ``raw_html_sha256`` for audit only: the raw hash never
takes part in evidence adjudication and ``content_hash`` still covers exactly
the decoded snapshot.
"""

from __future__ import annotations

import argparse
import codecs
import concurrent.futures
import contextlib
import html as html_lib
import ipaddress
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402

# External CLIs (Scrapling, the configured agent command) run through this
# alias so every caller gets :func:`util.run_capture`'s tree-killing timeout.
# ``subprocess.run(timeout=...)`` only kills the direct child: a browser/Node
# grandchild that inherited our pipes used to keep the fetch blocked far past
# the timeout.  Module-level so tests can replace the runner in one place.
_run_capture = util.run_capture

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

# Content types that may be decoded and stored as a text snapshot.  Anything
# else (PDF, Office, images, zip, octet-stream, ...) is evidence too, but must
# not be decoded as a web page: it is archived as raw bytes instead.
_TEXT_CONTENT_TYPES = frozenset({
    "text/html",
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/xml",
    "application/json",
    "application/ld+json",
    "application/xhtml+xml",
    "application/xml",
    # Feeds are served as XML; they used to fall into the binary branch and
    # were archived as sN.bin, which made every RSS/Atom source unverifiable.
    "application/rss+xml",
    "application/atom+xml",
})

# Read cap for urllib bodies.  Large binaries/pages must not be pulled into
# memory in full; the snapshot records that it was truncated.
DEFAULT_MAX_BYTES = 5_000_000

# Per-URL wall-clock budget shared by every stage of one fetch (Scrapling CLI
# attempts, agent, urllib) and by the retry loop.  ``fetch.timeout_seconds``
# used to apply to *each* stage, so a slow URL could legitimately burn several
# hundred seconds; ``fetch.deadline_seconds`` overrides the default below.
DEFAULT_DEADLINE_SECONDS = 45

# Agent stdout is evidence, not a log dump.  An agent that streams a whole trace
# (or a runaway summary) must fail the URL instead of filling the snapshot dir.
AGENT_MAX_STDOUT_BYTES = 2 * 1024 * 1024

# Retry policy: transient failures (5xx, network, agent failure) are retried
# with exponential backoff; client errors (4xx except 408/429) are final.  Two
# retries is a hard ceiling whatever the caller passes.
RETRY_MAX = 2
RETRY_BACKOFF_BASE = 0.5
RETRY_BACKOFF_MAX = 8.0
_RETRYABLE_STATUS = frozenset({408, 425, 429})
_NON_RETRYABLE_MARKERS = (
    "blocked URL",
    "unsupported content-type",
    "no agent_command",
    "empty agent_command",
    "error page detected",
    "agent output exceeded",
    "deadline",
)

# Text decoding: a body is decoded with the header charset, else the ``<meta>``
# declaration sniffed from its first 4096 bytes, and then falls back
# utf-8 -> gb18030 (GB18030 is a superset of GBK/GB2312).  A candidate whose
# decoded text has more than this share of U+FFFD is treated as the wrong
# guess.  GBK pages without a charset header used to be stored as UTF-8
# mojibake because the old code never left its default encoding.
META_CHARSET_SNIFF_BYTES = 4096
FFFD_RATIO_LIMIT = 0.002
FALLBACK_ENCODINGS = ("utf-8", "gb18030")

# A short page whose title/first line looks like one of these is treated as an
# error page, not as evidence.  The body-length guard (< 300 visible chars) and
# the explicit marker list keep this detection deliberately conservative: it is
# better to miss a disguised error page than to kill a real short source.
_ERROR_STATUS_LINE_RE = re.compile(r"^(?:404|403|500|502|503)\b")
_ERROR_PAGE_MARKERS = (
    # Chinese soft-404 / anti-bot pages.
    "页面不存在",
    "页面未找到",
    "该内容已被删除",
    "访问受限",
    "访问被拒绝",
    "请完成验证",
    "安全验证",
    # English equivalents: soft 404s, WAF blocks, JS interstitials.
    "Not Found",
    "Forbidden",
    "Access Denied",
    "403 Forbidden",
    "404 Not Found",
    "Page Not Found",
    "Just a moment",
    "Enable JavaScript",
)
_ERROR_PAGE_MAX_CHARS = 300

# WAF / verification interstitials are often larger than 300 visible characters
# (Cloudflare "Attention Required", captcha shells, "安全验证" pages).  They are
# rejected up to this size only when the title/first line carries one of the
# verification markers *and* the response claims success (HTTP 200, or an
# unknown status from the subprocess backends).  The markers stay specific to
# verification pages: generic status phrases such as "403 Forbidden" or bare
# "验证码" appear in ordinary prose and would kill real short articles.
_VERIFICATION_PAGE_MAX_CHARS = 800
_VERIFICATION_PAGE_MARKERS = (
    "just a moment",
    "attention required",
    "enable javascript",
    "checking your browser",
    "verify you are human",
    "verify you are a human",
    "are you a robot",
    "robot check",
    "captcha",
    "ddos protection",
    "access denied",
    "安全验证",
    "请完成验证",
    "人机验证",
    "访问验证",
    "请输入验证码",
    "滑动验证",
    "访问受限",
    "访问被拒绝",
)


# Control characters that may legally be part of a Python string (and survive
# ``urlsplit``) but must never reach an agent prompt: a newline in the URL used
# to start a fresh line and could inject instructions into the prompt.
_URL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip:
            self.parts.append(data)

    @property
    def text(self) -> str:
        text = "".join(self.parts)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text)
        return text.strip()

    @property
    def title(self) -> str:
        return " ".join("".join(self.title_parts).split()).strip()


def _html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.text, parser.title


def _guess_title(text: str, url: str) -> str:
    """Find a human-readable title without trusting the first nav/image line."""
    for line in text.splitlines():
        match = re.match(r"^#{1,6}\s+(.+)$", line.strip())
        if match:
            title = match.group(1).strip(" *")
            if len(title) >= 6:
                return title[:160]
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if match:
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
        if title:
            return title[:160]
    skip_prefixes = (
        "!", "[", "]", "字体", "首页", "旧版", "用户登录", "网站链接",
        "•", "·", "-", "*", ">",
    )
    for line in text.splitlines():
        candidate = line.strip(" #*-|\t")
        if len(candidate) < 8 or candidate.startswith(skip_prefixes):
            continue
        if re.fullmatch(r"\d{4}[-/年].*", candidate):
            continue
        if candidate.endswith("：") and len(candidate) < 20:
            continue
        if re.search(r"[一-鿿A-Za-z]", candidate):
            return candidate[:160]
    return urllib.parse.urlparse(url).netloc


_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', re.I)
_JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)


def _meta_map(html: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for tag in _META_TAG_RE.findall(html or ""):
        attrs = {key.lower(): value for key, value in _ATTR_RE.findall(tag)}
        key = (
            attrs.get("property")
            or attrs.get("name")
            or attrs.get("itemprop")
            or ""
        ).lower()
        content = attrs.get("content") or attrs.get("value")
        if key and content and key not in values:
            values[key] = html_lib.unescape(content.strip())
    return values


def _walk_json(value: Any):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item)


def _extract_metadata(html: str) -> dict[str, str | None]:
    """Extract a best-effort publisher and publication date from HTML.

    This is deliberately read-only and tolerant: missing metadata is normal.
    The verifier treats a missing date as "freshness unknown", not as proof.
    """
    meta = _meta_map(html)
    published = None
    for key in (
        "article:published_time",
        "og:published_time",
        "datepublished",
        "date-published",
        "pubdate",
        "publishdate",
        "publish_date",
        "dc.date",
        "dc.date.issued",
        "date",
    ):
        if meta.get(key):
            published = meta[key]
            break
    publisher = (
        meta.get("og:site_name")
        or meta.get("application-name")
        or meta.get("publisher")
        or meta.get("dc.publisher")
    )
    for raw in _JSONLD_RE.findall(html or ""):
        try:
            data = json.loads(html_lib.unescape(raw.strip()))
        except (json.JSONDecodeError, ValueError):
            continue
        for obj in _walk_json(data):
            if not published and obj.get("datePublished"):
                published = str(obj["datePublished"])
            if not publisher and obj.get("publisher"):
                pub = obj["publisher"]
                if isinstance(pub, dict):
                    publisher = str(pub.get("name") or "") or None
                elif isinstance(pub, str):
                    publisher = pub
    if not published:
        match = re.search(
            r"<time\b[^>]*\bdatetime=[\"']([^\"']+)[\"']", html or "", re.I
        )
        if match:
            published = html_lib.unescape(match.group(1))
    return {
        "published_at": published.strip() if published else None,
        "publisher": publisher.strip() if publisher else None,
    }


def _sanitize_url(url: Any) -> tuple[str, bool]:
    """Strip control characters from a URL and report whether any were found.

    ``urllib.parse.urlsplit`` tolerates embedded CR/LF/tabs, and such a URL is
    interpolated into the agent prompt, where a newline starts a fresh prompt
    line and can inject instructions.  The second value is ``True`` when the
    original string carried control characters; callers must treat that as a
    blocked URL and only ever use the sanitized first value.
    """
    text = str(url or "")
    had_control = bool(_URL_CONTROL_RE.search(text))
    return _URL_CONTROL_RE.sub("", text).strip(), had_control


def validate_url(url: str, allow_private: bool = False,
                 use_proxy: bool = False) -> tuple[bool, str]:
    """Reject non-HTTP(S) and, by default, private/loopback targets.

    This is a baseline SSRF guard, not a complete sandbox.  DNS rebinding is
    out of scope; callers that need intranet access can set
    fetch.allow_private_networks=true explicitly.

    The DNS stage follows the fetch path: in the default direct mode a name
    that cannot be resolved locally is a hard failure, while in proxy mode the
    proxy resolves the name, so a local resolution failure must not reject a
    target the proxy can still reach.
    """
    try:
        parsed = urllib.parse.urlparse(str(url))
    except ValueError as exc:
        return False, f"invalid URL: {exc}"
    if parsed.scheme not in ("http", "https"):
        return False, f"unsupported URL scheme: {parsed.scheme or 'none'}"
    host = parsed.hostname
    if not host:
        return False, "URL has no host"
    if allow_private:
        return True, ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        if use_proxy:
            return True, ""
        return False, f"DNS resolution failed: {exc}"
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False, f"private/loopback address blocked: {ip}"
    return True, ""


def _first_line(text: str | None) -> str:
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:160]
    return ""


def _sleep(seconds: float) -> None:
    """Indirection around :func:`time.sleep` so retry backoff is patchable.

    Tests (and callers with a fake clock) can replace ``fetch._sleep`` directly
    or patch ``time.sleep``; retries must never make the suite wall-clock bound.
    """
    time.sleep(max(0.0, float(seconds)))


class _Deadline:
    """One wall-clock budget shared by every stage of a single URL fetch.

    ``timeout_seconds`` used to be handed to each backend independently, so the
    worst case was the *sum* of every stage timeout (twice for the duplicated
    agent call).  A deadline gives every stage only the time that is left, and
    :meth:`stage_timeout` reports ``None`` once the budget is gone so the
    remaining stages are skipped instead of starting a new long wait.
    """

    def __init__(self, seconds: float) -> None:
        try:
            budget = float(seconds)
        except (TypeError, ValueError):
            budget = float(DEFAULT_DEADLINE_SECONDS)
        self._end = time.monotonic() + max(0.0, budget)

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def stage_timeout(self, desired: float) -> int | None:
        """Seconds this stage may use: ``desired`` capped by what is left."""
        remaining = self.remaining()
        if remaining <= 0.0:
            return None
        try:
            desired = float(desired)
        except (TypeError, ValueError):
            desired = float(DEFAULT_DEADLINE_SECONDS)
        if desired <= 0.0:
            return 1
        return max(1, int(math.ceil(min(desired, remaining))))


def _budget_seconds(config: dict) -> float:
    """Per-URL wall-clock budget in seconds (fetch.deadline_seconds/timeout)."""
    fetch_cfg = (config or {}).get("fetch", {}) or {}
    try:
        timeout = float(fetch_cfg.get("timeout_seconds", DEFAULT_DEADLINE_SECONDS))
    except (TypeError, ValueError):
        timeout = float(DEFAULT_DEADLINE_SECONDS)
    try:
        deadline = float(fetch_cfg.get("deadline_seconds") or timeout)
    except (TypeError, ValueError):
        deadline = timeout
    return max(1.0, deadline)


_STAGE_ORDER_BY_MODE = {
    "agent": ("agent", "scrapling", "urllib"),
    "auto": ("scrapling", "agent", "urllib"),
}
_DEFAULT_STAGE_ORDER = ("scrapling", "urllib", "agent")


def _stage_plan(mode: str, tool: str, has_scrapling: bool,
                has_agent: bool) -> list[str]:
    """Ordered fetch stages for one URL, each appearing at most once.

    The preference order is explicit per ``fetch.mode`` (see the module
    docstring).  ``mode=agent`` used to reach the ``agent`` stage twice: once as
    the preferred backend and once as the generic fallback after urllib, which
    doubled the worst-case latency and stored the second answer.
    """
    mode_key = str(mode or "local").strip().lower()
    order = _STAGE_ORDER_BY_MODE.get(mode_key, _DEFAULT_STAGE_ORDER)
    tool_key = str(tool or "auto").strip().lower()
    plan: list[str] = []
    for stage in order:
        if stage == "scrapling":
            if not has_scrapling or tool_key not in ("auto", "scrapling"):
                continue
        elif stage == "agent":
            if not has_agent:
                continue
        if stage not in plan:
            plan.append(stage)
    return plan


def _retry_delay(retry_index: int) -> float:
    """Exponential backoff (0.5s, 1s, ...) capped at :data:`RETRY_BACKOFF_MAX`."""
    try:
        index = max(0, int(retry_index))
    except (TypeError, ValueError):
        index = 0
    return min(float(RETRY_BACKOFF_MAX), RETRY_BACKOFF_BASE * (2 ** index))


def _should_retry(row: dict[str, Any]) -> bool:
    """Decide whether a failed source row may be fetched again.

    * 4xx is final (the server understood the request) except 408/429;
    * 5xx and network/agent/Scrapling failures are transient and retried;
    * deterministic failures (blocked URL, binary content type, detected error
      page, oversized agent output, exhausted deadline) are final.
    """
    if not row or row.get("snapshot_path"):
        return False
    status = row.get("status")
    if isinstance(status, int) and not isinstance(status, bool):
        if status >= 500:
            return True
        if status >= 400:
            return status in _RETRYABLE_STATUS
    detail = f"{row.get('notes') or ''} {row.get('error') or ''}".strip()
    if not detail:
        return False
    if any(marker.lower() in detail.lower() for marker in _NON_RETRYABLE_MARKERS):
        return False
    return True


def _normalize_domain(value: str) -> str:
    """Normalize a URL/host to the key used for per-domain limiting.

    Lower-case, no ``www.`` prefix, no port, no trailing dot: ``Example.COM:443``
    and ``https://example.com/`` must share one limiter.  Keying on the raw
    ``netloc`` let one server get ``2 × (case/www/port)`` times its concurrency
    budget by varying the spelling of the same host.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        if "://" in text:
            parsed = urllib.parse.urlsplit(text)
        else:
            parsed = urllib.parse.urlsplit("//" + text.lstrip("/"))
        host = parsed.hostname or ""
    except ValueError:
        host = ""
    if not host:
        # Fall back to a cheap textual normalization instead of returning a
        # value that would let every broken URL into its own bucket.
        host = text.split("/", 1)[0].rcasefold()
        host = host.rsplit("@", 1)[-1]
        if host.startswith("["):
            host = host.split("]", 1)[0].lstrip("[")
        elif ":" in host:
            host = host.split(":", 1)[0]
    host = host.strip().rstrip(".").casefold()
    if host.startswith("www."):
        host = host[4:]
    return host


# Alias used by the per-domain limiter; kept private with the rest of the
# fetch internals.
_domain_key = _normalize_domain


def _looks_like_error_page(text: str | None, title: str | None = None,
                           status: int | None = None) -> bool:
    """Conservatively detect an HTTP error / WAF page stored as if it were content.

    Two independent guards, each requiring the marker to appear in the title or
    the first non-empty line (so a real article that merely mentions an error
    code in prose is safe):

    * short page: fewer than 300 visible characters and a status code / error
      marker in the title or first line (soft 404, WAF block, JS interstitial);
    * WAF / verification interstitial: fewer than 800 visible characters and a
      verification marker in the title or first line, applied when the response
      claims success (``status`` 200, or unknown for the subprocess backends).
      In the same window a generic error marker is trusted only in the
      *document title* ("404 Not Found" pages that stayed under the radar).

    A real long article (>800 visible characters) is never rejected by the
    second guard, and the short-page guard is unchanged.  The heuristic is
    applied to every backend, including the Scrapling/agent paths whose HTTP
    status is unknown.
    """
    body = str(text or "")
    visible_chars = len(re.sub(r"\s+", "", body))
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    first_line = lines[0] if lines else ""
    candidates = [
        candidate
        for candidate in (str(title or "").strip(), first_line)
        if candidate
    ]
    if not candidates:
        return False
    if visible_chars < _ERROR_PAGE_MAX_CHARS:
        for candidate in candidates:
            if _ERROR_STATUS_LINE_RE.match(candidate):
                return True
            lowered = candidate.lower()
            if any(marker.lower() in lowered for marker in _ERROR_PAGE_MARKERS):
                return True
    if (status is None or status == 200) and visible_chars < _VERIFICATION_PAGE_MAX_CHARS:
        for candidate in candidates:
            lowered = candidate.lower()
            if any(marker in lowered for marker in _VERIFICATION_PAGE_MARKERS):
                return True
        # A page that titles itself "404 Not Found" is an error page at any
        # length up to the window.  Only the *document title* is used here: a
        # real article's first line may legitimately discuss HTTP status codes
        # (that is exactly the false positive the P1 long-article test guards),
        # while a title is the page's own description of itself.
        title_text = str(title or "").strip().lower()
        if title_text and any(
            marker.lower() in title_text for marker in _ERROR_PAGE_MARKERS
        ):
            return True
    return False


def _content_type_mime(content_type: str | None) -> str:
    return str(content_type or "").split(";", 1)[0].strip().lower()


def _is_text_content_type(content_type: str | None) -> bool:
    """True for types we can honestly decode to a text snapshot.

    A missing Content-Type keeps the legacy text path; every other non-listed
    type is treated as binary and archived to ``sN.bin`` instead.
    """
    mime = _content_type_mime(content_type)
    if not mime:
        return True
    return mime in _TEXT_CONTENT_TYPES


def _trim_incomplete_tail(raw: bytes, charset: str) -> bytes:
    """Drop a character that the ``max_bytes`` cut split down the middle.

    Decoding the truncated body with ``errors="replace"`` would turn the
    partial run into U+FFFD, i.e. a character that is not in the source but
    would be stored in the evidence snapshot.  The stdlib incremental decoder
    reports the trailing bytes of an incomplete character; cut them off and
    decode a clean prefix instead.
    """
    try:
        decoder = codecs.getincrementaldecoder(charset)(errors="strict")
        decoder.decode(raw, final=False)
    except (LookupError, UnicodeDecodeError):
        return raw
    buffered, _flags = decoder.getstate()
    if not buffered:
        return raw
    return raw[: len(raw) - len(buffered)]


_META_CHARSET_TAG_RE = re.compile(rb"<meta\b[^>]*>", re.I)
_CHARSET_VALUE_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([\w.:-]+)", re.I)


def _sniff_meta_charset(raw: bytes,
                        limit: int = META_CHARSET_SNIFF_BYTES) -> str | None:
    """Find a charset declared by ``<meta charset>`` / ``<meta http-equiv>``.

    Only the first ``limit`` bytes (the ``<head>`` of any real page) are
    inspected, and only inside ``<meta>`` tags, so a body that merely quotes
    "charset=..." in prose cannot decide the decoding.
    """
    try:
        head = bytes(raw or b"")[: max(0, int(limit))]
    except (TypeError, ValueError):
        return None
    for tag in _META_CHARSET_TAG_RE.findall(head):
        match = _CHARSET_VALUE_RE.search(tag)
        if not match:
            continue
        charset = match.group(1).decode("ascii", "ignore").strip()
        if charset:
            return charset
    return None


def _replacement_ratio(text: str) -> float:
    if not text:
        return 0.0
    return text.count("\ufffd") / len(text)


def _decode_text(raw: bytes, *, declared: str | None = None) -> str:
    """Decode a web text body, trying the honest candidates in order.

    Order: the charset declared by the HTTP header, else the ``<meta>``
    declaration (only one of the two can be the "primary" guess), then utf-8
    and gb18030.  The first candidate whose U+FFFD share stays under
    :data:`FFFD_RATIO_LIMIT` wins; if every candidate is worse, the least
    damaged one is kept so a truncated/odd body still yields text.

    This is what fixes GBK pages with no charset header: they used to be
    decoded as utf-8 with replacement and stored as mojibake evidence.
    """
    raw = bytes(raw or b"")
    candidates: list[str] = []
    if declared:
        candidates.append(str(declared))
    else:
        sniffed = _sniff_meta_charset(raw)
        if sniffed:
            candidates.append(sniffed)
    candidates.extend(FALLBACK_ENCODINGS)
    seen: set[str] = set()
    best: tuple[float, str] | None = None
    for charset in candidates:
        key = str(charset or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        try:
            text = raw.decode(charset)
        except (UnicodeDecodeError, LookupError):
            try:
                text = raw.decode(charset, errors="replace")
            except (LookupError, UnicodeError):
                continue
        ratio = _replacement_ratio(text)
        if ratio <= FFFD_RATIO_LIMIT:
            return text
        if best is None or ratio < best[0]:
            best = (ratio, text)
    if best is not None:
        return best[1]
    return raw.decode("utf-8", errors="replace")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect hop, not just the URL the user typed.

    ``validate_url`` used to run once, before urllib followed any ``Location``
    header; a public URL that 302s to ``http://127.0.0.1/...`` was fetched and
    stored as evidence.  This handler blocks the hop at redirect time and also
    rejects schemes other than http(s) (urllib itself allows ftp redirects).
    """

    def __init__(self, allow_private: bool, use_proxy: bool) -> None:
        super().__init__()
        self._allow_private = allow_private
        self._use_proxy = use_proxy

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        allowed, reason = validate_url(
            newurl, allow_private=self._allow_private, use_proxy=self._use_proxy
        )
        if not allowed:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"redirect to {newurl!r} blocked: {reason}",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(use_proxy: bool = False,
            allow_private: bool = False) -> urllib.request.OpenerDirector:
    """Build the urllib opener used for evidence fetches.

    Proxies are bypassed by default: ``ProxyHandler({})`` installs no proxy
    routes, so a system/registry proxy can never rewrite a local or intranet
    fetch (the old ``urlopen`` path did exactly that).  Set
    ``fetch.use_proxy=true`` to opt back into the system proxy configuration.

    The redirect handler keeps the SSRF guard effective on every hop.
    """
    handlers: list[Any] = [_SafeRedirectHandler(allow_private, use_proxy)]
    if not use_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    else:
        handlers.append(urllib.request.ProxyHandler())
    return urllib.request.build_opener(*handlers)


def _process_error(proc: subprocess.CompletedProcess) -> str:
    return (proc.stderr or proc.stdout or "").strip()[:500]


def _run_scrapling(exe: str, url: str, out_dir: Path, source_id: str,
                   timeout: int) -> dict[str, Any]:
    """Try the Scrapling CLI and return a partial outcome dict.

    The CLI does not report the HTTP status of the response on a successful
    run, so ``status`` stays ``None`` and ``status_source`` is ``"unknown"``;
    :func:`fetch_one` compensates by rejecting recognizable error pages.

    ``--timeout`` is passed so Scrapling's own network timeout fires before our
    subprocess kill (otherwise the CLI's much longer internal default wins).
    The unit differs per subcommand: seconds for ``get``, milliseconds for
    ``fetch`` (confirmed with ``scrapling extract ... --help``).
    """
    timeout = max(1, int(timeout))
    outer_timeout = timeout + 10  # let the CLI report its own timeout error
    md_path = out_dir / f"{source_id}.md"
    cmd = [
        exe, "extract", "get", url, str(md_path), "--ai-targeted",
        "--timeout", str(timeout),
    ]
    first_error = ""
    try:
        proc = _run_capture(cmd, timeout=outer_timeout)
        if proc.returncode == 0 and md_path.exists() and md_path.stat().st_size > 0:
            return {
                "snapshot": md_path, "method": "scrapling:get", "error": "",
                "status": None, "status_source": "unknown",
                "content_type": None, "final_url": url,
                "final_url_source": "assumed", "metadata": {}, "notes": None,
            }
        first_error = _process_error(proc)
    except subprocess.TimeoutExpired:
        first_error = f"scrapling get timed out after {outer_timeout}s"
    except Exception as exc:  # noqa: BLE001
        first_error = f"{type(exc).__name__}: {exc}"

    html_path = out_dir / f"{source_id}.html"
    cmd = [
        exe, "extract", "fetch", url, str(html_path), "--solve-cloudflare",
        "--network-idle", "--timeout", str(timeout * 1000),
    ]
    try:
        proc = _run_capture(cmd, timeout=outer_timeout)
        if proc.returncode == 0 and html_path.exists() and html_path.stat().st_size > 0:
            html = html_path.read_text(encoding="utf-8", errors="replace")
            text, html_title = _html_to_text(html)
            txt_path = out_dir / f"{source_id}.txt"
            txt_path.write_text(text, encoding="utf-8")
            return {
                "snapshot": txt_path, "method": "scrapling:fetch", "error": "",
                "status": None, "status_source": "unknown",
                "content_type": None, "final_url": url,
                "final_url_source": "assumed",
                "metadata": _extract_metadata(html), "notes": None,
                "html_title": html_title or None,
            }
        return {
            "snapshot": None, "method": "scrapling:fetch",
            "error": _process_error(proc), "status": None,
            "status_source": "unknown", "content_type": None,
            "final_url": url, "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }
    except subprocess.TimeoutExpired:
        error = f"scrapling fetch timed out after {outer_timeout}s"
        return {
            "snapshot": None, "method": "scrapling:fetch",
            "error": f"{first_error}; {error}" if first_error else error,
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": url, "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "snapshot": None, "method": "scrapling:fetch",
            "error": f"{first_error}; {type(exc).__name__}: {exc}",
            "status": None, "status_source": "unknown", "content_type": None,
            "final_url": url, "final_url_source": "assumed",
            "metadata": {}, "notes": None,
        }


def _urllib_fetch(url: str, out_dir: Path, source_id: str, timeout: int, *,
                  use_proxy: bool = False, allow_private: bool = False,
                  max_bytes: int = DEFAULT_MAX_BYTES) -> dict[str, Any]:
    """Fetch with urllib and return a partial outcome dict.

    Content-Type decides the storage form: web text is decoded to ``sN.txt``
    (plus the raw ``sN.html``), everything else is archived as raw
    ``sN.bin`` bytes and reported as a failed text snapshot.
    """
    outcome: dict[str, Any] = {
        "snapshot": None, "method": "urllib", "error": "",
        "status": None, "status_source": "unknown", "content_type": None,
        "final_url": url, "final_url_source": "assumed",
        "metadata": {}, "notes": None, "bytes": 0,
    }
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _opener(use_proxy, allow_private).open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            content_type = response.headers.get("Content-Type", "") or ""
            final_url = response.geturl() or url
            if final_url != url:
                # Defence in depth: the redirect handler should have blocked a
                # bad hop already, but never store from a target that fails the
                # policy for any other reason.
                final_ok, final_reason = validate_url(
                    final_url, allow_private=allow_private, use_proxy=use_proxy
                )
                if not final_ok:
                    outcome.update(
                        error=f"redirect target rejected: {final_reason}",
                        final_url=final_url, final_url_source="http",
                    )
                    return outcome
            outcome.update(
                status=status, status_source="http",
                content_type=content_type or None,
                final_url=final_url, final_url_source="http",
            )
            raw = response.read(max_bytes + 1)
            truncated = len(raw) > max_bytes
            if truncated:
                raw = raw[:max_bytes]
            outcome["bytes"] = len(raw)
            if truncated:
                outcome["notes"] = f"truncated at {max_bytes} bytes"

            if not _is_text_content_type(content_type):
                binary_path = out_dir / f"{source_id}.bin"
                binary_path.write_bytes(raw)
                mime = _content_type_mime(content_type) or "unknown"
                error = f"unsupported content-type: {mime}"
                if truncated:
                    error = f"{error}; truncated at {max_bytes} bytes"
                error = f"{error}; raw bytes saved to {binary_path.name}"
                outcome["error"] = error
                return outcome

            header_charset = None
            match = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", content_type, re.I)
            if match:
                header_charset = match.group(1)
            if truncated:
                # Never decode half a multi-byte character: back up to the
                # last complete one and report the trimmed size.
                raw = _trim_incomplete_tail(
                    raw,
                    header_charset or _sniff_meta_charset(raw) or "utf-8",
                )
                outcome["bytes"] = len(raw)
            html = _decode_text(raw, declared=header_charset)

            html_path = out_dir / f"{source_id}.html"
            html_path.write_bytes(raw)
            text, html_title = _html_to_text(html)
            txt_path = out_dir / f"{source_id}.txt"
            txt_path.write_text(text, encoding="utf-8")
            outcome.update(
                snapshot=txt_path, metadata=_extract_metadata(html),
                html_title=html_title or None,
            )
            return outcome
    except urllib.error.HTTPError as exc:
        final_url = url
        try:
            final_url = exc.geturl() or url
        except Exception:  # noqa: BLE001
            pass
        headers = getattr(exc, "headers", None)
        outcome.update(
            error=f"HTTP {int(exc.code)}: {exc.reason}",
            status=int(exc.code), status_source="http",
            final_url=final_url, final_url_source="http",
            content_type=headers.get("Content-Type") if headers is not None else None,
        )
        return outcome
    except Exception as exc:  # noqa: BLE001
        outcome["error"] = f"{type(exc).__name__}: {exc}"
        return outcome


def _agent_fetch(url: str, out_dir: Path, source_id: str, config: dict,
                 timeout: int) -> tuple[Path | None, str, str]:
    """Optional agent-backed fetch. The command gets the URL on stdin and must
    return the page's main text, not a summary."""
    fetch_cfg = config.get("fetch", {}) if config else {}
    raw_command = fetch_cfg.get("agent_command")
    if not raw_command:
        return None, "agent", "no agent_command configured"
    # util.split_command keeps Windows backslash paths intact (shlex.split used
    # to turn C:\Python311\python.exe into C:Python311python.exe).
    command = util.split_command(raw_command)
    if not command:
        return None, "agent", "empty agent_command"
    # Never interpolate a control-character URL into the prompt: a CR/LF there
    # would start a new prompt line (prompt injection).
    prompt_url, _ = _sanitize_url(url)
    prompt = (
        "Fetch ONLY this URL and return its main text as Markdown. "
        "Do not summarize, do not invent, do not add a preamble. "
        "If you cannot access it, return exactly: ERROR: <reason>\n\n"
        f"URL: {prompt_url}\n"
    )
    try:
        proc = _run_capture(command, input_text=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "agent", f"agent command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        return None, "agent", f"{type(exc).__name__}: {exc}"
    stdout = proc.stdout or ""
    stdout_bytes = len(stdout.encode("utf-8", errors="replace"))
    if stdout_bytes > AGENT_MAX_STDOUT_BYTES:
        return None, "agent", (
            f"agent output exceeded {AGENT_MAX_STDOUT_BYTES} bytes "
            f"({stdout_bytes} bytes); refusing to store it as evidence"
        )
    text = stdout.strip()
    if proc.returncode != 0 or not text or text.upper().startswith("ERROR:"):
        return None, "agent", (proc.stderr or text or f"exit {proc.returncode}").strip()[:500]
    path = out_dir / f"{source_id}.md"
    path.write_text(text, encoding="utf-8")
    return path, f"agent:{Path(command[0]).name}", ""


def _agent_outcome(url: str, out_dir: Path, source_id: str, config: dict,
                   timeout: int) -> dict[str, Any]:
    path, method, error = _agent_fetch(url, out_dir, source_id, config, timeout)
    return {
        "snapshot": path, "method": method, "error": error,
        "status": None, "status_source": "unknown", "content_type": None,
        "final_url": url, "final_url_source": "assumed",
        "metadata": {}, "notes": None,
    }


def _failure_row(url: str, source_id: str, error: str, *,
                 status: int | None = None, status_source: str = "unknown",
                 method: str = "", final_url: str | None = None,
                 final_url_source: str = "assumed", content_type: str = "",
                 size_bytes: int = 0) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "url": url,
        "final_url": final_url or url,
        "final_url_source": final_url_source,
        "fetched_at": util.now_iso(),
        "status": status,
        "status_source": status_source,
        "content_hash": "sha256:" + ("0" * 64),
        "snapshot_path": "",
        "title": None,
        "publisher": None,
        "published_at": None,
        "method": method,
        "content_type": content_type or None,
        "bytes": size_bytes,
        "notes": error or "fetch failed",
    }


def _reject_snapshot(out_dir: Path, source_id: str, snapshot: Path) -> None:
    """Take a rejected snapshot out of the evidence set.

    The bytes are renamed with a ``.rejected`` suffix instead of deleted so a
    human can still inspect what was served; what matters is that no
    ``sN.txt``/``sN.md`` remains that would look like a valid snapshot.
    """
    candidates = {Path(snapshot)}
    for suffix in (".html", ".txt", ".md", ".bin"):
        candidate = out_dir / f"{source_id}{suffix}"
        if candidate.is_file():
            candidates.add(candidate)
    for path in candidates:
        if not path.is_file():
            continue
        rejected = path.with_name(path.name + ".rejected")
        try:
            path.replace(rejected)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass


def _read_snapshot_artifacts(out_dir: Path, source_id: str,
                             snapshot: Path) -> dict[str, Any]:
    """Read a stored snapshot and, when present, its raw-HTML sibling.

    A ``.html`` snapshot is the visible text of a decoded page, so its title is
    extracted here; ``sN.html`` is kept next to the evidence file for audit and
    its sha256 is computed here (it never takes part in evidence adjudication).
    """
    snapshot = Path(snapshot)
    raw_bytes = snapshot.read_bytes()
    text = snapshot.read_text(encoding="utf-8", errors="replace")
    if snapshot.suffix == ".html":
        visible_text, title = _html_to_text(text)
        guess_text = visible_text or text
    else:
        visible_text, title = text, ""
        guess_text = text
    raw_html_path = out_dir / f"{source_id}.html"
    raw_html_sha256 = ""
    if raw_html_path.is_file():
        raw_html_bytes = raw_html_path.read_bytes()
        if raw_html_bytes:
            raw_html_sha256 = util.sha256_bytes(raw_html_bytes)
    return {
        "snapshot": snapshot,
        "raw_bytes": raw_bytes,
        "visible_text": visible_text,
        "title": title,
        "guess_text": guess_text,
        "raw_html_path": raw_html_path,
        "raw_html_sha256": raw_html_sha256,
    }


def _snapshot_metadata(outcome: dict[str, Any],
                       raw_html_path: Path) -> dict[str, Any]:
    """Metadata from the stage outcome, topped up from the raw HTML sibling.

    The Scrapling ``extract fetch`` branch leaves ``sN.html`` on disk; read it
    when the CLI result could not carry ``published_at``/``publisher`` itself.
    """
    metadata = dict(outcome.get("metadata") or {})
    if not metadata.get("published_at") or not metadata.get("publisher"):
        if raw_html_path.is_file():
            from_html = _extract_metadata(
                raw_html_path.read_text(encoding="utf-8", errors="replace")
            )
            for key in ("published_at", "publisher"):
                if not metadata.get(key) and from_html.get(key):
                    metadata[key] = from_html[key]
    return metadata


def _document_title(outcome: dict[str, Any], raw_html_path: Path) -> str:
    """The served document's ``<title>``; used only for error-page detection."""
    document_title = str(outcome.get("html_title") or "").strip()
    if not document_title and raw_html_path.is_file():
        document_title = _html_to_text(_decode_text(raw_html_path.read_bytes()))[1]
    return document_title


def _join_notes(attempt_errors: list[str], outcome: dict[str, Any],
                raw_html_sha256: str) -> str | None:
    """Aggregate stage errors, backend notes and the raw-HTML audit note."""
    notes_parts = [error for error in attempt_errors if error]
    if outcome.get("notes"):
        notes_parts.append(str(outcome["notes"]))
    if raw_html_sha256:
        notes_parts.append(
            "raw_html_sha256 recorded; raw html 不参与证据判定 "
            "(audit only, never used to support or reject a claim)"
        )
    return "; ".join(notes_parts) or None


def _error_page_row(url: str, out_dir: Path, source_id: str, snapshot: Path,
                    outcome: dict[str, Any], visible_text: str, status: Any,
                    status_source: str, final_url: str, final_url_source: str,
                    content_type: str, size_bytes: int) -> dict[str, Any]:
    """Reject an error/WAF page and report it as a failed source row.

    The snapshot is renamed ``.rejected`` (kept for a human, never evidence).
    A real HTTP status is preserved; an unknown backend status becomes the
    canonical 404 so an error page can never look like a 200 source.
    """
    _reject_snapshot(out_dir, source_id, snapshot)
    notes = f"error page detected: {_first_line(visible_text) or 'unknown'}"
    reject_status = status
    if status_source != "http" or not isinstance(status, int):
        reject_status = 404
    return _failure_row(
        url, source_id, notes, status=reject_status,
        status_source=status_source, method=outcome.get("method") or "",
        final_url=final_url, final_url_source=final_url_source,
        content_type=content_type, size_bytes=size_bytes,
    )


def _finalize_fetch_row(url: str, out_dir: Path, source_id: str,
                        outcome: dict[str, Any], attempt_errors: list[str],
                        title_override: str | None) -> dict[str, Any]:
    """Build the ledger row for a snapshot that landed on disk."""
    arts = _read_snapshot_artifacts(out_dir, source_id, outcome["snapshot"])
    title = arts["title"]
    if title_override:
        title = str(title_override).strip()
    elif not title:
        title = _guess_title(arts["guess_text"], url)
    raw_html_sha256 = arts["raw_html_sha256"]
    metadata = _snapshot_metadata(outcome, arts["raw_html_path"])

    status = outcome.get("status")
    status_source = outcome.get("status_source") or (
        "http" if status is not None else "unknown"
    )
    final_url = outcome.get("final_url") or url
    final_url_source = outcome.get("final_url_source") or "assumed"
    content_type = outcome.get("content_type") or ""

    # The <title> of the served document is the strongest signal for a WAF /
    # verification interstitial ("安全验证", "Attention Required", ...), and it
    # is not part of the visible text the short-page guard looks at.  Prefer it
    # over the guessed first-line title for error-page detection.
    document_title = _document_title(outcome, arts["raw_html_path"])
    if _looks_like_error_page(
        arts["visible_text"], document_title or title, status=status
    ):
        return _error_page_row(
            url, out_dir, source_id, arts["snapshot"], outcome,
            arts["visible_text"], status, status_source, final_url,
            final_url_source, content_type, len(arts["raw_bytes"]),
        )

    row: dict[str, Any] = {
        "source_id": source_id,
        "url": url,
        "final_url": final_url,
        "final_url_source": final_url_source,
        "fetched_at": util.now_iso(),
        "status": status,
        "status_source": status_source,
        "content_hash": util.sha256_bytes(arts["raw_bytes"]),
        "snapshot_path": arts["snapshot"].relative_to(out_dir.parent).as_posix(),
        "title": title or None,
        "publisher": metadata.get("publisher"),
        "published_at": metadata.get("published_at"),
        "method": outcome.get("method") or "",
        "content_type": content_type or None,
        "bytes": len(arts["raw_bytes"]),
        "notes": _join_notes(attempt_errors, outcome, raw_html_sha256),
    }
    if raw_html_sha256:
        row["raw_html_sha256"] = raw_html_sha256
    return row


def _resolve_fetch_plan(config: dict) -> dict[str, Any]:
    """Resolve the ``fetch.*`` options one ``fetch_one`` call runs with.

    Extracted verbatim from :func:`fetch_one`: timeout, tool, mode, agent
    command, Scrapling executable, proxy / private-network policy and
    ``max_bytes``.  This is pure parsing with the same defaults and the same
    ``TypeError``/``ValueError`` behaviour, so it cannot change what a fetch
    observes.
    """
    fetch_cfg = config.get("fetch", {}) if config else {}
    timeout = int(fetch_cfg.get("timeout_seconds", 45))
    tool = fetch_cfg.get("tool", "auto")
    mode = fetch_cfg.get("mode", "local")
    agent_command = fetch_cfg.get("agent_command")
    tools = (config or {}).get("_tools", {}) or {}
    exe = tools.get("scrapling") or None
    allow_private = bool(fetch_cfg.get("allow_private_networks", False))
    use_proxy = bool(fetch_cfg.get("use_proxy", False))
    try:
        max_bytes = max(1, int(fetch_cfg.get("max_bytes", DEFAULT_MAX_BYTES)))
    except (TypeError, ValueError):
        max_bytes = DEFAULT_MAX_BYTES
    return {
        "timeout": timeout,
        "tool": tool,
        "mode": mode,
        "agent_command": agent_command,
        "exe": exe,
        "allow_private": allow_private,
        "use_proxy": use_proxy,
        "max_bytes": max_bytes,
    }


def _fetch_via_stages(url: str, out_dir: Path, source_id: str, config: dict,
                      plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Run the per-mode stage order for one URL, each backend at most once.

    The order comes straight from :func:`_stage_plan`, so ``mode=agent`` still
    calls the agent once (preferred backend, never a second time as the generic
    fallback) and ``mode=local`` still keeps the agent as the last fallback.
    All stages share one wall-clock deadline.  Returns the last outcome and the
    aggregated error strings :func:`fetch_one` turns into ``notes``.
    """
    outcome: dict[str, Any] = {}
    attempt_errors: list[str] = []
    budget = _budget_seconds(config)
    deadline = _Deadline(budget)
    stages = _stage_plan(
        plan["mode"], plan["tool"], bool(plan["exe"]),
        bool(plan["agent_command"]),
    )

    def attempt(candidate: dict[str, Any]) -> bool:
        nonlocal outcome
        outcome = candidate
        snapshot = candidate.get("snapshot")
        if snapshot is not None and Path(snapshot).is_file():
            return True
        if candidate.get("error"):
            attempt_errors.append(str(candidate["error"]))
        return False

    # One pass over the explicit per-mode stage order: no backend is called
    # twice for the same URL, and every stage only gets the deadline that is
    # left instead of a fresh full timeout.
    for stage in stages:
        if outcome.get("snapshot") is not None and Path(outcome["snapshot"]).is_file():
            break
        stage_timeout = deadline.stage_timeout(plan["timeout"])
        if stage_timeout is None:
            attempt_errors.append(
                f"fetch deadline ({budget:g}s) exceeded before {stage} stage"
            )
            break
        if stage == "agent":
            attempt(_agent_outcome(url, out_dir, source_id, config, stage_timeout))
        elif stage == "scrapling":
            attempt(_run_scrapling(plan["exe"], url, out_dir, source_id,
                                   stage_timeout))
        else:
            attempt(_urllib_fetch(
                url, out_dir, source_id, stage_timeout,
                use_proxy=plan["use_proxy"],
                allow_private=plan["allow_private"],
                max_bytes=plan["max_bytes"],
            ))
    return outcome, attempt_errors


def fetch_one(url: str, out_dir: Path, source_id: str, config: dict,
              title_override: str | None = None) -> dict[str, Any]:
    # Entry-point URL hygiene: CR/LF/tab/control characters pass ``urlsplit``
    # but would be interpolated into the agent prompt as real prompt lines.
    # Block them outright; every use below (validation, fetch, prompt, ledger
    # row) sees only the sanitized URL.
    url, had_control = _sanitize_url(url)
    if had_control:
        return _failure_row(
            url, source_id, "blocked URL: control characters in URL",
            final_url=url,
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = _resolve_fetch_plan(config)

    allowed, reason = validate_url(
        url, allow_private=plan["allow_private"], use_proxy=plan["use_proxy"]
    )
    if not allowed:
        return _failure_row(url, source_id, f"blocked URL: {reason}", final_url=url)

    outcome, attempt_errors = _fetch_via_stages(
        url, out_dir, source_id, config, plan
    )

    snapshot = outcome.get("snapshot")
    if snapshot is not None and Path(snapshot).is_file():
        return _finalize_fetch_row(
            url, out_dir, source_id, outcome, attempt_errors, title_override
        )

    error = "; ".join(error for error in attempt_errors if error) or "fetch failed"
    return _failure_row(
        url, source_id, error,
        status=outcome.get("status"),
        status_source=outcome.get("status_source") or "unknown",
        method=outcome.get("method") or "",
        final_url=outcome.get("final_url") or url,
        final_url_source=outcome.get("final_url_source") or "assumed",
        content_type=outcome.get("content_type") or "",
        size_bytes=int(outcome.get("bytes") or 0),
    )


def _normalize_urls(data: Any) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if isinstance(data, dict):
        data = data.get("urls", [])
    for item in data or []:
        if isinstance(item, str):
            rows.append({"title": "", "url": item})
        elif isinstance(item, dict) and item.get("url"):
            rows.append({"title": str(item.get("title") or ""), "url": str(item["url"])})
    # dedupe by URL, keep first
    seen = set()
    unique = []
    for row in rows:
        if row["url"] not in seen:
            seen.add(row["url"])
            unique.append(row)
    return unique


def _source_number(source_id: Any) -> int | None:
    match = re.fullmatch(r"s(\d+)", str(source_id or ""))
    return int(match.group(1)) if match else None


def _reusable_source(existing: list[dict[str, Any]], url: str,
                     run_dir: Path) -> dict[str, Any] | None:
    """Return an already-fetched row for this URL, if one can be trusted.

    ``snapshot_path`` must be non-empty and the file must still exist, so a
    stale ledger entry cannot silently satisfy the evidence chain.
    """
    for row in reversed(existing):
        if not row.get("snapshot_path"):
            continue
        if url not in (row.get("url"), row.get("final_url")):
            continue
        if (run_dir / str(row["snapshot_path"])).is_file():
            return row
    return None


def _default_provenance(row: dict[str, Any]) -> dict[str, Any]:
    """Backfill honest provenance on rows written before it was recorded."""
    if "status_source" not in row:
        row["status_source"] = "unknown"
    if "final_url_source" not in row:
        row["final_url_source"] = "assumed"
    return row


# Serializes the sources.jsonl transaction: re-read the ledger -> allocate
# source_ids -> append rows -> anchor hashes.  Two concurrent ``fetch_urls``
# callers used to read the same ledger, both allocate ``s1`` for different URLs
# and then truncate-rewrite the whole file, so one caller's rows vanished while
# ``s1.txt`` was overwritten: the returned hashes no longer matched the disk
# snapshot and the evidence chain was silently corrupted.
_SOURCES_LOCK = threading.Lock()
_SOURCES_LOCK_TIMEOUT = 10.0


@contextlib.contextmanager
def _sources_lock(run_dir: Path):
    """Process-wide lock plus a cross-process advisory lock file.

    ``threading.Lock`` alone cannot stop another *process* from rewriting the
    same ledger, so also create ``run_dir/.sources.lock`` with
    ``O_CREAT|O_EXCL`` and retry until the configured timeout.  If the file lock
    cannot be taken (stale lock left by a crashed writer, permission problem),
    warn and continue with the in-process lock only: a degraded anchor must not
    lose the fetch.
    """
    lock_path = run_dir / ".sources.lock"
    with _SOURCES_LOCK:
        fd: int | None = None
        deadline = time.monotonic() + _SOURCES_LOCK_TIMEOUT
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    print(
                        f"[fetch] warning: {lock_path} still held after "
                        f"{_SOURCES_LOCK_TIMEOUT:.0f}s; falling back to the "
                        "in-process lock only",
                        file=sys.stderr,
                    )
                    break
                time.sleep(0.02)
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)
                try:
                    lock_path.unlink()
                except OSError:
                    pass


def fetch_urls(run_dir: str | Path, urls_data: Any, config: dict,
               max_parallel: int = 4, per_domain: int = 2,
               retries: int = 1, agent_command: str | None = None,
               reuse: bool = True) -> list[dict[str, Any]]:
    """Fetch URLs and append the results to ``sources.jsonl``.

    ``source_id`` is stable across calls: existing rows are kept and new ids
    continue after the highest existing ``s{number}``.  An already-fetched URL
    is reused instead of re-fetched (``reuse=False`` disables that), so a second
    fetch never silently re-points ``s1`` at a different URL.  The returned list
    covers every URL in this call, reused rows included.

    ``retries`` only applies to transient failures (5xx, network, agent) and is
    capped at :data:`RETRY_MAX`; 4xx responses are never retried (408/429
    excepted) and the backoff between attempts is exponential.  The per-domain
    concurrency limit is keyed on the normalized domain from
    :func:`_normalize_domain`, not on the raw ``netloc``.

    The whole ledger transaction runs under :func:`_sources_lock`; see
    :func:`_fetch_urls_locked` for why the fetch itself must be inside it.
    """
    run_dir = Path(run_dir)
    rows = _normalize_urls(urls_data)
    if not rows:
        raise SystemExit("no URLs to fetch")
    snapshots = run_dir / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    if agent_command:
        config.setdefault("fetch", {})["agent_command"] = agent_command

    with _sources_lock(run_dir):
        return _fetch_urls_locked(
            run_dir, rows, config, snapshots,
            max_parallel=max_parallel, per_domain=per_domain,
            retries=retries, reuse=reuse,
        )


def _fetch_urls_locked(run_dir: Path, rows: list[dict[str, str]], config: dict,
                       snapshots: Path, *, max_parallel: int, per_domain: int,
                       retries: int, reuse: bool) -> list[dict[str, Any]]:
    """Body of :func:`fetch_urls`, called while the sources lock is held.

    The fetch itself happens inside the lock on purpose: source_ids are assigned
    before the work and only unique if no other caller re-reads and rewrites the
    ledger in between.  A second ``fetch_urls`` therefore waits, then re-reads
    the ledger and reuses or continues numbering instead of racing on
    ``sources.jsonl`` and ``snapshots/sN.*``.
    """
    sources_path = run_dir / "sources.jsonl"
    existing = [dict(row) for row in util.read_jsonl(sources_path)]
    next_number = max(
        (number for number in (_source_number(row.get("source_id")) for row in existing)
         if number is not None),
        default=0,
    ) + 1

    # Assign ids up front so reused and freshly fetched rows stay stable, even
    # with parallel workers.
    reused: dict[int, dict[str, Any]] = {}
    used_ids: set[str] = set()
    new_ids: set[str] = set()
    pending: list[tuple[int, str, dict[str, str]]] = []
    for position, row in enumerate(rows):
        match = _reusable_source(existing, row["url"], run_dir) if reuse else None
        if match is not None and str(match.get("source_id")) not in used_ids:
            used_ids.add(str(match.get("source_id")))
            reused[position] = _default_provenance(match)
            continue
        source_id = f"s{next_number}"
        next_number += 1
        new_ids.add(source_id)
        pending.append((position, source_id, row))

    # Per-domain concurrency limit keyed on the normalized domain (lower-case,
    # no ``www.``, no port): varying the spelling of one host used to buy extra
    # parallel slots, and a port-only difference was a different "domain".
    domain_locks: dict[str, threading.Semaphore] = {}
    domain_locks_guard = threading.Lock()

    def _domain_lock(domain: str) -> threading.Semaphore:
        with domain_locks_guard:
            lock = domain_locks.get(domain)
            if lock is None:
                lock = threading.Semaphore(max(1, int(per_domain)))
                domain_locks[domain] = lock
            return lock

    # At most two retries: transient failures only, exponential backoff, and the
    # whole retry loop shares the same per-URL wall-clock budget as the stages.
    retry_limit = max(0, min(int(retries), RETRY_MAX))
    budget = _budget_seconds(config)

    def work(source_id: str, row: dict[str, str]) -> dict[str, Any]:
        domain = _domain_key(row["url"])
        with _domain_lock(domain):
            started = time.monotonic()
            retry_index = 0
            last: dict[str, Any] = {}
            while True:
                last = fetch_one(
                    row["url"], snapshots, source_id, config, row.get("title") or None
                )
                if last.get("snapshot_path"):
                    return last
                if retry_index >= retry_limit or not _should_retry(last):
                    return last
                delay = _retry_delay(retry_index)
                if time.monotonic() - started + delay >= budget:
                    return last
                retry_index += 1
                _sleep(delay)

    by_position: dict[int, dict[str, Any]] = dict(reused)
    if pending:
        workers = max(1, min(int(max_parallel), len(pending)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(work, source_id, row): position
                for position, source_id, row in pending
            }
            for future in concurrent.futures.as_completed(futures):
                by_position[futures[future]] = future.result()

    results = [by_position[position] for position in range(len(rows))]
    results.sort(key=lambda row: _source_number(row.get("source_id")) or 0)

    # Content-level dedup: same snapshot hash means the same source artifact.
    # Seed with reused rows so a newly fetched duplicate still points at them,
    # but never rewrite the notes of an already-recorded source.
    seen_hashes: dict[str, str] = {}
    for row in results:
        content_hash = str(row.get("content_hash") or "")
        if row.get("snapshot_path") and content_hash:
            seen_hashes.setdefault(content_hash, str(row.get("source_id")))
    for row in results:
        source_id = str(row.get("source_id"))
        content_hash = str(row.get("content_hash") or "")
        if source_id not in new_ids or not row.get("snapshot_path"):
            continue
        first_seen = seen_hashes.get(content_hash)
        if content_hash and first_seen and first_seen != source_id:
            note = f"duplicate of {first_seen}"
            row["notes"] = f"{row['notes']}; {note}" if row.get("notes") else note

    new_rows = [by_position[position] for position, _sid, _row in pending]
    new_rows.sort(key=lambda row: _source_number(row.get("source_id")) or 0)
    util.write_jsonl(sources_path, existing + new_rows)
    _anchor_sources(run_dir, sources_path, existing + new_rows)
    return results


RAW_HTML_NOTE = (
    "raw_html_sha256 is recorded for audit only; raw html 不参与证据判定 "
    "(it never supports or rejects a claim, content_hash still covers the "
    "decoded snapshot)"
)


def _anchor_sources(run_dir: Path, sources_path: Path,
                    rows: list[dict[str, Any]]) -> None:
    """Record the snapshot hash root in the run manifest.

    ``sources.jsonl`` and ``snapshots/`` live in the same writable folder, so a
    hash recorded only in sources.jsonl can be rewritten by anyone editing the
    ledger.  Anchoring the hashes in the manifest gives verification a second
    copy: if the two disagree, the ledger was edited after the fetch.

    The raw-HTML hashes are anchored under a separate ``raw_html_hashes`` key
    plus an explicit note: the raw body is audit material, not evidence, so it
    must never be confused with the ``snapshot_hashes`` that verification uses.
    """
    try:
        anchored = {}
        raw_html = {}
        for row in rows:
            source_id = str(row.get("source_id") or "")
            content_hash = str(row.get("content_hash") or "")
            if source_id and content_hash and row.get("snapshot_path"):
                anchored[source_id] = content_hash
            raw_html_hash = str(row.get("raw_html_sha256") or "")
            if source_id and raw_html_hash and row.get("snapshot_path"):
                raw_html[source_id] = raw_html_hash
        workspace.update_manifest(
            run_dir,
            snapshot_hashes=anchored,
            sources_sha256=util.sha256_bytes(sources_path.read_bytes()),
            raw_html_hashes=raw_html,
            raw_html_note=RAW_HTML_NOTE,
        )
    except Exception as exc:  # noqa: BLE001 - anchoring must never break fetching
        print(f"[fetch] warning: could not anchor snapshot hashes: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch URLs and save snapshots.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--urls", default=None, help="JSON file with a URL list.")
    parser.add_argument("--url", action="append", default=[], help="URL to fetch; can repeat.")
    parser.add_argument("--max-parallel", "--workers", dest="max_parallel", type=int, default=4)
    parser.add_argument("--per-domain", type=int, default=2)
    parser.add_argument("--retries", type=int, default=1,
                        help="Retries for transient failures (5xx/network); "
                             "capped at 2. 4xx is never retried except 408/429.")
    parser.add_argument("--agent-command", default=None,
                        help="Optional agent command; used first in agent mode and as a "
                             "fallback when local fetch fails in local mode. Prompt on stdin.")
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--no-reuse", action="store_true",
                        help="Re-fetch URLs that already have a snapshot in this run.")
    args = parser.parse_args(argv)

    import config as config_mod
    cfg = config_mod.resolve()
    if args.timeout:
        cfg.setdefault("fetch", {})["timeout_seconds"] = args.timeout
    run_dir = workspace.find_run(args.run)
    if args.urls:
        data = util.read_json(Path(args.urls), default=[])
    else:
        data = [{"url": url} for url in args.url]
    results = fetch_urls(
        run_dir, data, cfg,
        max_parallel=args.max_parallel,
        per_domain=args.per_domain,
        retries=args.retries,
        agent_command=args.agent_command,
        reuse=not args.no_reuse,
    )
    ok = sum(1 for row in results if row.get("snapshot_path"))
    print(json.dumps({
        "run": str(run_dir),
        "requested": len(results),
        "ok": ok,
        "failed": len(results) - ok,
        "sources": str(run_dir / "sources.jsonl"),
    }, ensure_ascii=False, indent=2))
    # Partial failure must not look like success: use the same contract as
    # ``run.py fetch`` (rc=0 only when every source landed), because a missing
    # source silently turns into not_found claims later.
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
