"""Shared helpers for VeriResearch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def slugify(text: str, max_len: int = 48) -> str:
    text = unicodedata.normalize("NFKC", text or "").strip().lower()
    text = re.sub(r"[^\w一-鿿]+", "-", text, flags=re.UNICODE)
    text = re.sub(r"-+", "-", text).strip("-")
    return (text[:max_len].strip("-") or "run")


def ensure_utf8_stdio() -> None:
    """Make stdout/stderr never crash on a non-UTF-8 console (Windows cp1252).

    The CLI prints Chinese status lines; on an en-US Windows runner (or a
    redirected pipe with the ANSI code page) ``print`` raised
    ``UnicodeEncodeError`` and killed ``doctor``/tests.  ``errors="replace"``
    keeps the command usable and only degrades the glyphs.
    """
    for stream in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write a file atomically (temp file in the same directory + os.replace).

    A crash or a concurrent reader never sees a half-written ledger; the old
    ``path.write_text`` could truncate ``sources.jsonl`` / ``claims.jsonl``
    mid-write and silently corrupt the evidence pack.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, str(text).encode("utf-8"))


def write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    # utf-8-sig: Windows editors (and PowerShell) like to write a BOM.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    lines = [json.dumps(row, ensure_ascii=False) + "\n" for row in rows]
    atomic_write_text(path, "".join(lines))


def read_jsonl(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("　", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n+", "\n", text)
    return text.strip()


def compact_text(text: str) -> str:
    """Normalize for quote matching.

    Remove whitespace, unify quotes, and strip common Markdown/HTML formatting
    so a quote copied from rendered text still matches the raw snapshot.
    """
    text = normalize_text(text)
    text = text.replace("“", '"').replace("”", '"')
    text = text.replace("‘", "'").replace("’", "'")
    # [label](url) -> label
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # <tag> -> ""
    text = re.sub(r"<[^>]+>", "", text)
    # **bold** / *italic* / `code` -> plain
    text = text.replace("**", "").replace("__", "").replace("`", "").replace("*", "")
    text = re.sub(r"\s+", "", text)
    return text


# Fuzzy-match guard (2026-11 audit P2).  ``quote_ratio`` must not be a DoS
# vector: the old fallback slid a window ONE character at a time over the whole
# snapshot, so a 1.3 MB snapshot with a 10-character quote cost 6-15 s
# (measured 13.0 s on this machine).  Exact substring matching (``q in t``) stays
# first and unbounded-free; only the fuzzy fallback is bounded.  The bound is a
# deterministic candidate count (no clock), so the same input always yields the
# same ratio on every machine.
_LARGE_SNAPSHOT_CHARS = 100_000  # above this, never scan every position
_MAX_FUZZY_WINDOWS = 2000        # SequenceMatcher calls in the fuzzy fallback
_MAX_FUZZY_WORK_CHARS = 2_000_000  # window chars compared in one fuzzy call
_MAX_FUZZY_WINDOW_CHARS = 50_000  # quote longer than this: score the whole text once
_ANCHOR_GRAM_CHARS = 6           # a run this long is likely verbatim even in a rewrite
_ANCHOR_HITS_PER_GRAM = 8        # cap ``str.find`` hits per anchor gram


def _fuzzy_ratio_bounded(q: str, t: str) -> float:
    """Best SequenceMatcher ratio over a bounded candidate set.

    Exact substring matching has already failed, so the quote is a near-match or
    absent.  Candidates are (1) anchor-aligned windows: an exact 6-char run from
    the quote is located in the snapshot and the window is aligned to that run
    (this is what finds a near-verbatim quote inside a huge page) and (2) a
    uniform deterministic sample of the remaining positions.  The count is
    capped, so the cost no longer grows linearly with snapshot size.
    """
    window = len(q)
    last = len(t) - window
    if last < 0:
        return SequenceMatcher(None, q, t).ratio()
    # Budget by characters compared, not only by window count: a 40 k-char quote
    # would otherwise still allow 2000 expensive SequenceMatcher calls.
    limit = max(4, min(_MAX_FUZZY_WINDOWS, _MAX_FUZZY_WORK_CHARS // max(1, window)))
    starts: list[int] = []
    seen: set[int] = set()

    def add(start: int) -> None:
        start = 0 if start < 0 else last if start > last else start
        if start not in seen:
            seen.add(start)
            starts.append(start)

    gram = min(_ANCHOR_GRAM_CHARS, window)
    if window > gram:
        # At most 8 evenly spread anchor grams; a single edited digit kills only
        # the grams that overlap it.
        offsets = sorted({index * (window - gram) // 7 for index in range(8)})
    else:
        offsets = [0]
    for offset in offsets:
        needle = q[offset : offset + gram]
        if not needle:
            continue
        pos = t.find(needle)
        hits = 0
        while pos != -1 and hits < _ANCHOR_HITS_PER_GRAM:
            add(pos - offset)
            hits += 1
            pos = t.find(needle, pos + 1)

    remaining = limit - len(starts)
    if remaining > 0:
        step = max(1, (last + 1) // remaining)
        for start in range(0, last + 1, step):
            if len(starts) >= limit:
                break
            add(start)

    best = 0.0
    for start in starts[:limit]:
        ratio = SequenceMatcher(None, q, t[start : start + window]).ratio()
        if ratio > best:
            best = ratio
            if best >= 0.995:
                break
    return best


def quote_ratio(quote: str, snapshot: str) -> float:
    """Return 0..1: how well the quote appears in the snapshot.

    Exact normalized substring => 1.0 (checked first and never degraded).
    Otherwise slide a window over the snapshot and take the best
    SequenceMatcher ratio. This is intentionally deterministic and
    dependency-free; an LLM verifier can add semantic checks later.
    """
    q = compact_text(quote)
    t = compact_text(snapshot)
    if not q or not t:
        return 0.0
    if q in t:
        return 1.0
    if len(q) > len(t):
        return SequenceMatcher(None, q, t).ratio()

    window = len(q)
    step = max(1, window // 12)
    windows = (len(t) - window) // step + 1
    # Before the guard, ``windows`` was proportional to the snapshot length for
    # short quotes (1.3 M windows => 13 s).  The bounded path keeps a quote-sized
    # score but evaluates a fixed number of candidates.
    if window > _MAX_FUZZY_WINDOW_CHARS:
        # A quote this long is not a citation window; scoring it window-by-window
        # cannot be bounded, so compare the whole text once (the old code did
        # many such comparisons, so this is strictly cheaper).
        return SequenceMatcher(None, q, t).ratio()
    if windows > _MAX_FUZZY_WINDOWS or len(t) > _LARGE_SNAPSHOT_CHARS:
        return round(_fuzzy_ratio_bounded(q, t), 4)

    best = 0.0
    for start in range(0, len(t) - window + 1, step):
        ratio = SequenceMatcher(None, q, t[start : start + window]).ratio()
        if ratio > best:
            best = ratio
            if best >= 0.995:
                break
    return round(best, 4)


# A number token: optional sign, digits with optional thousands separators and
# one decimal part.  Boundaries reject digits embedded in a longer number, so
# value=5 does not match "1500" and value=2024 does not match "12024".
_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z_.])[+-]?\d[\d,，]*(?:\.\d+)?(?![0-9A-Za-z_])")
_NUMERIC_VALUE_RE = re.compile(r"^[+-]?\d[\d,，]*(?:\.\d+)?\s*%?$")
_LEADING_NUMBER_RE = re.compile(r"^([+-]?\d[\d,，]*(?:\.\d+)?)\s*(.*)$")


def numeric_tokens(text: Any) -> list[str]:
    """Return number-looking tokens from text, preserving their written form.

    Chinese numerals (百分之三十 / 三成) are normalised first so that a claim
    written as 30% can match a source written as 百分之三十.
    """
    return _NUMBER_RE.findall(normalize_chinese_numbers(str(text or "")))


def canonical_number(token: Any) -> str | None:
    """Normalize 1,234 / 1234 / 1234.0 to one comparable decimal string."""
    raw = str(token or "").strip().replace(",", "").replace("，", "")
    raw = raw.removesuffix("%").strip()
    if not raw:
        return None
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) > 15:
        # Filenames / IDs / hashes produce absurd digit runs; Decimal would turn
        # them into exponents and create fake matches.  Treat them as non-numeric.
        return None
    try:
        return str(Decimal(raw).normalize())
    except (InvalidOperation, ValueError):
        return None


def missing_numbers(claim_text: Any, quote: Any) -> list[str]:
    """Numbers written in the claim text that do not appear in the quote.

    This is intentionally conservative: it catches claims that introduce a
    number the supporting quote never contains.  It does not try to prove the
    semantic direction of the claim (the independent LLM verifier does that).
    """
    claim_numbers = {canonical_number(token) for token in numeric_tokens(claim_text)}
    quote_numbers = {canonical_number(token) for token in numeric_tokens(quote)}
    missing = [value for value in claim_numbers if value is not None and value not in quote_numbers]
    return sorted(missing)


# ---------------------------------------------------------------------------
# Dates: normalise 2024年10月7日 / 2024-10-07 / October 7, 2024 / Oct. 7, 2024
# ---------------------------------------------------------------------------
_EN_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_ALT = "|".join(sorted(_EN_MONTHS, key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_CN_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})\s*年\s*(\d{1,2})\s*月(?:\s*(\d{1,2})\s*[日号])?"
)
_CN_YEAR_RE = re.compile(r"(?<!\d)(\d{4})\s*年(?!\s*\d{1,2}\s*月)")
_EN_MONTH_FIRST_RE = re.compile(
    rf"(?i)\b({_MONTH_ALT})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s*(\d{{4}})\b"
)
_EN_DAY_FIRST_RE = re.compile(
    rf"(?i)\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_ALT})[a-z]*\.?\s+(\d{{4}})\b"
)


def extract_dates(text: Any) -> list[tuple[int, int | None, int | None]]:
    """Return ``(year, month, day)`` triples found in text (month/day optional).

    Handles Chinese (``2024年10月7日`` / ``2024年``), ISO (``2024-10-07``) and
    English (``October 7, 2024`` / ``Oct. 7, 2024`` / ``7 Oct 2024``) forms so a
    cross-language claim/quote pair can be compared deterministically.
    """
    raw = str(text or "")
    found: set[tuple[int, int | None, int | None]] = set()
    for match in _ISO_DATE_RE.finditer(raw):
        found.add((int(match.group(1)), int(match.group(2)), int(match.group(3))))
    for match in _CN_DATE_RE.finditer(raw):
        month = int(match.group(2))
        day = int(match.group(3)) if match.group(3) else None
        found.add((int(match.group(1)), month, day))
    for match in _CN_YEAR_RE.finditer(raw):
        found.add((int(match.group(1)), None, None))
    for match in _EN_MONTH_FIRST_RE.finditer(raw):
        found.add((int(match.group(3)), _EN_MONTHS[match.group(1).lower()],
                   int(match.group(2))))
    for match in _EN_DAY_FIRST_RE.finditer(raw):
        found.add((int(match.group(3)), _EN_MONTHS[match.group(2).lower()],
                   int(match.group(1))))
    return sorted(found, key=lambda item: (item[0], item[1] or 0, item[2] or 0))


_VERSION_REF_RE = re.compile(
    r"(?i)(?:python|pep|版本|version|释出|发布版)\s*[=:]?\s*v?(\d+\.\d+)"
)


def version_references(text: Any) -> set[str]:
    """Canonical version numbers a text refers to (``Python 3.13``, ``PEP 745``).

    A version token identifies *which product/row* a sentence talks about; it is
    not a measurement the quote must repeat.  Counting it as a missing number
    downgraded correct date/feature claims whose quote simply did not repeat the
    version string.
    """
    values: set[str] = set()
    for match in _VERSION_REF_RE.finditer(str(text or "")):
        canonical = canonical_number(match.group(1))
        if canonical:
            values.add(canonical)
    return values


def date_matches(claim_dates: list[tuple[int, int | None, int | None]],
                 quote_dates: list[tuple[int, int | None, int | None]]) -> bool:
    """True when some claim date is compatible with some quote date.

    A missing month/day on either side is a wildcard (``2024年`` matches a full
    ``2024-10-07``), but a present component must be equal on both sides.
    """
    for claim_year, claim_month, claim_day in claim_dates:
        for quote_year, quote_month, quote_day in quote_dates:
            if claim_year != quote_year:
                continue
            if claim_month is not None and quote_month is not None and claim_month != quote_month:
                continue
            if claim_day is not None and quote_day is not None and claim_day != quote_day:
                continue
            return True
    return False


def date_components(dates: list[tuple[int, int | None, int | None]]) -> set[int]:
    """Flat set of year/month/day numbers mentioned by these dates."""
    values: set[int] = set()
    for year, month, day in dates:
        values.add(year)
        if month is not None:
            values.add(month)
        if day is not None:
            values.add(day)
    return values


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "贰": 2, "三": 3, "叁": 3,
    "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7,
    "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000,
             "万": 10000, "亿": 100000000}
_CN_DIGIT_CHARS = "零〇一二两三四五六七八九"
_CN_NUMERAL_CLASS = "零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟"
# 百分之X% / 十二点五 / 三千五百万 …   The decimal part is optional and kept
# inside the match so 百分之十二点五 becomes 12.5% instead of 12% + 点五.
_CN_NUMERAL_RE = re.compile(
    "(百分之[" + _CN_NUMERAL_CLASS + r"]+(?:点[" + _CN_DIGIT_CHARS + r"]+)?)"
    "|([" + _CN_NUMERAL_CLASS + r"]{2,}(?:点[" + _CN_DIGIT_CHARS + r"]+)?)"
    "|([" + _CN_DIGIT_CHARS + r"]+(?:点[" + _CN_DIGIT_CHARS + r"]+)?)成"
)
_CN_WORD_STOP = ("统一", "一批", "一定", "一起", "一般", "一贯", "万一", "千万", "一般性",
                 "亿万", "一万亿")
# 万亿 is a real multiplier (1e12) but 亿 and 万 together without a digit are a
# word (亿万用户), never a numeral.
_CN_SUFFIXES = (("万亿", 1_0000_0000_0000), ("亿", 100_000_000), ("万", 10_000))


def _cn_int(text: str) -> int | None:
    """Convert 三十 / 一百二十 / 三千五百万 to an integer (best effort)."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if not all(char in _CN_DIGITS or char in _CN_UNITS for char in raw):
        return None
    total = 0
    section = 0
    number = 0
    for char in raw:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in ("万", "亿"):
            unit = _CN_UNITS[char]
            section = (section + number) * unit
            total += section
            section = 0
            number = 0
        else:
            unit = _CN_UNITS[char]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
    return total + section + number


def _cn_number_text(token: str) -> str | None:
    """Canonical ASCII form of one Chinese numeral, or None if it is not one.

    Returns a *string* so decimals survive (十二点五 -> "12.5") and multipliers
    are applied (三十万亿 -> "30000000000000").  A token made only of 万/亿
    (亿万/万亿) is a word, not a number, and is left untouched.
    """
    raw = str(token or "").strip()
    if not raw:
        return None
    if set(raw) <= {"万", "亿"}:
        return None
    if raw.startswith("百分之"):
        inner = _cn_number_text(raw[3:])
        return None if inner is None else f"{inner}%"
    for suffix, factor in _CN_SUFFIXES:
        if raw.endswith(suffix) and len(raw) > len(suffix):
            body = raw[: -len(suffix)]
            if body and set(body) <= {"万", "亿"}:
                return None
            if "点" in body:
                break
            value = _cn_int(body)
            if value is not None:
                return str(value * factor)
            break
    if "点" in raw:
        head, _, tail = raw.partition("点")
        base = _cn_int(head) if head else 0
        digits = "".join(str(_CN_DIGITS[c]) for c in tail if c in _CN_DIGITS)
        if base is None or not digits:
            return None
        return f"{base}.{digits}"
    value = _cn_int(raw)
    return None if value is None else str(value)


def chinese_numeral_to_int(text: str) -> int | None:
    """Convert 三十 / 一百二十 / 三千五百万 / 百分之十二点五 to an int."""
    converted = _cn_number_text(text)
    if converted is None:
        return None
    converted = converted.rstrip("%")
    try:
        return int(float(converted))
    except (TypeError, ValueError):
        return None


def normalize_chinese_numbers(text: str) -> str:
    """Rewrite 百分之三十 / 十二点五亿 style numerals into ASCII digits.

    Only converts forms that are unambiguously numerals, so ordinary words such
    as 统一 / 一批 / 一定 / 亿万用户 are left untouched.  The conversion must be
    value-preserving: 30万亿 stays 30万亿 (not 300), 百分之十二点五 becomes
    12.5% (not 12%).
    """
    def replace(match: re.Match) -> str:
        token = match.group(0)
        if any(stop in token for stop in _CN_WORD_STOP):
            return token
        if match.group(3):  # 三成 -> 30%, 二点五成 -> 25%
            converted = _cn_number_text(match.group(3))
            if converted is None or converted.endswith("%"):
                return token
            try:
                return f"{float(converted) * 10:g}%"
            except (TypeError, ValueError):
                return token
        converted = _cn_number_text(match.group(1) or match.group(2) or token)
        return converted if converted is not None else token

    return _CN_NUMERAL_RE.sub(replace, str(text or ""))


# Restrictive scope words narrow what a number actually measures.  If the source
# says 规模以上 but the claim says 总营收, the claim over-generalises.
SCOPE_SYNONYMS = {
    "规模以上": ("规模以上", "规上", "限额以上"),
    "重点平台": ("重点平台", "重点网络文学平台", "主要平台", "头部平台", "样本平台"),
    "上市公司": ("上市公司", "上市企业", "已上市"),
    "样本": ("样本", "抽样", "调查样本"),
    "一线城市": ("一线城市", "超大城市"),
    "县域": ("县域", "县级"),
    "农村": ("农村", "乡村"),
}
SCOPE_LABELS = {
    "规模以上": "规模以上（不含小微企业）",
    "重点平台": "仅重点/头部平台",
    "上市公司": "仅上市公司",
    "样本": "仅抽样样本",
    "一线城市": "仅一线城市",
    "县域": "仅县域",
    "农村": "仅农村",
}


def scope_markers(text: str) -> set[str]:
    """Return which restrictive scope groups a text explicitly narrows to."""
    lowered = str(text or "")
    found: set[str] = set()
    for group, synonyms in SCOPE_SYNONYMS.items():
        if any(synonym in lowered for synonym in synonyms):
            found.add(group)
    return found


def scope_mismatch(claim_text: str, quote: str) -> list[str]:
    """Report scope qualifiers that are missing from (or added by) the quote."""
    claim_scope = scope_markers(claim_text)
    quote_scope = scope_markers(quote)
    problems: list[str] = []
    for group in sorted(claim_scope - quote_scope):
        problems.append(f"claim narrows to {group}, quote does not")
    for group in sorted(quote_scope - claim_scope):
        problems.append(f"quote is narrower ({group}) than the claim")
    return problems


def value_in_text(value: Any, text: str) -> bool:
    """Check a claim value against text without substring false positives.

    Numeric values are compared as number tokens, so 5 does not match 1500,
    while 574.72 matches "574.72 亿元" and 1,234 matches 1234.  Non-numeric
    values keep the old substring behavior.
    """
    if value is None:
        return True
    raw = str(value).strip()
    if not raw:
        return True
    if _NUMERIC_VALUE_RE.match(raw):
        target = canonical_number(raw)
        if target is not None:
            return target in {canonical_number(token) for token in numeric_tokens(text)}
    # Values such as "5亿元" still compare their numeric part, not the whole
    # string, so 5 cannot match 1500.
    match = _LEADING_NUMBER_RE.match(raw)
    if match:
        target = canonical_number(match.group(1))
        if target is not None:
            return target in {canonical_number(token) for token in numeric_tokens(text)}
    # Non-numeric values (e.g. "前三", "A 股") use a direct substring check.
    return raw in text


# Accepted date formats.  The WHOLE (NFKC-normalised, stripped) string must
# match one of them.  Partial/prefix matching is how "2025年7月15日发布" used to
# become 2025-01-01, a full-width date 2025-01-01, and the invalid 2024-02-30
# 2024-02-01.  An explicit suffix such as 发布 is deliberately NOT stripped:
# guessing where the date ends is exactly what produced wrong months, and a
# wrong published_at silently changes the freshness verdict.  Returning None
# only leaves freshness "unchecked" (verify.py reports that in notes), which is
# the safer failure mode.
_DATE_FORMATS = (
    "%Y年%m月%d日", "%Y年%m月", "%Y年",
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d",
    "%Y-%m", "%Y/%m", "%Y.%m",
    "%Y%m%d",
)


def parse_date(text: str | None):
    """Parse a complete date string; a partial match returns None.

    NFKC first, so full-width dates (２０２５年７月１５日) parse as the date they
    really are instead of being truncated to 2025-01-01.  Invalid calendar dates
    (2024-02-30) return None rather than rolling over to another month.
    ISO timestamps (``util.now_iso()``) still parse via fromisoformat.
    """
    if not text:
        return None
    raw = unicodedata.normalize("NFKC", str(text)).strip()
    if not raw:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def month_diff(older, newer) -> int:
    if older is None or newer is None:
        return 0
    return (newer.year - older.year) * 12 + (newer.month - older.month)


# ---------------------------------------------------------------------------
# Direction / negation consistency
# ---------------------------------------------------------------------------
#
# Two closed, report-oriented word groups.  The deterministic check in verify.py
# only fires when *both* the claim and the quote state one unambiguous direction
# and those directions are opposite.  Unknown or mixed wording is "neutral" and
# produces no judgement; a semantic verifier can still look at it.
_UP_DIRECTION_TOKENS = (
    "创历史新高", "大幅增长", "快速增长", "显著增长", "同比增长", "环比增长",
    "增长", "上升", "上涨", "增加", "提升", "提高", "扩大", "翻倍", "盈利",
    "增至", "升至", "涨至", "达新高", "创新高", "新高", "跃升", "攀升",
    "突破", "回暖", "好转", "上行", "扭亏为盈", "由亏转盈",
    # 2026-11 audit (P1): direction words a report actually uses that were missing.
    "涨价", "提价", "上调", "走高", "回升", "反弹", "激增", "大增", "猛增",
    "暴涨", "飙涨", "涨幅扩大", "扩张", "净流入", "正增长",
    "亏损扩大", "亏损增加", "亏损加剧",
)
_DOWN_DIRECTION_TOKENS = (
    "同比下滑", "环比下滑", "同比下降", "环比下降", "大幅下滑", "大幅下降",
    "下降", "下滑", "减少", "降低", "收窄", "亏损", "下跌", "跌至", "降至",
    "跌到", "降到", "缩减", "负增长", "回落", "走低", "恶化", "腰斩",
    "转亏", "由盈转亏", "创新低", "新低", "跌破",
    # 2026-11 audit (P1): the mirror set of the words above.
    "降价", "下调", "下行", "缩水", "萎缩", "暴跌", "大跌", "骤降",
    "跌幅扩大", "净流出", "减亏", "亏损收窄", "亏损减少",
)
# Flat is its own direction: 零增长/持平 cannot support a "up"/"down" claim (and
# vice versa), but it is not a decline either.
_FLAT_DIRECTION_TOKENS = (
    "零增长", "基本持平", "同比持平", "环比持平", "持平", "横盘", "不变",
)
_DIRECTION_POLARITY: dict[str, str] = {
    token: "up" for token in _UP_DIRECTION_TOKENS
}
_DIRECTION_POLARITY.update({token: "down" for token in _DOWN_DIRECTION_TOKENS})
_DIRECTION_POLARITY.update({token: "flat" for token in _FLAT_DIRECTION_TOKENS})
_DIRECTION_VALUES = ("up", "down", "flat")
# Longest token first at every position, so 负增长/同比下滑 are not re-read as
# 增长/下滑 and 零增长 is not re-read as 增长.
_DIRECTION_RE = re.compile(
    "|".join(
        re.escape(token)
        for token in sorted(_DIRECTION_POLARITY, key=len, reverse=True)
    )
)
_NUMBER_SPAN_RE = re.compile(r"\d[\d,，]*(?:\.\d+)?")

# Markers that negate a following direction word inside the same clause.
_NEGATION_MARKERS = (
    "未能", "尚未", "没有", "没能", "无法", "不会", "不再", "并非",
    "未", "不", "无", "没",
)
# Longest marker first, so 没有 counts once (not as 没有 + 没) and 并非/未能 are
# matched as one expression.  Counting *expressions* (not markers inside
# markers) is what makes 并非没有增长 a double negation (up) while 并没有增长
# remains a single negation (down).
_NEGATION_RE = re.compile(
    "|".join(
        re.escape(marker)
        for marker in sorted(_NEGATION_MARKERS, key=len, reverse=True)
    )
)
# Phrases that contain a negation character but do not negate the direction.
# They are masked before scanning so 不仅增长/未来增长 stay "up".
_NON_NEGATION_PATTERNS = (
    "不仅", "不但", "不只", "不光", "不断", "不同", "不少", "不久",
    "不过", "不排除", "不停", "不止", "不论", "不乏", "未来", "未满",
    "未成年", "无论", "不管",
)
# Uncertainty markers: we cannot decide the direction, so no event is emitted.
_UNCERTAIN_MARKERS = ("未必", "不一定", "或许", "无法确定")
_CLAUSE_BOUNDARY_CHARS = "，,。；;、:：!?！？\n\r（）()"


def _prepare_direction_text(text: str) -> str:
    prepared = unicodedata.normalize("NFKC", text or "")
    for phrase in _NON_NEGATION_PATTERNS:
        prepared = prepared.replace(phrase, "\uff3f" * len(phrase))
    return prepared


# A negation word must be in the same clause, but a wide modifier can push it
# further left than the old 6-character window ("并没有出现明显的增长": 没有 is
# 8 chars before 增长 and was missed).  24 characters cover ordinary modifiers
# (并没有出现任何明显的 is 10) while the clause boundary still stops a negation
# from leaking in from the previous clause.
_DIRECTION_WINDOW_CHARS = 24


def _direction_window(prepared: str, start: int,
                      width: int = _DIRECTION_WINDOW_CHARS) -> str:
    """Text right before a direction token, cut at clause/direction boundaries.

    The window is capped at ``width`` characters, then cut at the previous
    clause boundary (a negation in another clause must not apply) and after the
    previous direction word (in "没有下滑而利润增长" the negation belongs to
    下滑, not to 增长).
    """
    begin = max(0, start - width)
    window = prepared[begin:start]
    boundary = -1
    for index, char in enumerate(window):
        if char in _CLAUSE_BOUNDARY_CHARS:
            boundary = index
    window = window[boundary + 1 :]
    last_direction_end = 0
    for match in _DIRECTION_RE.finditer(window):
        last_direction_end = match.end()
    return window[last_direction_end:]


def _negation_count(window: str) -> int:
    """Number of negation expressions in a window (double negation = 2)."""
    return len(_NEGATION_RE.findall(window))


def direction_events(text: str) -> list[dict[str, Any]]:
    """Extract direction mentions from text, with negation-aware polarity.

    Each event is ``{"token": ..., "direction": "up"|"down", "index": int}``.
    Negation expressions (不/未/没有/无/并非/未能 ...) in the same clause before
    the token flip the polarity, so "未能增长" is ``down`` and "并未下滑" is
    ``up``.  The window is wide enough for Chinese modifications
    ("并没有出现明显的增长" is ``down``).  An even number of negations flips
    twice, i.e. cancels: "并非没有增长" is ``up``.  Phrases such as
    不仅/不断/未来 are not treated as negations.  Events under an uncertainty
    marker (未必/或许) are dropped because the direction cannot be decided
    deterministically.
    """
    prepared = _prepare_direction_text(text)
    events: list[dict[str, Any]] = []
    for match in _DIRECTION_RE.finditer(prepared):
        token = match.group(0)
        window = _direction_window(prepared, match.start())
        if any(marker in window for marker in _UNCERTAIN_MARKERS):
            continue
        direction = _DIRECTION_POLARITY[token]
        negations = _negation_count(window)
        negated = negations % 2 == 1
        if negated:
            direction = "down" if direction == "up" else "up"
        events.append({
            "token": token,
            "direction": direction,
            "negated": negated,
            "index": match.start(),
        })
    return events


def direction_of(text: str) -> str:
    """Return "up", "down", "flat" or "neutral" for the direction stated in text.

    A text that mentions both directions (e.g. "营收增长、利润下降") collapses
    to "neutral": the whole-text conflict check must not fire on it.  Use
    :func:`direction_conflict` (which can look next to the claim's numbers) and
    :func:`direction_ambiguous` for the mixed case.
    """
    directions = {str(event["direction"]) for event in direction_events(text)}
    if len(directions) == 1:
        return directions.pop()
    return "neutral"


def _nearby_direction(claim_text: str, quote: str,
                      events: list[dict[str, Any]],
                      window: int = 80) -> str | None:
    """Direction word in the quote closest to one of the claim's numbers.

    Used only when the quote states more than one direction: "营收增长30%，
    净利润下降10%" next to the claim "净利润下降10%" must resolve to ``down``,
    not to "neutral -> supported".
    """
    claim_numbers = {
        canonical_number(token) for token in numeric_tokens(claim_text)
    } - {None}
    if not claim_numbers:
        return None
    spans: list[int] = []
    for match in _NUMBER_SPAN_RE.finditer(str(quote or "")):
        if canonical_number(match.group(0)) in claim_numbers:
            spans.append(match.start())
    if not spans:
        return None
    best: tuple[int, str] | None = None
    for event in events:
        direction = str(event["direction"])
        if direction not in _DIRECTION_VALUES:
            continue
        distance = min(abs(int(event["index"]) - start) for start in spans)
        if distance <= window and (best is None or distance < best[0]):
            best = (distance, direction)
    return best[1] if best else None


def direction_conflict(claim_text: str, quote: str) -> tuple[str, str] | None:
    """Return ``(claim_direction, quote_direction)`` when they deterministically conflict.

    Fires when both sides state a single direction and the directions differ
    ("增至" vs "降至", "零增长" vs "增长30%").  For a quote that mentions both
    directions, the word next to the claim's number decides; when that is still
    ambiguous no conflict is claimed (see :func:`direction_ambiguous`).
    """
    claim_direction = direction_of(claim_text)
    if claim_direction not in _DIRECTION_VALUES:
        return None
    events = direction_events(quote)
    quote_directions = {str(event["direction"]) for event in events} & set(_DIRECTION_VALUES)
    if not quote_directions:
        return None
    if len(quote_directions) == 1:
        quote_direction = quote_directions.pop()
        if quote_direction != claim_direction:
            return claim_direction, quote_direction
        return None
    near = _nearby_direction(claim_text, quote, events)
    if near is not None and near != claim_direction:
        return claim_direction, near
    return None


def direction_ambiguous(claim_text: str, quote: str) -> bool:
    """True when the quote states both directions and none can be pinned down.

    The claim states one direction; the quote mixes directions and the word next
    to the claim's number is either the same one or unknown.  Deterministic
    verification cannot confirm support from a mixed quote, so the caller must
    downgrade to ``partially_supported`` instead of returning "supported"
    (the pre-fix behaviour: any mixed quote disabled the direction check).
    """
    claim_direction = direction_of(claim_text)
    if claim_direction not in _DIRECTION_VALUES:
        return False
    events = direction_events(quote)
    quote_directions = {str(event["direction"]) for event in events} & set(_DIRECTION_VALUES)
    if len(quote_directions) < 2:
        return False
    return direction_conflict(claim_text, quote) is None


def direction_negation_mismatch(claim_text: str, quote: str) -> bool:
    """True when the claim's direction is negated but the quote states it plainly.

    The claim's polarity is still flipped ("未能增长" is down), but
    "did not grow" and "declined 30%" are not the same statement: the quote
    does not mirror the claim's negation, so deterministic support cannot be
    confirmed.  Only fired when both sides state the same, single direction
    (opposite directions are handled by :func:`direction_conflict`).
    """
    claim_direction = direction_of(claim_text)
    quote_direction = direction_of(quote)
    if claim_direction not in ("up", "down") or quote_direction != claim_direction:
        return False
    claim_events = direction_events(claim_text)
    quote_events = direction_events(quote)
    claim_negated = any(event["negated"] for event in claim_events)
    quote_negated = any(event["negated"] for event in quote_events)
    return claim_negated and not quote_negated


# ---------------------------------------------------------------------------
# Exact text overlap (character-set coverage, no fuzzy matching)
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_UNIT_WORDS = (
    "亿元|万元|亿美元|亿人|万人|万部|亿吨|亿|万|元|人|部|种|家|台|次|个|条|项|"
    "件|起|吨|倍|百分点|%|％|美元|港元|欧元"
)
_NUMBER_WITH_UNIT_RE = re.compile(
    r"[+-]?\d[\d,，]*(?:\.\d+)?\s*(?:" + _UNIT_WORDS + r")"
)
# Very common report words: they carry no "aboutness", so they are ignored when
# comparing claim and quote wording.  This keeps paraphrases safe: rewrites that
# keep the real nouns still overlap, while a wholesale subject swap does not.
_STOPWORD_PHRASES = (
    "截至", "截止", "年初", "年底", "年末", "年度", "当年", "本年", "目前",
    "已经", "预计", "同比", "环比", "左右", "大约", "超过", "达到", "实现",
    "进行", "显示", "表示", "报告", "数据", "其中", "以及", "因此", "但是",
    "而且", "并且", "或者", "如果", "因为", "所以", "可以", "可能", "我们",
    "我国", "中国", "全国", "公司", "集团", "企业", "有限", "股份", "控股",
    "市场", "行业", "首次", "新增", "累计", "合计", "共计", "相比", "相较",
    "同期",
)
_STOPWORD_CHARS = (
    "的了在是和与及为对等也就都而并其之以于从到将被把着过吗呢吧啊呀这那"
    "有为会可该又再更最很较同比约近逾余超达至占年来个种次元人万元亿"
    "一二三四五六七八九十百千零两"
)


def _strip_stopwords(text: str) -> str:
    for phrase in _STOPWORD_PHRASES:
        text = text.replace(phrase, " ")
    for char in _STOPWORD_CHARS:
        text = text.replace(char, " ")
    return text


def content_chars(text: str) -> set[str]:
    """CJK content characters of text: numbers, units, stopwords removed.

    This is the character set used by :func:`text_overlap`.  It is an exact set
    (no stemming, no fuzzy matching); punctuation, ASCII and very common report
    words are dropped because they say nothing about what the sentence is about.
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _NUMBER_WITH_UNIT_RE.sub(" ", normalized)
    normalized = _NUMBER_RE.sub(" ", normalized)
    normalized = _strip_stopwords(normalized)
    return set(_CJK_RE.findall(normalized))


def cjk_char_count(text: str) -> int:
    """Count CJK characters left after removing numbers and punctuation.

    Units are intentionally still counted: this is only the "does the claim
    carry enough real text to compare wording at all?" gate, not the overlap
    denominator.  "2024年公司净利润500亿元" counts as 8.
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _NUMBER_RE.sub(" ", normalized)
    return len(_CJK_RE.findall(normalized))


_WORD_CHAR_RE = re.compile(r"[0-9A-Za-z_\u3400-\u4dbf\u4e00-\u9fff]")


def meaningful_char_count(text: str) -> int:
    """Count non-numeric word characters (CJK or Latin) in text.

    Used by the "quote is too short to support a numeric claim" guard, so a
    long English quote is not mistaken for a 4-character Chinese one.
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _NUMBER_RE.sub(" ", normalized)
    return len(_WORD_CHAR_RE.findall(normalized))


def text_overlap(claim_text: str, quote: str) -> float:
    """Return 0..1: share of the claim's content characters present in the quote.

    Exact set intersection over :func:`content_chars`; no fuzzy matching.  It
    returns 1.0 (no penalty) when either side has no comparable CJK content,
    e.g. a Chinese claim quoting an English snapshot: cross-language pairs are
    not evidence of a different sentence, so they must not be downgraded.
    """
    claim_chars = content_chars(claim_text)
    quote_chars = content_chars(quote)
    if not claim_chars or not quote_chars:
        return 1.0
    return len(claim_chars & quote_chars) / len(claim_chars)


# ---------------------------------------------------------------------------
# Subprocess helpers (2026-11 audit P1)
# ---------------------------------------------------------------------------
#
# The platform default ``shlex.split`` treats backslashes as escapes, so on
# Windows an unquoted ``C:\Python311\python.exe`` becomes ``C:Python311python.exe``
# and the agent/verifier command silently stops working.  ``subprocess.run(
# timeout=...)`` only kills the direct child; a grandchild that inherits the
# pipes keeps the call blocked (scrapling starts a browser/Node process).

def split_command(command: str | list[str] | tuple[str, ...]) -> list[str]:
    """Split a configured command line, keeping Windows paths intact."""
    if isinstance(command, (list, tuple)):
        return [str(part) for part in command]
    text = str(command or "").strip()
    if not text:
        return []
    if os.name == "nt":
        # posix=False keeps backslashes and leaves quotes for us to strip.
        parts = shlex.split(text, posix=False)
        cleaned: list[str] = []
        for part in parts:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"'):
                part = part[1:-1]
            cleaned.append(part)
        return cleaned
    return shlex.split(text)


def kill_process_tree(process: subprocess.Popen) -> None:
    """Best-effort kill of a process and every child it started."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            try:
                process.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            process.kill()
        except OSError:
            pass


def run_capture(command: list[str], *, input_text: str | None = None,
                timeout: float = 60, cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run a command with a wall-clock timeout that also kills its children.

    Returns a ``CompletedProcess`` with UTF-8 decoded output.  Raises
    ``subprocess.TimeoutExpired`` after the whole process tree is killed, so a
    browser/Node grandchild holding the pipes cannot extend the wait.
    """
    creationflags = 0
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    process = subprocess.Popen(
        [str(part) for part in command],
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        creationflags=creationflags,
        **popen_kwargs,
    )
    try:
        stdout, stderr = process.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(process)
        # Drain/wait briefly so the killed tree releases the pipes.  This adds a
        # bounded tail (~the timeout below) to the wall clock of a timeout; it is
        # deliberately short because callers treat TimeoutExpired as fatal for
        # that fetch stage.
        try:
            process.communicate(timeout=3)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass
        raise
    return subprocess.CompletedProcess(
        args=[str(part) for part in command],
        returncode=int(process.returncode if process.returncode is not None else -1),
        stdout=stdout or "",
        stderr=stderr or "",
    )
