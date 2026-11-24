"""Deterministic fetch and snapshot.

Order:
1. Scrapling CLI (`extract get`, then `extract fetch`) if available.
2. agent before urllib when `mode` is `agent` or `auto` and an agent command
   is configured.
3. urllib fallback.
4. agent fallback in `mode=local` (the default host), when configured and the
   local paths failed -- this is the documented README fallback behaviour.

No agent turns by default. Every fetched source gets a snapshot and a sha256
hash. The result row records where its facts came from: ``status_source`` is
``"http"`` only for a real urllib response and ``"unknown"`` for Scrapling /
agent paths, and ``final_url_source`` is ``"http"`` only when a real redirect
target was observed.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import html as html_lib
import ipaddress
import json
import re
import shlex
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402
import workspace  # noqa: E402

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
    "application/json",
    "application/xhtml+xml",
    "text/xml",
})

# Read cap for urllib bodies.  Large binaries/pages must not be pulled into
# memory in full; the snapshot records that it was truncated.
DEFAULT_MAX_BYTES = 5_000_000

# A short page whose title/first line looks like one of these is treated as an
# error page, not as evidence.  The body-length guard (< 300 visible chars) and
# the explicit marker list keep this detection deliberately conservative: it is
# better to miss a disguised error page than to kill a real short source.
_ERROR_STATUS_LINE_RE = re.compile(r"^(?:404|403|500|502|503)\b")
_ERROR_PAGE_MARKERS = (
    "页面不存在",
    "Not Found",
    "Forbidden",
    "访问被拒绝",
    "Just a moment",
    "Enable JavaScript",
)
_ERROR_PAGE_MAX_CHARS = 300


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


def _looks_like_error_page(text: str | None, title: str | None = None) -> bool:
    """Conservatively detect an HTTP error page stored as if it were content.

    Both conditions must hold: the visible text is short (< 300 non-space
    characters) *and* the title or first non-empty line starts with an error
    status code or contains an explicit error marker.  A real 1,000-word
    article that happens to mention "404" is never matched, and a legitimate
    short page such as "Latest news" is not matched either.
    """
    body = str(text or "")
    if len(re.sub(r"\s+", "", body)) >= _ERROR_PAGE_MAX_CHARS:
        return False
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    first_line = lines[0] if lines else ""
    for candidate in (str(title or "").strip(), first_line):
        if not candidate:
            continue
        if _ERROR_STATUS_LINE_RE.match(candidate):
            return True
        lowered = candidate.lower()
        if any(marker.lower() in lowered for marker in _ERROR_PAGE_MARKERS):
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


def _opener(use_proxy: bool = False) -> urllib.request.OpenerDirector:
    """Build the urllib opener used for evidence fetches.

    Proxies are bypassed by default: ``ProxyHandler({})`` installs no proxy
    routes, so a system/registry proxy can never rewrite a local or intranet
    fetch (the old ``urlopen`` path did exactly that).  Set
    ``fetch.use_proxy=true`` to opt back into the system proxy configuration.
    """
    if use_proxy:
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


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
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=outer_timeout,
        )
        if proc.returncode == 0 and md_path.exists() and md_path.stat().st_size > 0:
            return {
                "snapshot": md_path, "method": "scrapling:get", "error": "",
                "status": None, "status_source": "unknown",
                "content_type": None, "final_url": url,
                "final_url_source": "assumed", "metadata": {}, "notes": None,
            }
        first_error = _process_error(proc)
    except Exception as exc:  # noqa: BLE001
        first_error = f"{type(exc).__name__}: {exc}"

    html_path = out_dir / f"{source_id}.html"
    cmd = [
        exe, "extract", "fetch", url, str(html_path), "--solve-cloudflare",
        "--network-idle", "--timeout", str(timeout * 1000),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=outer_timeout,
        )
        if proc.returncode == 0 and html_path.exists() and html_path.stat().st_size > 0:
            html = html_path.read_text(encoding="utf-8", errors="replace")
            text, _title = _html_to_text(html)
            txt_path = out_dir / f"{source_id}.txt"
            txt_path.write_text(text, encoding="utf-8")
            return {
                "snapshot": txt_path, "method": "scrapling:fetch", "error": "",
                "status": None, "status_source": "unknown",
                "content_type": None, "final_url": url,
                "final_url_source": "assumed",
                "metadata": _extract_metadata(html), "notes": None,
            }
        return {
            "snapshot": None, "method": "scrapling:fetch",
            "error": _process_error(proc), "status": None,
            "status_source": "unknown", "content_type": None,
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
                  use_proxy: bool = False,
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
        with _opener(use_proxy).open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            content_type = response.headers.get("Content-Type", "") or ""
            final_url = response.geturl() or url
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

            charset = "utf-8"
            match = re.search(r"charset=([\w-]+)", content_type, re.I)
            if match:
                charset = match.group(1)
            else:
                meta = re.search(rb"charset=[\"']?([\w-]+)", raw[:4096], re.I)
                if meta:
                    charset = meta.group(1).decode("ascii", "ignore")
            try:
                html = raw.decode(charset, errors="replace")
            except LookupError:
                html = raw.decode("utf-8", errors="replace")

            html_path = out_dir / f"{source_id}.html"
            html_path.write_bytes(raw)
            text, _title = _html_to_text(html)
            txt_path = out_dir / f"{source_id}.txt"
            txt_path.write_text(text, encoding="utf-8")
            outcome.update(snapshot=txt_path, metadata=_extract_metadata(html))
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
    command = shlex.split(raw_command) if isinstance(raw_command, str) else list(raw_command)
    if not command:
        return None, "agent", "empty agent_command"
    prompt = (
        "Fetch ONLY this URL and return its main text as Markdown. "
        "Do not summarize, do not invent, do not add a preamble. "
        "If you cannot access it, return exactly: ERROR: <reason>\n\n"
        f"URL: {url}\n"
    )
    try:
        proc = subprocess.run(
            command, input=prompt, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return None, "agent", f"{type(exc).__name__}: {exc}"
    text = (proc.stdout or "").strip()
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


def fetch_one(url: str, out_dir: Path, source_id: str, config: dict,
              title_override: str | None = None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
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

    allowed, reason = validate_url(
        url, allow_private=allow_private, use_proxy=use_proxy
    )
    if not allowed:
        return _failure_row(url, source_id, f"blocked URL: {reason}", final_url=url)

    outcome: dict[str, Any] = {}
    attempt_errors: list[str] = []

    def attempt(candidate: dict[str, Any]) -> bool:
        nonlocal outcome
        outcome = candidate
        snapshot = candidate.get("snapshot")
        if snapshot is not None and Path(snapshot).is_file():
            return True
        if candidate.get("error"):
            attempt_errors.append(str(candidate["error"]))
        return False

    if mode == "agent" and agent_command:
        attempt(_agent_outcome(url, out_dir, source_id, config, timeout))

    if outcome.get("snapshot") is None and tool in ("auto", "scrapling") and exe:
        attempt(_run_scrapling(exe, url, out_dir, source_id, timeout))

    if outcome.get("snapshot") is None and mode in ("auto", "agent") and agent_command:
        attempt(_agent_outcome(url, out_dir, source_id, config, timeout))

    if outcome.get("snapshot") is None:
        outcome = _urllib_fetch(
            url, out_dir, source_id, timeout,
            use_proxy=use_proxy, max_bytes=max_bytes,
        )
        if outcome.get("error"):
            attempt_errors.append(str(outcome["error"]))

    # README contract: --agent-command is "the fallback when local fetch
    # fails", so it must also run in the default local mode (after local paths).
    if outcome.get("snapshot") is None and mode == "local" and agent_command:
        attempt(_agent_outcome(url, out_dir, source_id, config, timeout))

    snapshot = outcome.get("snapshot")
    if snapshot is not None and Path(snapshot).is_file():
        snapshot = Path(snapshot)
        raw_bytes = snapshot.read_bytes()
        text = snapshot.read_text(encoding="utf-8", errors="replace")
        if snapshot.suffix == ".html":
            visible_text, title = _html_to_text(text)
            guess_text = visible_text or text
        else:
            visible_text, title = text, ""
            guess_text = text
        if title_override:
            title = str(title_override).strip()
        elif not title:
            title = _guess_title(guess_text, url)

        metadata = dict(outcome.get("metadata") or {})
        # The Scrapling `extract fetch` branch leaves sN.html on disk; read it
        # when the CLI result could not carry metadata itself.
        if not metadata.get("published_at") or not metadata.get("publisher"):
            html_sibling = out_dir / f"{source_id}.html"
            if html_sibling.is_file():
                from_html = _extract_metadata(
                    html_sibling.read_text(encoding="utf-8", errors="replace")
                )
                for key in ("published_at", "publisher"):
                    if not metadata.get(key) and from_html.get(key):
                        metadata[key] = from_html[key]

        status = outcome.get("status")
        status_source = outcome.get("status_source") or (
            "http" if status is not None else "unknown"
        )
        final_url = outcome.get("final_url") or url
        final_url_source = outcome.get("final_url_source") or "assumed"
        content_type = outcome.get("content_type") or ""

        if _looks_like_error_page(visible_text, title):
            _reject_snapshot(out_dir, source_id, snapshot)
            notes = f"error page detected: {_first_line(visible_text) or 'unknown'}"
            # Never present an error page as a 200 source.  Keep a real HTTP
            # status when one exists (urllib); otherwise report the canonical 404.
            reject_status = status
            if status_source != "http" or not isinstance(status, int):
                reject_status = 404
            return _failure_row(
                url, source_id, notes, status=reject_status,
                status_source=status_source, method=outcome.get("method") or "",
                final_url=final_url, final_url_source=final_url_source,
                content_type=content_type, size_bytes=len(raw_bytes),
            )

        notes_parts = [error for error in attempt_errors if error]
        if outcome.get("notes"):
            notes_parts.append(str(outcome["notes"]))
        return {
            "source_id": source_id,
            "url": url,
            "final_url": final_url,
            "final_url_source": final_url_source,
            "fetched_at": util.now_iso(),
            "status": status,
            "status_source": status_source,
            "content_hash": util.sha256_bytes(raw_bytes),
            "snapshot_path": snapshot.relative_to(out_dir.parent).as_posix(),
            "title": title or None,
            "publisher": metadata.get("publisher"),
            "published_at": metadata.get("published_at"),
            "method": outcome.get("method") or "",
            "content_type": content_type or None,
            "bytes": len(raw_bytes),
            "notes": "; ".join(notes_parts) or None,
        }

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
    """
    run_dir = Path(run_dir)
    rows = _normalize_urls(urls_data)
    if not rows:
        raise SystemExit("no URLs to fetch")
    snapshots = run_dir / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    if agent_command:
        config.setdefault("fetch", {})["agent_command"] = agent_command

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

    domain_locks = collections.defaultdict(
        lambda: threading.Semaphore(max(1, int(per_domain)))
    )

    def work(source_id: str, row: dict[str, str]) -> dict[str, Any]:
        domain = urllib.parse.urlparse(row["url"]).netloc
        with domain_locks[domain]:
            last: dict[str, Any] = {}
            for _ in range(max(0, int(retries)) + 1):
                last = fetch_one(
                    row["url"], snapshots, source_id, config, row.get("title") or None
                )
                if last.get("snapshot_path"):
                    return last
            return last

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


def _anchor_sources(run_dir: Path, sources_path: Path,
                    rows: list[dict[str, Any]]) -> None:
    """Record the snapshot hash root in the run manifest.

    ``sources.jsonl`` and ``snapshots/`` live in the same writable folder, so a
    hash recorded only in sources.jsonl can be rewritten by anyone editing the
    ledger.  Anchoring the hashes in the manifest gives verification a second
    copy: if the two disagree, the ledger was edited after the fetch.
    """
    try:
        anchored = {}
        for row in rows:
            source_id = str(row.get("source_id") or "")
            content_hash = str(row.get("content_hash") or "")
            if source_id and content_hash and row.get("snapshot_path"):
                anchored[source_id] = content_hash
        workspace.update_manifest(
            run_dir,
            snapshot_hashes=anchored,
            sources_sha256=util.sha256_bytes(sources_path.read_bytes()),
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
    parser.add_argument("--retries", type=int, default=1)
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
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
