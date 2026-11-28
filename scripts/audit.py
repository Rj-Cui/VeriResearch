"""Audit an existing report: report -> claim ledger -> evidence pack.

This module is the report-verification entry point.  It answers the three
questions a publisher actually asks before signing off on a report:

1. which factual sentences have **no citation at all**?
2. which cited numbers are **not in the cited snapshot** (or are cited from the
   wrong source)?
3. where do sources disagree about the **same metric**?

The work is deterministic wherever possible: sentence splitting, reference
parsing, number anchors, and quote localization all run in code.  The quote is
*cut from the snapshot itself*, so "the writer hand-copied the quote wrong" is
impossible by construction.  Only semantic judgement (direction, negation,
scope) is left to the independent LLM verifier.

Usage::

    python scripts/audit.py --report report.md
    python scripts/audit.py --report report.md --run runs/<id>
    python scripts/audit.py --report report.md --urls urls.txt --no-fetch
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claims as claims_mod  # noqa: E402
import config as config_mod  # noqa: E402
import conflicts as conflicts_mod  # noqa: E402
import fetch as fetch_mod  # noqa: E402
import glossary  # noqa: E402
import storage  # noqa: E402
import util  # noqa: E402
import verify as verify_mod  # noqa: E402
import workspace  # noqa: E402

MAX_QUOTE_CHARS = 200
MAX_SPAN_CHARS = 320
MIN_OVERLAP_FOR_SUGGESTION = 0.55
# A quote needs at least this many CJK characters of context; otherwise a
# timestamp or a bare number could pass as "evidence".  Kept low on purpose:
# short but real sentences such as 2024年营收10亿元 must still qualify.
MIN_QUOTE_CONTEXT = 4
CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,、；;])")


class CannotAudit(Exception):
    """The audit cannot run at all: bad input, no sources, no snapshots.

    This maps to exit code 2 ("无法核查") and is deliberately different from
    exit code 1 ("audit ran, found problems").  Do not replace this with
    ``raise SystemExit("message")``: a string SystemExit is normalised to 1 by
    the CLI dispatcher and would make "nothing was checked" look like
    "everything was checked and some claims failed".
    """


TERMINATORS = "。！？!?；;…\n"
CLOSERS = "”’」』】〉\"'）)"

# --- English sentence splitting (P1) ---------------------------------------
# A bare "." cannot simply be added to TERMINATORS: it also appears in decimals
# (3.5), abbreviations (U.S. / Inc. / e.g.), domains (example.com) and URLs.
# Before this look-around existed, an English report was one single "sentence":
# only one claim survived and every other fact in it was silently dropped.
EN_ABBREVIATIONS = (
    "U.S.", "Inc.", "Ltd.", "Co.", "No.", "Fig.", "e.g.", "i.e.", "etc.",
    "Mr.", "Ms.", "Dr.", "St.",
    # Month abbreviations end with a dot that is not a sentence boundary:
    # without this "Release date: Oct. 7, 2024" split before the month, so the
    # localized quote lost the month and a cross-language date claim failed.
    "Jan.", "Feb.", "Mar.", "Apr.", "Jun.", "Jul.", "Aug.", "Sep.", "Sept.",
    "Oct.", "Nov.", "Dec.",
)
_EN_ABBREVIATIONS_LOWER = tuple(abbreviation.lower() for abbreviation in EN_ABBREVIATIONS)
# A "." followed by one of these continues the current token: numbers in ids
# (v1.2), version strings, or a closing bracket like "(see 3.)".
_EN_DOT_CONTINUES = "0123456789)]}"
# Initialisms are written with an internal dot per letter (U.S. / U.K. / U.S.A.).
_EN_INITIALISM_TAIL_RE = re.compile(r"(?<![A-Za-z])(?:[A-Z]\.){2,}$")
# Tokens whose internal dots never end a sentence: URLs, e-mail addresses and
# bare domains such as https://x.y/z, a@b.com, example.com.
EN_WEB_TOKEN_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
)
# A candidate web token is delimited by whitespace or CJK/ASCII punctuation.
_WEB_TOKEN_BOUNDARY = frozenset(" \t\r\n，。；、！？：（）()[]{}<>\"'「」『』…")

HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
LIST_RE = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,2}[.)、])\s+(.+)$")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
REF_DEF_RE = re.compile(r"^\s*\[([^\]]{1,40})\]:\s*<?(https?://[^\s>)]+)>?")
LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
BARE_URL_RE = re.compile(r"(?<![(\[<\"'])https?://[^\s<>\)\]\"'，。；、]+")
_MARKER_BODY = r"\^?[A-Za-z]?\d{1,3}(?:\s*[,，、\-–~]\s*\^?[A-Za-z]?\d{1,3})*"
# ``[1]`` and the CJK full-width ``【1】`` are both common citation styles.
MARKER_RE = re.compile(r"(?:\[|【)(" + _MARKER_BODY + r")(?:\]|】)")
ID_MARKER_RE = re.compile(r"\bc\d{1,4}\b")

REF_SECTION_HINTS = ("参考", "来源", "出处", "文献", "reference", "source", "citation")

UNIT_ORDER = (
    "万亿元", "万亿美元", "亿美元", "亿元",
    "亿人", "亿部", "亿次", "亿件", "亿台", "亿个", "亿吨",
    "万部", "万人", "万次", "万件", "万台", "万个", "万吨",
    # 万亿 (1e12) must come before 万元/万, otherwise "30万亿元" is read as 30万.
    "亿", "万亿", "万元", "万", "元", "美元",
    "个百分点", "百分点", "%", "％", "人", "部", "种", "家", "个", "条",
    "次", "集", "台", "篇", "项", "倍", "名", "位", "吨", "秒", "年", "月", "日",
)
UNIT_PATTERN = "|".join(re.escape(unit) for unit in UNIT_ORDER)
# English magnitude/ratio units (P1).  The trailing ``(?![A-Za-z])`` keeps
# "638 millions" / "5 billionaire" from being truncated to the unit
# "million"/"billion".  No value conversion is attempted: the claim keeps the
# written unit (and may even leave it empty), the number itself is what gets
# compared against the snapshot.
EN_UNIT_ORDER = ("trillion", "billion", "million", "percent", "bn", "mn")
EN_UNIT_PATTERN = "|".join(unit + r"(?![A-Za-z])" for unit in EN_UNIT_ORDER)
ALL_UNIT_PATTERN = "|".join((UNIT_PATTERN, EN_UNIT_PATTERN))

PRIMARY_UNITS = {
    "万亿元": 5, "亿元": 5, "亿": 5, "万元": 5, "万部": 5, "万人": 5, "万": 5,
    "万亿": 5, "元": 5, "美元": 5,
    "亿人": 4, "亿部": 4, "亿次": 4, "亿件": 4, "亿台": 4, "亿个": 4, "亿吨": 4,
    "万次": 4, "万件": 4, "万台": 4, "万个": 4, "万吨": 4,
    "人": 4, "部": 4, "种": 4, "家": 4, "个": 4, "条": 4, "次": 4, "集": 4,
    "台": 4, "篇": 4, "项": 4, "名": 4, "位": 4, "吨": 4,
    "个百分点": 3, "百分点": 3, "%": 3, "％": 3, "倍": 3,
    # English units rank like their Chinese counterparts (still no conversion).
    "trillion": 5, "billion": 5, "bn": 5, "million": 4, "mn": 4, "percent": 3,
    "年": 1, "月": 1, "日": 1,
}
WEAK_UNITS = {"年", "月", "日"}

NUMBER_UNIT_RE = re.compile(
    r"(?<![0-9A-Za-z_.])([+-]?\d[\d,，]*(?:\.\d+)?)\s*(" + ALL_UNIT_PATTERN + r")?"
)

PERIOD_RE = re.compile(
    # Ranges first, then months, then quarters/halves, then bare years: the
    # alternation stops at the first match, so the most specific form must win.
    r"((?:20\d{2})\s*年\s*(?:0?[1-9]|1[0-2])\s*月?\s*[-–—至~]\s*(?:0?[1-9]|1[0-2])\s*月"
    r"|(?:20\d{2})\s*年\s*(?:0?[1-9]|1[0-2])\s*月"
    r"|(?:20\d{2})\s*年\s*(?:第?[一二三四1-4]\s*季度|上半年|下半年|全年)"
    r"|(?:20\d{2})\s*[Hh]\s*[12](?![0-9])"
    r"|(?:20\d{2})\s*[Qq]\s*[1-4](?![0-9])"
    r"|(?:20\d{2})[-/](?:0?[1-9]|1[0-2])(?![0-9])"
    r"|(?:20\d{2})\s*年(?![0-9])"
    r"|(?:20\d{2}))"
)

ATTRIBUTION_RE = re.compile(
    r"(据|根据|报告称|报告显示|数据显示|数据来源|统计|披露|公告|发布|显示|称|指出|估计|预计|预测)"
)
OPINION_RE = re.compile(
    r"(我们认为|笔者认为|建议|应该|应当|值得|有望|或将|可能|或许|判断|意味着|"
    r"因此|总之|整体来看|客观地说|不难看出|可以说|在我看来)"
)
FORECAST_RE = re.compile(r"(预计|预测|有望|或将|预期|展望|目标)")
META_RE = re.compile(r"(本文|本报告|以上|如下|下表|注：|说明：|数据来源见|详见)")
VERDICT_TOKENS = (
    "partially_supported", "not_found", "contradicted",
    "supported", "stale", "ambiguous", "pending", "inference",
)
EVIDENCE_TABLE_RE = re.compile(
    r"(^\s*\|)|(\|\s*(?:c\d{1,4}|s\d{1,3})\s*\|)|(?:^|\|)\s*(?:"
    + "|".join(VERDICT_TOKENS)
    + r")\s*(?:\||$)"
)
REPORT_META_LINE_RE = re.compile(
    r"^\s*[-*]?\s*(Claims|Counts|Failed|Verifier|Workers|Skipped|Errors|Run|Report|"
    r"Independent LLM verification|Unique sources|Unique domains|Unique publishers|"
    r"Citations per source|Duplicate content groups)\s*[:：]",
    re.I,
)


# --------------------------------------------------------------------------
# report parsing
# --------------------------------------------------------------------------

def _dot_inside_web_token(text: str, index: int) -> bool:
    """True when the "." at ``index`` is inside a URL, e-mail or domain token.

    Only interior dots count: the final dot in "see example.com." still ends the
    sentence.  The token is bounded by whitespace/CJK punctuation, so this never
    needs to scan the whole text.
    """
    start = index
    while start > 0 and text[start - 1] not in _WEB_TOKEN_BOUNDARY:
        start -= 1
    end = index + 1
    while end < len(text) and text[end] not in _WEB_TOKEN_BOUNDARY:
        end += 1
    token = text[start:end]
    core = token.rstrip(".")
    if len(core) <= index - start:
        return False  # the dot is the token's last character: it ends a sentence
    if "@" in core or "://" in core:
        return True
    host = core.split("/", 1)[0]
    return bool(EN_WEB_TOKEN_RE.fullmatch(host)) and "." in host


# Markdown/HTML link and image *targets* are not prose: an image path such as
# ``[](/img/MAIN/2018/04/118229/img/top.jpg)`` passed the "has enough context
# characters" test (jpg/img letters) and was once returned as the supporting
# quote for a "约 4 万部作品" claim.  Never use such a slice as evidence.
_MARKUP_TARGET_RE = re.compile(
    r"\]\(|https?://|!\[|!\[[^\]]*\]\(|"
    r"\b[A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|gif|webp|svg|ico|bmp)\b",
    re.IGNORECASE,
)


def _is_markup_target(text: str) -> bool:
    return bool(_MARKUP_TARGET_RE.search(text))


def _is_english_terminal_dot(text: str, index: int) -> bool:
    """True when the "." at ``index`` ends an English sentence.

    False keeps the dot inside its token/sentence for: decimals (3.5, 0.9%),
    ellipses (...), known abbreviations/titles (U.S. / Inc. / Mr. / e.g.),
    initialisms (U.S.A.), domains/e-mails/URLs, and cases where the next
    character continues the token (lowercase letter, digit, closing bracket).
    """
    before = text[index - 1] if index > 0 else ""
    after = text[index + 1] if index + 1 < len(text) else ""
    if before.isdigit() and after.isdigit():
        return False  # 3.5 / 0.9% / v1.2
    if after == ".":
        return False  # "..." ends once, at its last dot
    if after and (after.islower() or after in _EN_DOT_CONTINUES):
        return False  # e.g./i.e. tails, numbered ids, closing brackets
    lowered = text[max(0, index - 12):index + 1].lower()
    for abbreviation in _EN_ABBREVIATIONS_LOWER:
        if not lowered.endswith(abbreviation):
            continue
        start = index + 1 - len(abbreviation)
        if start == 0 or not text[start - 1].isalpha():
            return False  # U.S. / Inc. / Mr. / e.g. ...
    if _EN_INITIALISM_TAIL_RE.search(text[max(0, index - 16):index + 1]):
        return False  # final dot of U.S. / U.K. / U.S.A.
    if before.isupper() and after.isupper() and text[index + 2:index + 3] == ".":
        return False  # internal dot of an initialism
    if _dot_inside_web_token(text, index):
        return False
    return True


def split_sentences(text: str) -> list[dict[str, Any]]:
    """Split text into sentences, keeping exact source offsets.

    Offsets matter: an auto-localized quote is ``snapshot[start:end]``, so it is
    a verbatim substring of the snapshot by construction.

    Chinese terminators behave exactly as before.  An English "." is also a
    terminator, except inside decimals, abbreviations, initialisms and web
    tokens (see :func:`_is_english_terminal_dot`).
    """
    sentences: list[dict[str, Any]] = []
    length = len(text)
    start = 0
    index = 0
    while index < length:
        char = text[index]
        if char == ".":
            if not _is_english_terminal_dot(text, index):
                index += 1
                continue
        elif char not in TERMINATORS:
            index += 1
            continue
        end = index + 1
        while end < length and text[end] in TERMINATORS:
            end += 1
        while end < length and text[end] in CLOSERS:
            end += 1
        raw = text[start:end]
        stripped = raw.strip()
        if stripped:
            offset = start + (len(raw) - len(raw.lstrip()))
            sentences.append(
                {"start": offset, "end": offset + len(stripped), "text": stripped}
            )
        start = end
        index = end
    tail = text[start:]
    stripped = tail.strip()
    if stripped:
        offset = start + (len(tail) - len(tail.lstrip()))
        sentences.append(
            {"start": offset, "end": offset + len(stripped), "text": stripped}
        )
    return sentences


def split_multi_fact(text: str) -> list[str]:
    """Split a multi-number sentence into atomic claims (one anchor group each).

    Used only as a fallback when the whole sentence cannot be matched to one
    span: a report sentence like
    ``IP 改编量 83250 部，改编市场规模 2985.6 亿元`` merges two facts that may
    live in different sources.  Verifying it as one claim would wrongly report
    "not found in the cited source".
    """
    parts = re.split(r"(?<=[，,、；;])", text)
    chunks: list[str] = []
    current = ""
    for part in parts:
        current += part
        if numeric_anchors(current)["strong"]:
            chunks.append(current.strip(" ，,、；;"))
            current = ""
    tail = current.strip(" ，,、；;")
    if tail:
        if chunks:
            chunks[-1] = f"{chunks[-1]}{tail}"
        else:
            chunks.append(tail)
    return [chunk for chunk in chunks if chunk]


def parse_blocks(text: str) -> list[dict[str, Any]]:
    """Parse Markdown-ish text into audit blocks, dropping code fences.

    Each block carries ``in_ref``: true when it belongs to a reference/source
    section, so the reference list itself is never audited as report content.
    """
    blocks: list[dict[str, Any]] = []
    in_fence = False
    in_ref = False
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            joined = "\n".join(paragraph).strip()
            if joined:
                blocks.append({"kind": "paragraph", "text": joined, "in_ref": in_ref})
            paragraph.clear()

    for line_no, line in enumerate(text.splitlines(), start=1):
        if FENCE_RE.match(line):
            flush()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        heading = HEADING_RE.match(line)
        if heading:
            flush()
            in_ref = _is_ref_heading(heading.group(2))
            blocks.append(
                {
                    "kind": "heading",
                    "level": len(heading.group(1)),
                    "text": heading.group(2).strip(),
                    "line": line_no,
                    "in_ref": in_ref,
                }
            )
            continue
        if TABLE_SEP_RE.match(stripped):
            flush()
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            flush()
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            blocks.append(
                {"kind": "table_row", "text": " ".join(cells), "line": line_no, "in_ref": in_ref}
            )
            continue
        if stripped.startswith(">"):
            flush()
            blocks.append(
                {
                    "kind": "quote",
                    "text": stripped.lstrip("> ").strip(),
                    "line": line_no,
                    "in_ref": in_ref,
                }
            )
            continue
        item = LIST_RE.match(line)
        if item:
            flush()
            prefix = re.match(r"^\s{0,3}([-*+]|\d{1,2}[.)、])", line)
            blocks.append(
                {
                    "kind": "list_item",
                    "text": item.group(1).strip(),
                    "line": line_no,
                    "marker": prefix.group(1) if prefix else "",
                    "in_ref": in_ref,
                }
            )
            continue
        paragraph.append(stripped)
    flush()
    return blocks


def _is_ref_heading(text: str) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in REF_SECTION_HINTS)


def extract_references(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve numbered/ordered references and collect every URL in the report.

    Returns ``{"by_marker": {marker: url}, "ordered": [url, ...],
    "all_links": [url, ...], "unresolved_markers": [...]}``.
    """
    by_marker: dict[str, str] = {}
    all_links: list[str] = []
    seen: set[str] = set()

    def remember(url: str) -> None:
        if url not in seen:
            seen.add(url)
            all_links.append(url)

    # 1) explicit definitions: [1]: https://...
    for block in blocks:
        for match in REF_DEF_RE.finditer(block["text"]):
            marker = match.group(1).strip()
            url = match.group(2).strip()
            by_marker[marker] = url
            remember(url)

    # 2) inline links, ordered reference lists and bare URLs
    for block in blocks:
        text = block["text"]
        for match in LINK_RE.finditer(text):
            label = match.group(1).strip()
            url = match.group(2).strip()
            remember(url)
            if label.isdigit():
                by_marker.setdefault(label, url)
        if block["kind"] not in ("paragraph", "list_item", "table_row"):
            continue
        urls = BARE_URL_RE.findall(text)
        if not urls:
            continue
        for url in urls:
            remember(url)
        if len(urls) != 1:
            continue
        marker = ""
        block_marker = str(block.get("marker") or "")
        ordered = re.match(r"(\d{1,2})", block_marker)
        if ordered:
            marker = str(int(ordered.group(1)))
        if not marker:
            numbered = re.match(r"^\s*(\d{1,2})[.、)]", text)
            if numbered:
                marker = str(int(numbered.group(1)))
        if not marker:
            bracket = re.search(r"\[(\d{1,3})\]", text)
            if bracket:
                marker = bracket.group(1)
        if marker:
            by_marker.setdefault(marker, urls[0])

    unresolved = sorted(marker for marker, url in by_marker.items() if not url)
    return {
        "by_marker": {marker: url for marker, url in by_marker.items() if marker and url},
        "all_links": all_links,
        "unresolved_markers": unresolved,
    }


# --------------------------------------------------------------------------
# numbers, periods, units
# --------------------------------------------------------------------------

def _digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def _looks_like_year(token: str) -> bool:
    digits = _digits(token)
    return len(digits) == 4 and 1900 <= int(digits) <= 2099


# Compact / dotted dates are year-like for classification purposes: a date is a
# period, not an amount, so it must not turn a sentence into a numeric fact.
_DATE_TOKEN_RES = (
    re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])?$"),
    re.compile(r"^(?:19|20)\d{2}[./-](?:0?[1-9]|1[0-2])(?:[./-](?:0?[1-9]|[12]\d|3[01]))?$"),
)


def _looks_like_date_token(token: str) -> bool:
    """True for date tokens such as 20240115 / 2024.10 / 2024.10.31."""
    compact = re.sub(r"\s+", "", str(token or ""))
    return any(pattern.match(compact) for pattern in _DATE_TOKEN_RES)


def _is_bare_amount(item: dict[str, Any]) -> bool:
    """True for a unit-less number that is still a hard numeric fact anchor.

    English reports write amounts as "495.50 billion yuan" / "638 million"; when
    the unit word is missing or unrecognised the old classifier called the
    sentence "opinion" and silently dropped the fact.  A decimal or an integer
    >= 100 is treated as an amount; years and pure dates stay excluded, so
    "2024" / "2024年" is still only a period.
    """
    if item.get("unit") or item.get("year_like"):
        return False
    token = str(item.get("value_text") or "")
    if _looks_like_date_token(token):
        return False
    if "." in token:
        return True
    try:
        number = float(str(item.get("value")))
    except (TypeError, ValueError):
        return True
    return abs(number) >= 100


def extract_values(sentence: str) -> list[dict[str, Any]]:
    """Return number candidates with unit and the text preceding them."""
    values: list[dict[str, Any]] = []
    sentence = util.normalize_chinese_numbers(sentence)
    for match in NUMBER_UNIT_RE.finditer(sentence):
        token = match.group(1)
        unit = match.group(2) or ""
        canonical = util.canonical_number(token)
        if canonical is None:
            continue
        if not unit and _looks_like_year(token):
            unit = "年"
        # A 4-digit token is only a *year* when it carries no other unit:
        # ``2024 年`` is a period, but ``2024 亿元`` / ``2023 万辆`` are amounts.
        # Treating those as years made the whole sentence look unit-less and it
        # was silently dropped as "opinion" (or reported as fabricated).
        year_like = _looks_like_year(token) and unit == "年"
        values.append(
            {
                "value": canonical,
                "value_text": token,
                "unit": unit,
                "start": match.start(),
                "end": match.end(),
                "context": sentence[max(0, match.start() - 18):match.start()],
                "year_like": year_like,
            }
        )
    return values


def extract_period(sentence: str) -> str | None:
    match = PERIOD_RE.search(sentence)
    if not match:
        return None
    period = re.sub(r"\s+", "", match.group(1))
    # 2024年1—6月 / 2024年1至6月 -> one canonical form, so two sources saying
    # the same period are not reported as a conflict over punctuation.
    period = re.sub(r"[–—~至]", "-", period)
    period = re.sub(r"月-", "-", period)
    return period


def _primary_value(values: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not values:
        return None
    ranked = sorted(
        values,
        key=lambda item: (
            PRIMARY_UNITS.get(item["unit"], 0),
            float(item["value"]) if _is_number(item["value"]) else 0.0,
        ),
        reverse=True,
    )
    return ranked[0]


def _is_number(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def numeric_anchors(sentence: str) -> dict[str, set[str]]:
    """Split the sentence's numbers into strong and weak anchors.

    Strong anchors are the digits a source sentence almost certainly repeats
    (amounts, counts, percentages).  Weak anchors are years and small integers.
    """
    strong: set[str] = set()
    weak: set[str] = set()
    for item in extract_values(sentence):
        canonical = item["value"]
        if item["year_like"] or item["unit"] in WEAK_UNITS:
            weak.add(canonical)
        elif item["unit"].startswith(("亿", "万")) or item["unit"] in ("%", "％", "百分点", "个百分点"):
            strong.add(canonical)
        elif item["unit"] in PRIMARY_UNITS and PRIMARY_UNITS[item["unit"]] >= 3:
            strong.add(canonical)
        elif "." in canonical or len(_digits(canonical)) >= 3:
            strong.add(canonical)
        else:
            # A bare small integer (rank, count of platforms) is too weak to
            # anchor a quote on its own.
            weak.add(canonical)
    return {"strong": strong, "weak": weak}


# --------------------------------------------------------------------------
# citation extraction per sentence
# --------------------------------------------------------------------------

def _expand_marker_group(raw: str) -> list[str]:
    """Expand one marker group: ``1,2`` -> 1,2; ``1-3`` -> 1,2,3; ``^1`` -> 1.

    ``[1-3]`` used to lose every middle marker and ``[1,2]`` kept both markers
    but the verifier only ever looked at the first source.
    """
    markers: list[str] = []
    for part in re.split(r"[,，、~]", str(raw or "")):
        part = part.strip()
        range_match = re.fullmatch(r"(\d{1,3})\s*[-–]\s*(\d{1,3})", part)
        if range_match:
            first, last = int(range_match.group(1)), int(range_match.group(2))
            if first <= last and last - first <= 20:
                markers.extend(str(number) for number in range(first, last + 1))
            else:
                markers.extend([str(first), str(last)])
            continue
        marker = part.lstrip("^").strip()
        if marker:
            markers.append(marker)
    return markers


def sentence_citations(sentence: str, by_marker: dict[str, str],
                       url_to_source: dict[str, str],
                       by_claim_id: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Return the citations attached to one sentence."""
    citations: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(marker: str, url: str, source_id: str = "") -> None:
        key = (marker, url or source_id)
        if key in seen:
            return
        seen.add(key)
        citations.append(
            {
                "marker": marker,
                "url": url,
                "source_id": source_id or url_to_source.get(url, ""),
            }
        )

    for match in LINK_RE.finditer(sentence):
        add(match.group(1).strip() or "link", match.group(2).strip())
    for match in MARKER_RE.finditer(sentence):
        raw = match.group(1)
        for marker in _expand_marker_group(raw):
            url = by_marker.get(marker) or by_marker.get("^" + marker) or ""
            if url:
                add(marker, url)
    if by_claim_id:
        # ``[c12]`` style markers point at an existing claim ledger, not a URL.
        for marker in re.findall(r"\[(c\d{1,4})\]", sentence):
            source_id = by_claim_id.get(marker)
            if source_id:
                add(marker, "", source_id)
    for url in BARE_URL_RE.findall(sentence):
        add("bare", url)
    return citations


PAREN_CITATION_RE = re.compile(
    r"[（(][^（）()]{0,80}?(?:数据来源|资料来源|来源|参见|详见|引自|Source|source|see)[^（）()]{0,80}?[)）]"
)


def strip_citations(sentence: str) -> str:
    """Remove citation syntax so the claim text reads as a plain sentence."""
    text = LINK_RE.sub(lambda match: match.group(1).strip(), sentence)
    text = PAREN_CITATION_RE.sub("", text)
    text = MARKER_RE.sub("", text)
    text = BARE_URL_RE.sub("", text)
    text = re.sub(r"[（(]\s*[)）]", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" ，,。;；、")


def _has_claim_content(fragment: str) -> bool:
    return bool(strip_citations(fragment).strip(" ，,。;；、:：()（）[]【】-–—"))


def merge_citation_fragments(sentences: list[dict[str, Any]],
                             text: str) -> list[dict[str, Any]]:
    """Attach a citation-only fragment to the sentence before it.

    Chinese academic style writes ``……营收 10 亿元。[1]`` -- the terminator
    comes first and the marker lands in its own "sentence", so the marker used
    to be attributed to nothing and the claim looked uncited (citation rate
    collapsed to 0% for that style).  Extending the previous span keeps the
    ``text[start:end] == sentence`` invariant because the gap is part of the
    same source text.
    """
    merged: list[dict[str, Any]] = []
    for sentence in sentences:
        if merged and not _has_claim_content(sentence["text"]):
            previous = merged[-1]
            previous["end"] = sentence["end"]
            previous["text"] = text[previous["start"]:previous["end"]]
            continue
        merged.append(dict(sentence))
    return merged


# --------------------------------------------------------------------------
# quote localization
# --------------------------------------------------------------------------

def build_snapshot_index(snapshot: str) -> list[dict[str, Any]]:
    """Sentence/clause index for a snapshot, with per-entry number sets."""
    index: list[dict[str, Any]] = []

    def add(start: int, end: int, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        offset = start + (len(text) - len(text.lstrip()))
        sliced = snapshot[offset:offset + len(stripped)]
        numbers = {
            util.canonical_number(token) for token in util.numeric_tokens(sliced)
        }
        numbers.discard(None)
        index.append(
            {
                "start": offset,
                "end": offset + len(stripped),
                "text": sliced,
                "numbers": numbers,
            }
        )

    for sentence in split_sentences(snapshot):
        text = sentence["text"]
        if len(text) <= MAX_QUOTE_CHARS:
            add(sentence["start"], sentence["end"], text)
            continue
        # Long Chinese sentences are usually comma-separated clauses.  Index the
        # clauses so a short verbatim quote is still available.
        cursor = sentence["start"]
        for piece in CLAUSE_SPLIT_RE.split(text):
            if not piece:
                continue
            add(cursor, cursor + len(piece), piece)
            cursor += len(piece)
    return index


def _anchor_coverage(anchors: set[str], numbers: set[str]) -> float:
    if not anchors:
        return 0.0
    return len(anchors & numbers) / len(anchors)


def _prose_like(text: str, claim_text: str) -> bool:
    """Reject quote candidates that are URLs, paths or filenames.

    Image URLs like ``.../2018/0510/MAIN....jpg`` contain numbers that could
    accidentally match a claim's value; they are never evidence.
    """
    claim_cjk = len(re.findall(r"[\u4e00-\u9fff]", claim_text))
    if claim_cjk >= 3:
        return len(re.findall(r"[\u4e00-\u9fff]", text)) >= 3
    return len(re.findall(r"[A-Za-z]", text)) >= 10


def _latin_word_tokens(text: str) -> set[str]:
    """Short Latin tokens that usually name a subject/entity (A, B, GDP, CoCo)."""
    return {token.lower() for token in re.findall(r"[A-Za-z][A-Za-z0-9]{0,5}", text or "")}


def _subject_score(claim_text: str, quote_text: str) -> float:
    """How well the quote's Latin subject tokens match the claim's.

    ``2024年A公司营收10亿元`` must not be "supported" by
    ``2024年C公司营收10亿元``: the numbers and the CJK words are identical, so
    character overlap cannot see the difference and only the Latin entity differs.
    1.0 means "no conflict or cannot judge"; 0.0 means disjoint entity tokens.
    """
    claim_tokens = _latin_word_tokens(claim_text)
    quote_tokens = _latin_word_tokens(quote_text)
    if not claim_tokens or not quote_tokens:
        return 1.0
    return len(claim_tokens & quote_tokens) / len(claim_tokens)


def _subject_conflict(claim_text: str, quote_text: str) -> bool:
    """True when both sides name an entity and the names are disjoint.

    Only short tokens (A/B/C, AB, 3-char codes) are treated as entity names, so
    an acronym paraphrased into Chinese (GDP vs 国内生产总值) is not a conflict.
    """
    claim_tokens = _latin_word_tokens(claim_text)
    quote_tokens = _latin_word_tokens(quote_text)
    if not claim_tokens or not quote_tokens:
        return False
    if claim_tokens & quote_tokens:
        return False
    return all(len(token) <= 2 for token in claim_tokens)


_VERSION_CELL_RE = re.compile(r"^\s*v?(\d+\.\d+)\s*$")


def _table_version_rows(snapshot: str) -> list[tuple[str, int, int]]:
    """Version-table rows as ``(version, start_line, end_line)`` blocks.

    The Python "Status of versions" page extracts as one cell per line, with the
    branch cell (``3.13``) starting each record; the record runs until the next
    branch cell.  Only table-like pages (>= 3 branch cells) are considered.
    """
    lines = snapshot.splitlines()
    rows: list[tuple[str, int, int]] = []
    current: tuple[str, int] | None = None
    for line_number, line in enumerate(lines):
        match = _VERSION_CELL_RE.match(line)
        if not match:
            continue
        if current is not None:
            rows.append((current[0], current[1], line_number))
        current = (match.group(1), line_number)
    if current is not None:
        rows.append((current[0], current[1], len(lines)))
    return rows if len(rows) >= 3 else []


def _plain_number(value: str) -> str:
    """Canonical engine form (``1E+1``) back to plain digits (``10``)."""
    try:
        return format(Decimal(value), "f")
    except (InvalidOperation, ValueError):
        return str(value)


def _table_row_mismatch(claim_text: str, snapshot: str, strong: set[str],
                        quote: str) -> str | None:
    """Reason string when the quote's number belongs to another table row.

    ``3.13 的 bug 修复支持到 2030-10`` used to be *supported*: 2030-10 is real
    text in the page, but it is the EOL of **3.14**, and the localized quote
    spanned the row boundary.  For version tables the anchor number must live in
    the record of the version the claim talks about.
    """
    if not strong or not quote:
        return None
    rows = _table_version_rows(snapshot)
    if not rows:
        return None
    known = {token for token, _start, _end in rows}
    claim_versions = {
        token
        for token in re.findall(r"(?<![\d.])(\d+\.\d+)(?![\d.])", claim_text)
        if token in known
    }
    if not claim_versions:
        return None
    start = snapshot.find(quote)
    if start < 0:
        return None
    start_line = snapshot.count("\n", 0, start)
    # The row key is the claim's *non-version* number/period ("2030-10"), not the
    # version token itself: 3.13 is merely the subject of the sentence, while
    # 2030 must belong to the 3.13 record.
    anchor_values: list[str] = []
    for token in util.numeric_tokens(claim_text):
        canonical = util.canonical_number(token)
        if not canonical or canonical in known:
            continue
        plain = _plain_number(canonical).replace(",", "")
        if plain not in anchor_values:
            anchor_values.append(plain)
    for value in strong:
        plain = _plain_number(value).replace(",", "")
        if plain and plain not in known and plain not in anchor_values:
            anchor_values.append(plain)
    anchor_values.sort(key=len, reverse=True)
    anchor_patterns = [
        re.compile(r"(?<![\d.])" + re.escape(value) + r"(?![\d.])")
        for value in anchor_values
        if re.search(r"\d", value)
    ]
    if not anchor_patterns:
        return None
    anchor_line = None
    for offset, line in enumerate(quote.splitlines() or [quote]):
        if any(pattern.search(line.replace(",", "")) for pattern in anchor_patterns):
            anchor_line = start_line + offset
            break
    if anchor_line is None:
        return None
    owner = next(
        (token for token, first, last in rows if first <= anchor_line < last), None
    )
    if owner is None or owner in claim_versions:
        return None
    return (
        f"number belongs to table row {owner}; claim is about "
        f"{', '.join(sorted(claim_versions))}"
    )


_LATIN_STATEMENT_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{4,}")


def _lexical_statement_quote(claim_text: str, snapshot: str,
                             index: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Best sentence for a claim with **no numeric anchor** (lexical match only).

    Cross-language claims ("free-threaded 模式默认启用" vs an English page) have no
    number to anchor on, so: first locate the sentence that names the claim's
    Latin subject, then pick -- inside that window -- the sentence with the most
    glossary-term agreement (that is where "not enabled by default" lives).
    The verifier still applies the polarity rule; a statement is never called
    supported without at least two independent glossary terms.
    """
    tokens = {
        token.lower()
        for token in _LATIN_STATEMENT_TOKEN_RE.findall(str(claim_text or ""))
    }
    if not tokens and not glossary.zh_terms(claim_text):
        return None

    def sentence_text(position: int) -> str:
        return snapshot[index[position]["start"]:index[position]["end"]]

    subjects: list[int] = []
    for position in range(len(index)):
        text = sentence_text(position)
        if _is_markup_target(text):
            continue
        lowered = text.lower()
        if any(token in lowered for token in tokens):
            subjects.append(position)
    window: list[int] = []
    for position in subjects:
        for neighbour in range(position - 2, position + 3):
            if 0 <= neighbour < len(index) and neighbour not in window:
                window.append(neighbour)
    if not window:
        window = list(range(len(index)))

    best: dict[str, Any] | None = None
    best_score = (0, 0, 0.0)
    for position in window:
        text = sentence_text(position)
        if _is_markup_target(text):
            continue
        if len(re.findall(r"[A-Za-z]", text)) < 10:
            continue
        stripped = re.sub(r"[0-9０-９]", "", text)
        stripped = re.sub(r"[^\w\u4e00-\u9fff]+", "", stripped)
        if len(stripped) < MIN_QUOTE_CONTEXT:
            continue
        terms = glossary.term_count(claim_text, text)
        hits = sum(1 for token in tokens if token.lower() in text.lower())
        score = (terms, hits, util.text_overlap(claim_text, text))
        if score > best_score:
            best_score = score
            best = {
                "quote": text,
                "origin": "lexical",
                "coverage": 0.0,
                "reason": "lexical statement match (no numeric anchor)",
                "subject_score": round(_subject_score(claim_text, text), 4),
                "subject_mismatch": _subject_conflict(claim_text, text),
            }
    return best


def locate_quote(claim_text: str, snapshot: str | None,
                 index: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Find the best verbatim quote for a claim inside one snapshot.

    A quote is only returned when every **strong** anchor (amounts, counts,
    percentages) of the claim is present in the same sentence/span.  Otherwise
    the claim is left without a quote, which makes the deterministic verifier
    report ``not_found`` -- the honest result for "this number is not in the
    cited source".  ``best_effort`` keeps the closest sentence for diagnostics
    only; it must never be used as evidence.

    Weak anchors (years) are not required for a quote, but a candidate that also
    carries them wins, so a claim's period is preferably covered by its quote.
    """
    if not snapshot or not index:
        return {"quote": "", "origin": "", "coverage": 0.0, "reason": "no snapshot"}
    anchors = numeric_anchors(claim_text)
    strong, weak = anchors["strong"], anchors["weak"]
    if not strong:
        lexical = _lexical_statement_quote(claim_text, snapshot, index)
        if lexical is not None:
            return lexical
        return {
            "quote": "",
            "origin": "",
            "coverage": 0.0,
            "reason": "no numeric anchor",
        }

    positions = [
        position
        for position, entry in enumerate(index)
        if (strong | weak) & entry["numbers"]
    ]
    # (coverage, context_chars, length, quote, origin)
    candidates: list[tuple[float, int, int, str, str]] = []
    best_effort = ""
    best_partial = 0.0

    def context_chars(text: str) -> int:
        """Letters/CJK left after dropping digits, units and punctuation.

        A quote that is only a timestamp (``16:50:06``) technically contains the
        claim's number but proves nothing; require real context text.
        """
        stripped = re.sub(r"[0-9０-９]", "", text)
        stripped = re.sub(r"[^\w\u4e00-\u9fff]+", "", stripped)
        return len(stripped)

    def consider(start: int, end: int, origin: str) -> None:
        nonlocal best_effort, best_partial
        text = snapshot[start:end]
        if _is_markup_target(text):
            return  # link/image targets are not prose evidence
        numbers = {
            util.canonical_number(token) for token in util.numeric_tokens(text)
        }
        numbers.discard(None)
        strong_cover = _anchor_coverage(strong, numbers)
        weak_cover = _anchor_coverage(weak, numbers) if weak else 1.0
        coverage = 0.75 * strong_cover + 0.25 * weak_cover
        if coverage > best_partial:
            best_partial = coverage
            best_effort = text
        if strong_cover < 0.999:
            return
        context = context_chars(text)
        if context < MIN_QUOTE_CONTEXT:
            return
        candidates.append((
            coverage, len(text), 0 if origin == "sentence" else 1, text, origin,
            util.text_overlap(claim_text, text),
        ))

    for entry in index:
        consider(entry["start"], entry["end"], "sentence")

    for left in range(len(positions)):
        for right in range(left + 1, len(positions)):
            start = index[positions[left]]["start"]
            end = index[positions[right]]["end"]
            if end - start > MAX_SPAN_CHARS:
                break
            consider(start, end, "span")

    if not candidates and len(strong) == 1:
        # Near match: a rounded citation (12.35 -> 约 12.4) has no exact anchor.
        # Offer the closest number as a diagnostic quote; the deterministic
        # verifier will still downgrade it to partially_supported because the
        # exact value is not present.
        target = next(iter(strong))
        try:
            target_value = float(target)
        except (TypeError, ValueError):
            target_value = None
        if target_value:
            for entry in index:
                text = snapshot[entry["start"]:entry["end"]]
                # A near match must still look like a sentence: image URLs and
                # date paths contain numbers (0510) that are not evidence.
                if _is_markup_target(text) or not _prose_like(text, claim_text):
                    continue
                for number in entry["numbers"]:
                    try:
                        candidate_value = float(number)
                    except (TypeError, ValueError):
                        continue
                    if candidate_value == target_value:
                        continue
                    if abs(candidate_value - target_value) / abs(target_value) <= 0.01:
                        if context_chars(text) >= MIN_QUOTE_CONTEXT:
                            return {
                                "quote": text,
                                "origin": "near-match",
                                "coverage": 0.5,
                                "reason": (
                                    f"near match: {target} vs {number} "
                                    f"({abs(candidate_value - target_value) / abs(target_value) * 100:.2f}% apart)"
                                ),
                            }

    if candidates:
        # Highest anchor coverage first; then the candidate whose Latin entity
        # tokens match the claim (A公司 vs C公司); then the candidate that
        # *reads like the claim* (the same number often appears in several
        # sentences -- e.g. "440亿元" once scoped to 重点平台 and once not;
        # the shortest-quote tie-break used to pick the scoped one and turn a
        # verbatim-supported claim into a scope mismatch); then a single
        # sentence over a span; then the shortest quote (a tight quote is
        # easier to audit).
        candidates.sort(
            key=lambda item: (
                -item[0],
                -_subject_score(claim_text, item[3]),
                -item[5],
                item[2],
                item[1],
            )
        )
        coverage, _length, _origin_rank, text, origin, _overlap = candidates[0]
        mismatch = _table_row_mismatch(claim_text, snapshot, strong, text)
        if mismatch is not None:
            return {
                "quote": "",
                "origin": "",
                "coverage": round(coverage, 4),
                "reason": mismatch,
                "best_effort": best_effort[:MAX_QUOTE_CHARS],
            }
        subject = _subject_score(claim_text, text)
        return {
            "quote": text,
            "origin": origin,
            "coverage": round(coverage, 4),
            "reason": "",
            "subject_score": round(subject, 4),
            "subject_mismatch": _subject_conflict(claim_text, text),
        }
    return {
        "quote": "",
        "origin": "",
        "coverage": round(best_partial, 4),
        "reason": "numeric anchor not found in snapshot",
        "best_effort": best_effort[:MAX_QUOTE_CHARS],
    }


def best_overlap_source(claim_text: str,
                        snapshots: dict[str, str]) -> tuple[str, float]:
    """Which snapshot is most lexically similar to the claim (citation hint)."""
    compact_claim = util.compact_text(claim_text)
    claim_grams = {
        compact_claim[index:index + 2]
        for index in range(max(0, len(compact_claim) - 1))
    }
    if not claim_grams:
        return "", 0.0
    best_id, best_score = "", 0.0
    for source_id, snapshot in snapshots.items():
        if not snapshot:
            continue
        compact = util.compact_text(snapshot)
        snapshot_grams = {compact[index:index + 2] for index in range(max(0, len(compact) - 1))}
        score = len(claim_grams & snapshot_grams) / len(claim_grams)
        if score > best_score:
            best_id, best_score = source_id, score
    return best_id, round(best_score, 4)


# --------------------------------------------------------------------------
# claim construction
# --------------------------------------------------------------------------

def is_evidence_row(text: str) -> bool:
    """True for rows of a generated verification/evidence table.

    Such rows duplicate the claim ledger and must never be audited as report
    content (they would also create fake "claims" out of quote cells).
    """
    if any(token in text for token in VERDICT_TOKENS):
        return True
    return bool(re.search(r"\|?\s*\[?[cs]\d{1,4}\]?\s*\|", text))


def classify_sentence(text: str, citations: list[dict[str, str]],
                      block_kind: str = "") -> tuple[str, str]:
    """Return (kind, reason).  kind: fact / forecast / opinion / meta."""
    if REPORT_META_LINE_RE.match(text):
        return "meta", "report metadata line"
    if block_kind == "table_row" and is_evidence_row(text):
        return "meta", "evidence table row"
    values = extract_values(text)
    strong_numbers = [
        item
        for item in values
        if not item["year_like"]
        and (
            (item["unit"] and item["unit"] not in WEAK_UNITS)
            or _is_bare_amount(item)
        )
    ]
    has_marker = bool(citations)
    if FORECAST_RE.search(text) and (strong_numbers or has_marker):
        return "forecast", "forecast wording; check the source actually says it"
    if strong_numbers:
        return "fact", "contains a unit-bearing or bare numeric amount"
    if has_marker and re.search(r"\d", text):
        return "fact", "cited sentence with digits"
    if has_marker and ATTRIBUTION_RE.search(text):
        return "fact", "cited attribution sentence"
    if META_RE.search(text) and not strong_numbers:
        return "meta", "report meta text"
    if OPINION_RE.search(text) or not re.search(r"\d", text):
        return "opinion", "no checkable number"
    return "opinion", "no strong numeric anchor"


def build_claims(blocks: list[dict[str, Any]], by_marker: dict[str, str],
                 sources: list[dict[str, Any]],
                 snapshots: dict[str, str],
                 by_claim_id: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Turn report blocks into a draft claim ledger with audit metadata."""
    url_to_source: dict[str, str] = {}
    for source in sources:
        source_id = str(source.get("source_id") or "")
        for key in ("url", "final_url"):
            value = str(source.get(key) or "")
            if value and value not in url_to_source:
                url_to_source[value] = source_id

    indexes = {source_id: build_snapshot_index(text) for source_id, text in snapshots.items()}
    claims: list[dict[str, Any]] = []
    counter = 0
    period_state: dict[str, str | None] = {"last": None}

    def resolve_quote(text: str, cited_sources: list[str]) -> dict[str, Any]:
        """Find the quote for one claim text.

        Every source the sentence cites is tried first (``[1,2]`` means either
        may carry the number); only when none of them contains it does the
        cross-source search run and flag a mis-citation.
        """
        flags: dict[str, Any] = {}
        quote_info: dict[str, Any] = {
            "quote": "", "origin": "", "coverage": 0.0, "reason": "no source",
        }
        cited_unique: list[str] = []
        for source_id in cited_sources or []:
            if source_id and source_id not in cited_unique:
                cited_unique.append(source_id)
        target_source = cited_unique[0] if cited_unique else ""
        if cited_unique:
            ranked: list[tuple[str, dict[str, Any]]] = []
            for source_id in cited_unique:
                candidate = locate_quote(
                    text, snapshots.get(source_id), indexes.get(source_id)
                )
                if candidate["quote"]:
                    ranked.append((source_id, candidate))
            if ranked:
                ranked.sort(
                    key=lambda item: (
                        -float(item[1].get("coverage") or 0.0),
                        1 if item[1].get("subject_mismatch") else 0,
                        cited_unique.index(item[0]),
                    )
                )
                target_source, quote_info = ranked[0]
                if target_source != cited_unique[0]:
                    flags["cited_source_order"] = (
                        f"number found in cited source {target_source}, "
                        f"not in {cited_unique[0]}"
                    )
                if quote_info.get("subject_mismatch"):
                    flags["quote_subject_mismatch"] = True
                    flags["quote_subject_score"] = round(
                        float(quote_info.get("subject_score") or 0.0), 4
                    )
            if not quote_info["quote"]:
                # The number is not where the report says it is.  Try to find
                # which source actually carries it -- a mis-citation.
                best_suggestion: tuple[str, dict[str, Any]] | None = None
                for source_id, snapshot in snapshots.items():
                    if source_id in cited_unique:
                        continue
                    candidate = locate_quote(text, snapshot, indexes.get(source_id))
                    if not candidate["quote"]:
                        continue
                    if candidate.get("subject_mismatch"):
                        continue  # a different entity is not a citation fix
                    best_suggestion = (source_id, candidate)
                    break
                if best_suggestion:
                    flags["citation_mismatch"] = {
                        "cited": cited_unique[0],
                        "cited_all": cited_unique,
                        "suggested": best_suggestion[0],
                        "why": "claim numbers are absent from the cited snapshot(s) but present in another source",
                    }
                    flags["suggestion_quote"] = best_suggestion[1]["quote"]
        else:
            best_id, score = best_overlap_source(text, snapshots)
            ranked = []
            for source_id, snapshot in snapshots.items():
                candidate = locate_quote(text, snapshot, indexes.get(source_id))
                if candidate["quote"]:
                    ranked.append((source_id, candidate))
            if ranked:
                # Several sources may carry the number; prefer the most complete
                # quote, then the one whose entity matches, then the source the
                # lexical overlap already pointed at (``best_overlap_source``
                # used to be computed and then thrown away).
                ranked.sort(
                    key=lambda item: (
                        -float(item[1].get("coverage") or 0.0),
                        1 if item[1].get("subject_mismatch") else 0,
                        0 if item[0] == best_id else 1,
                        item[0],
                    )
                )
                target_source, quote_info = ranked[0]
                flags["auto_matched"] = True
                flags["auto_match_method"] = "numeric anchor across all sources"
                if quote_info.get("subject_mismatch"):
                    flags["quote_subject_mismatch"] = True
                    flags["quote_subject_score"] = round(
                        float(quote_info.get("subject_score") or 0.0), 4
                    )
            else:
                flags["uncited"] = True
                flags["overlap_hint"] = {"source_id": best_id, "score": score}
        return {"target_source": target_source, "quote_info": quote_info, "flags": flags}

    def emit(claim_text: str, citations: list[dict[str, str]], block: dict[str, Any],
             kind: str, reason: str, cited_sources: list[str], cite_url: str,
             extra: dict[str, Any] | None = None) -> None:
        nonlocal counter
        if not claim_text:
            return
        resolution = resolve_quote(claim_text, cited_sources)
        counter += 1
        values = extract_values(claim_text)
        primary = _primary_value(values)
        cited_unique: list[str] = []
        for source_id in cited_sources or []:
            if source_id and source_id not in cited_unique:
                cited_unique.append(source_id)
        audit: dict[str, Any] = {
            "sentence": claim_text,
            "line": block.get("line"),
            "block_kind": block["kind"],
            "kind": kind,
            "kind_reason": reason,
            "citations": citations,
            "cited_source_id": cited_unique[0] if cited_unique else None,
            "cited_source_ids": cited_unique,
            "cited_url": cite_url,
            "anchors": sorted(numeric_anchors(claim_text)["strong"]),
        }
        audit.update(resolution["flags"])
        if extra:
            audit.update(extra)
        quote_info = resolution["quote_info"]
        if quote_info.get("reason"):
            audit["quote_reason"] = quote_info["reason"]
        period = extract_period(claim_text)
        if not period and period_state["last"]:
            # Chinese reports often state "2024 年" once and then omit it.
            period = period_state["last"]
            audit["period_inherited"] = period
        claims.append(
            {
                "claim_id": f"c{counter}",
                "text": claim_text,
                "value": _as_value(primary),
                "unit": primary["unit"] if primary else None,
                "period": period,
                "scope": None,
                "source_id": resolution["target_source"] or None,
                "quote": quote_info["quote"] or None,
                "claim_type": "fact",
                "verdict": "pending",
                "audit": audit,
                "quote_origin": quote_info["origin"] or None,
                "quote_coverage": quote_info["coverage"] or None,
            }
        )

    for block in blocks:
        if block["kind"] == "heading":
            continue
        if block.get("in_ref"):
            # A reference list is not report content.
            continue
        if block["kind"] == "table_row" and is_evidence_row(block["text"]):
            # Verification/evidence tables duplicate the ledger; sentence
            # splitting would create claims out of their quote cells.
            continue
        block_text = block["text"]
        for sentence in merge_citation_fragments(split_sentences(block_text), block_text):
            raw = sentence["text"]
            sentence_period = extract_period(strip_citations(raw))
            if sentence_period:
                period_state["last"] = sentence_period
            citations = sentence_citations(
                raw, by_marker, url_to_source, by_claim_id
            )
            kind, reason = classify_sentence(raw, citations, block["kind"])
            if kind in ("opinion", "meta"):
                continue
            claim_text = strip_citations(raw)
            if not claim_text:
                continue
            cited_sources: list[str] = []
            cite_url = ""
            for citation in citations:
                source_id = citation.get("source_id") or ""
                if source_id and source_id not in cited_sources:
                    cited_sources.append(source_id)
                if not cite_url and citation.get("url"):
                    cite_url = citation["url"]

            if len(numeric_anchors(claim_text)["strong"]) >= 2:
                # A report sentence that bundles several numbers often merges
                # facts from different sentences/sources.  Accusing it of
                # fabrication would be wrong: split it into atomic claims, as
                # the claim-first rule requires, and verify each one.
                whole = resolve_quote(claim_text, cited_sources)
                if not whole["quote_info"]["quote"]:
                    chunks = split_multi_fact(raw)
                    emitted = 0
                    if len(chunks) >= 2:
                        for chunk_raw in chunks:
                            chunk_citations = sentence_citations(
                                chunk_raw, by_marker, url_to_source, by_claim_id
                            )
                            # The marker usually sits at the end of the sentence,
                            # so the earlier chunks carry none.  Inherit the
                            # parent sentence's citations instead of reporting a
                            # false "cited number but no citation".
                            if not chunk_citations:
                                chunk_citations = citations
                            chunk_sources: list[str] = []
                            chunk_url = ""
                            for citation in chunk_citations:
                                source_id = citation.get("source_id") or ""
                                if source_id and source_id not in chunk_sources:
                                    chunk_sources.append(source_id)
                                if not chunk_url and citation.get("url"):
                                    chunk_url = citation["url"]
                            if not chunk_url:
                                chunk_url = cite_url
                            chunk_text = strip_citations(chunk_raw)
                            if not chunk_text:
                                continue
                            chunk_kind, chunk_reason = classify_sentence(
                                chunk_text, chunk_citations, block["kind"]
                            )
                            chunk_extra: dict[str, Any] = {"split_from": claim_text}
                            if chunk_kind in ("opinion", "meta"):
                                # Never drop a chunk silently: a chunk that
                                # carries a strong numeric anchor IS a fact even
                                # if the classifier disagrees (e.g. a unit the
                                # classifier does not know).  Dropping it here
                                # made the number disappear from the ledger with
                                # no count and no warning.
                                chunk_anchors = numeric_anchors(chunk_text)["strong"]
                                if chunk_kind == "opinion" and chunk_anchors:
                                    chunk_kind = "fact"
                                    chunk_reason = (
                                        "kept as fact: chunk carries numeric anchor(s) "
                                        + ", ".join(sorted(chunk_anchors))
                                        + " but would otherwise be classified opinion"
                                    )
                                    chunk_extra["split_kept_as_fact"] = True
                                else:
                                    continue
                            emit(
                                chunk_text, chunk_citations, block, chunk_kind,
                                chunk_reason + " (split from a multi-fact sentence)",
                                chunk_sources, chunk_url,
                                chunk_extra,
                            )
                            emitted += 1
                    if emitted:
                        continue
            emit(claim_text, citations, block, kind, reason, cited_sources, cite_url)
    return claims


def _as_value(primary: dict[str, Any] | None) -> Any:
    if not primary:
        return None
    try:
        number = float(primary["value"])
    except (TypeError, ValueError):
        return primary["value_text"]
    return int(number) if number.is_integer() else number


# --------------------------------------------------------------------------
# audit summary and rendering
# --------------------------------------------------------------------------

def summarize(claims: list[dict[str, Any]], sources: list[dict[str, Any]],
              conflicts: dict[str, Any], report_path: Path) -> dict[str, Any]:
    counts: dict[str, int] = {}
    uncited: list[str] = []
    mismatched: list[dict[str, str]] = []
    anchor_missing: list[str] = []
    no_quote: list[str] = []
    auto_matched: list[str] = []
    manual_review: list[str] = []

    for claim in claims:
        verdict = str(claim.get("verdict") or "pending")
        counts[verdict] = counts.get(verdict, 0) + 1
        audit = claim.get("audit") or {}
        claim_id = str(claim.get("claim_id"))
        if audit.get("auto_matched") and claim.get("quote"):
            auto_matched.append(claim_id)
        elif audit.get("uncited") and not claim.get("quote"):
            uncited.append(claim_id)
            if audit.get("overlap_hint", {}).get("score", 0) < MIN_OVERLAP_FOR_SUGGESTION:
                no_quote.append(claim_id)
        if audit.get("citation_mismatch"):
            mismatched.append(
                {
                    "claim_id": claim_id,
                    "cited": str(audit["citation_mismatch"].get("cited")),
                    "suggested": str(audit["citation_mismatch"].get("suggested")),
                }
            )
        if verdict == "not_found" and claim.get("quote"):
            anchor_missing.append(claim_id)
        if audit.get("quote_reason") == "no numeric anchor":
            manual_review.append(claim_id)

    total = len(claims)
    cited = sum(1 for claim in claims if (claim.get("audit") or {}).get("cited_source_id"))
    with_quote = sum(1 for claim in claims if claim.get("quote"))
    passed = sum(
        1 for claim in claims
        if str(claim.get("verdict")) in ("supported", "inference")
    )
    weak = sum(
        1 for claim in claims
        if str(claim.get("verdict")) in ("partially_supported", "stale", "ambiguous", "pending")
    )
    failed = total - passed - weak
    return {
        "report": str(report_path),
        "report_sha256": util.sha256_bytes(report_path.read_bytes()) if report_path.exists() else None,
        "claims": total,
        "sources": len(sources),
        "sources_ok": sum(1 for source in sources if source.get("snapshot_path")),
        "counts": counts,
        "passed": passed,
        "weak": weak,
        "failed": failed,
        "unsafe": weak + failed,
        "citation_rate": round(cited / total, 4) if total else 0.0,
        "quote_rate": round(with_quote / total, 4) if total else 0.0,
        "uncited_claims": uncited,
        "auto_matched_claims": auto_matched,
        "citation_mismatches": mismatched,
        "anchor_missing_claims": anchor_missing,
        "manual_review_claims": manual_review,
        "conflicts": conflicts.get("count", 0),
        "same_period_groups": conflicts.get("loose_count", 0),
    }


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(summary: dict[str, Any], claims: list[dict[str, Any]],
                    sources: list[dict[str, Any]], conflicts: dict[str, Any],
                    title: str) -> str:
    lines: list[str] = [f"# 报告核查：{title}", ""]
    lines.append(f"- 核查对象：`{summary['report']}`（sha256 `{str(summary['report_sha256'])[:20]}...`）")
    lines.append(f"- 来源：{summary['sources_ok']}/{summary['sources']} 个快照可用")
    lines.append(f"- 事实性断句：{summary['claims']} 条")
    lines.append(
        f"- 报告自带引用：{summary['citation_rate'] * 100:.0f}% "
        f"（{summary['claims'] - len(summary['uncited_claims']) - len(summary['auto_matched_claims'])} 条有引用标记）"
    )
    lines.append(
        f"- 通过核查（supported / inference）：{summary['passed']}/{summary['claims']}"
    )
    lines.append(
        f"- 证据不足（partially_supported / stale / ambiguous）：{summary['weak']}"
        f"，未通过（not_found / contradicted）：{summary['failed']}"
    )
    llm = summary.get("llm") or {}
    if llm.get("ran"):
        lines.append(
            f"- 独立 LLM 复核（V3）：已运行（{llm.get('provider')}，"
            f"{llm.get('counts') or {}}，错误 {llm.get('errors', 0)}）"
        )
    elif llm.get("waiting_for_verdicts"):
        lines.append(
            f"- 独立 LLM 复核（V3）：**待宿主回填** —— {llm.get('claims')} 条语义任务在"
            f" `{llm.get('pack')}`，verdicts 写到 `{llm.get('verdicts_path')}`"
        )
        lines.append(
            "  - 宿主 agent（或子代理）按契约填好后："
            "`vr verify-host --run <run> --verdicts <file>`，"
            "或 `vr audit --report <文件> --run <run> --no-fetch --llm host --verdicts <file>`"
        )
    else:
        reason = llm.get("reason") or "未配置"
        lines.append(
            f"- 独立 LLM 复核（V3）：**未运行** —— {reason}；"
            "确定性结论仍是有效的，但语义层（四舍五入、口径措辞、夸大表述、比较级方向）未复核"
        )
        lines.append(
            "  - 启用：`vr audit --report <文件> --llm host`（宿主 agent 复核，无需 API key）"
            "，或 `--llm command --llm-command '<your-cli>'`，或 `--llm openai`（需 OPENAI_API_KEY）"
        )
    lines.append("")

    lines.extend(["## 先看这些（按风险排序）", ""])

    uncited = set(summary["uncited_claims"])
    auto = set(summary["auto_matched_claims"])
    mismatched_ids = {item["claim_id"] for item in summary["citation_mismatches"]}
    anchor_ids = set(summary["anchor_missing_claims"])
    manual = set(summary["manual_review_claims"])

    risk_rows: list[list[str]] = []
    for claim in claims:
        claim_id = str(claim.get("claim_id"))
        audit = claim.get("audit") or {}
        verdict = str(claim.get("verdict"))
        problems: list[str] = []
        if claim_id in mismatched_ids:
            mismatch = audit.get("citation_mismatch") or {}
            problems.append(
                f"引用张冠李戴：报告标 {mismatch.get('cited')}，数字实际在 {mismatch.get('suggested')}"
            )
        if verdict == "contradicted":
            problems.append("与来源说法相反（方向/否定冲突）")
        if claim_id in uncited:
            problems.append("有数字但完全没有引用")
        if claim_id in auto:
            problems.append("报告没有引用，但已在来源中找到支撑（建议补引用）")
        if claim_id in anchor_ids:
            problems.append("引文匹配，但该数字不在引文中")
        if verdict == "not_found" and claim.get("quote"):
            problems.append("引文与快照不一致")
        if verdict == "not_found" and not claim.get("quote") and claim_id not in uncited:
            problems.append("所引来源中找不到该数字（疑似编造或串号）")
        if claim_id in manual:
            problems.append("无数字断言，未自动定位引文（需人工或 LLM 复核）")
        if not problems and verdict in ("partially_supported", "stale", "ambiguous"):
            problems.append("证据不足：引文缺失部分要素，或与断言用词差异较大")
        if not problems:
            continue
        risk_rows.append(
            [
                claim_id,
                _md_cell(str(claim.get("text") or "")[:100]),
                verdict,
                _md_cell("；".join(problems)),
            ]
        )
    if risk_rows:
        lines.append("| ID | 句子 | 判定 | 问题 |")
        lines.append("|---|---|---|---|")
        for row in risk_rows:
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
    else:
        lines.append("没有发现未引用、张冠李戴或数字缺失的问题。")
        lines.append("")

    if conflicts.get("conflicts"):
        lines.extend(["## 跨来源口径冲突", ""])
        for index, conflict in enumerate(conflicts["conflicts"], start=1):
            values = "；".join(
                f"{item['value']}（{item['source_id']}，{item['claim_id']}）"
                for item in conflict["values"]
            )
            lines.append(
                f"{index}. **{conflict.get('metric_head') or '指标未命名'}**"
                f"（{conflict.get('period') or '期间未知'}，差异 {conflict['spread'] * 100:.1f}%）：{values}"
            )
        lines.append("")
        lines.append("> 数值不同可能来自统计口径不同。核查结论不是「谁对谁错」，而是「报告必须并列说明」。")
        lines.append("")
    loose = conflicts.get("loose_groups") or []
    if loose:
        lines.extend(["## 同期间不同指标（需确认口径，不是冲突）", ""])
        for index, group in enumerate(loose, start=1):
            values = "；".join(
                f"{item['value']}（{item['source_id']}，{item['claim_id']}）"
                for item in group["values"]
            )
            lines.append(
                f"{index}. {group.get('period')} / {group.get('unit')}：{values}"
            )
        lines.append("")
        lines.append("> 单位与期间相同但指标不同：不能相加，也不能互相替代。")
        lines.append("")

    lines.extend(["## 逐句核查表", ""])
    lines.append("| ID | 句子 | 引用 | 判定 | 证据级别 | 来源 | 引文 |")
    lines.append("|---|---|---|---|---|---|---|")
    for claim in claims:
        audit = claim.get("audit") or {}
        lines.append(
            "| "
            + " | ".join(
                [
                    str(claim.get("claim_id")),
                    _md_cell(str(claim.get("text") or "")[:120]),
                    _md_cell(audit.get("cited_source_id") or "—"),
                    str(claim.get("verdict")),
                    str(claim.get("evidence_level") or "-"),
                    str(claim.get("source_id") or "-"),
                    _md_cell(str(claim.get("quote") or "")[:120]),
                ]
            )
            + " |"
        )
    lines.append("")

    lines.extend(["## 建议动作", ""])
    if summary["citation_mismatches"]:
        lines.append(
            "- 改引用："
            + "，".join(
                f"{item['claim_id']} 从 {item['cited']} 改为 {item['suggested']}"
                for item in summary["citation_mismatches"]
            )
        )
    if uncited:
        lines.append(f"- 补源或降级：{', '.join(sorted(uncited))} 目前没有任何已验证来源支撑")
    if auto:
        lines.append(f"- 补引用标记：{', '.join(sorted(auto))} 已在来源中找到支撑")
    contradicted_ids = [
        str(claim.get("claim_id")) for claim in claims
        if str(claim.get("verdict")) == "contradicted"
    ]
    if contradicted_ids:
        lines.append(
            f"- 改写或降级：{', '.join(sorted(contradicted_ids))} 与所引来源说法相反"
        )
    fabricated_ids = [
        str(claim.get("claim_id")) for claim in claims
        if str(claim.get("verdict")) == "not_found"
        and not claim.get("quote")
        and str(claim.get("claim_id")) not in uncited
    ]
    if fabricated_ids:
        lines.append(
            f"- 删除或补源：{', '.join(sorted(fabricated_ids))} 的数字在所列来源中找不到，"
            "这是最像「编造」的一类问题"
        )
    if summary["conflicts"]:
        lines.append("- 口径说明：冲突组必须并列展示并标注口径，不得相加或取平均")
    if summary["manual_review_claims"]:
        lines.append(
            f"- 人工复核：{', '.join(sorted(manual))} 是不含数字的断言，确定性核查覆盖不到"
        )
    if not any([summary["citation_mismatches"], uncited, auto, summary["conflicts"]]):
        lines.append("- 没有阻塞性问题。仍需注意：确定性核查只验证「引文是否在快照中」，不验证论证质量。")
    lines.append("")

    lines.extend(
        [
            "## 方法与边界",
            "",
            "- 引文由程序从快照中**原样截取**，不存在「手抄引文」的偏差；`quote_match=exact` 是构造结果。",
            "- 只核查能落到数字上的断言；纯定性断言需要独立 LLM 或人工复核。",
            "- 不能证明论据充分性、抽样合理性、口径正确性；它证明的是「这句话是否真的出现在你引用的来源里」。",
            "- 快照带 sha256，可复核、可重跑；来源在核查后变动不影响本次结论。",
            "",
        ]
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# pipeline
# --------------------------------------------------------------------------

def _sources_by_url(sources: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for source in sources:
        for key in ("url", "final_url"):
            value = str(source.get(key) or "")
            if value:
                mapping.setdefault(value, source)
    return mapping


def load_snapshots(run_dir: Path, sources: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
    snapshots: dict[str, str] = {}
    errors: dict[str, str] = {}
    for source in sources:
        source_id = str(source.get("source_id") or "")
        text, error, _verified = verify_mod.read_snapshot_checked(run_dir, source)
        if error:
            errors[source_id] = error
            continue
        snapshots[source_id] = text.replace("\r\n", "\n").replace("\r", "\n")
    return snapshots, errors


def read_report_text(report_path: Path) -> str:
    """Read a report as text, tolerating BOM/CRLF and Office/PDF inputs.

    Everything goes through ``ingest.read_report_text`` when that module is
    available: it owns the hardened parsers (docx/pdf limits, HTML script/style
    state machine, mojibake rejection).  The previous local HTML branch used the
    raw ``fetch._html_to_text`` and bypassed those protections.
    """
    try:  # optional: docx/pdf/html ingestion lives in its own module
        import ingest  # type: ignore
    except ImportError:
        ingest = None
    if ingest is not None and ingest.detect_kind(report_path) != "unknown":
        return ingest.read_report_text(report_path)
    raw = report_path.read_text(encoding="utf-8-sig", errors="replace")
    return raw.replace("\r\n", "\n").replace("\r", "\n")


LLM_MODES = ("auto", "none", "command", "openai", "host")


def resolve_llm(config: dict[str, Any], mode: str = "auto",
                provider: str | None = None,
                command: str | None = None,
                model: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """Decide whether to run the independent LLM pass.

    Returns ``(settings, reason)``.  ``settings`` is None when the pass should be
    skipped, with ``reason`` explaining why (so the audit report can say
    "V3 not enabled because ..." instead of silently pretending everything is
    deterministic).

    ``host`` means "the host agent is the verifier": VeriResearch writes a
    verification pack and waits for verdicts.  That path needs no API key, no
    CLI, and no network — it is the default way a skill-first host does V3.
    """
    llm_cfg = ((config or {}).get("verification", {}) or {}).get("llm", {}) or {}
    if mode == "none":
        return None, "disabled by --llm none"
    if mode not in LLM_MODES:
        return None, f"unknown --llm mode: {mode}"
    # verification.level is a real gate (2026-11 round 3): V1 means "deterministic
    # only".  Explicit --llm host/command/openai still wins over the config so a
    # caller can opt in for one run.
    level = str(((config or {}).get("verification", {}) or {}).get("level") or "V3").strip().upper()
    if level == "V1" and mode == "auto":
        return None, "verification.level=V1: semantic (V3) pass disabled by configuration"
    if mode == "host":
        return {"provider": "host", "model": model}, ""
    chosen = mode if mode in ("command", "openai") else (
        provider or llm_cfg.get("provider") or "command"
    )
    forced = mode in ("command", "openai") or bool(provider) or bool(command)
    if not forced and not llm_cfg.get("enabled", False):
        return None, "verification.llm.enabled is false (use --llm command/openai to force)"
    if chosen == "command":
        raw = command or llm_cfg.get("command")
        if not raw:
            return None, "no verifier command configured (use --llm-command)"
        if isinstance(raw, (list, tuple)):
            raw = " ".join(str(part) for part in raw)
        return {"provider": "command", "command": str(raw), "model": model}, ""
    if chosen == "openai":
        key_env = str(llm_cfg.get("api_key_env") or "OPENAI_API_KEY")
        if not os.environ.get(key_env):
            return None, f"{key_env} is not set"
        return {"provider": "openai", "model": model}, ""
    return None, f"unknown verifier provider: {chosen}"


def audit_report(report_path: str | Path, run_dir: str | Path,
                 config: dict[str, Any] | None = None,
                 urls: list[str] | None = None,
                 allow_fetch: bool = True,
                 title: str | None = None,
                 max_sources: int = 30,
                 ledger_path: str | Path | None = None,
                 llm_mode: str = "auto",
                 llm_provider: str | None = None,
                 llm_command: str | None = None,
                 llm_model: str | None = None,
                 verdicts: str | Path | None = None,
                 only_unsafe: bool = False) -> dict[str, Any]:
    """Audit a report inside an existing run directory.

    ``ledger_path`` optionally points at an existing claim ledger; then
    ``[cN]`` markers in the report are resolved to that ledger's source ids.
    ``llm_mode`` controls the independent LLM pass: ``auto`` runs it only when
    configured and available, ``none`` skips it, ``command`` / ``openai`` force
    that provider, and ``host`` writes a verification pack for the host agent to
    answer (``verdicts`` merges those answers back).
    """
    report_path = Path(report_path)
    run_dir = Path(run_dir)
    config = config or config_mod.resolve()
    text = read_report_text(report_path)
    blocks = parse_blocks(text)
    references = extract_references(blocks)

    sources = util.read_jsonl(run_dir / "sources.jsonl")
    wanted = [url for url in (urls or []) if url]
    if not wanted:
        wanted = list(references["all_links"])
    if sources and not wanted:
        pass  # reuse the run's snapshots
    elif sources:
        missing = [url for url in wanted if url not in _sources_by_url(sources)]
        wanted = missing
    if wanted and allow_fetch:
        rows = [{"url": url} for url in wanted[:max_sources]]
        fetched = fetch_mod.fetch_urls(run_dir, rows, config, max_parallel=4, per_domain=2, retries=1)
        sources = sources + fetched
        util.write_jsonl(run_dir / "sources.jsonl", sources)
    elif wanted and not allow_fetch:
        raise CannotAudit(
            "--no-fetch was given but the run has no snapshot for: " + ", ".join(wanted[:5])
        )

    if not sources:
        raise CannotAudit(
            "no sources to audit against; pass --urls or a report containing links"
        )

    snapshots, snapshot_errors = load_snapshots(run_dir, sources)
    if not snapshots:
        raise CannotAudit(
            "no usable snapshots; fetch errors: "
            + json.dumps(snapshot_errors, ensure_ascii=False)[:500]
        )

    by_claim_id: dict[str, str] = {}
    if ledger_path:
        ledger_file = Path(ledger_path)
        if not ledger_file.exists():
            raise CannotAudit(f"claim ledger not found: {ledger_file}")
        for row in claims_mod.load_claims(ledger_file):
            claim_id = str(row.get("claim_id") or "")
            source_id = str(row.get("source_id") or "")
            if claim_id and source_id:
                by_claim_id[claim_id] = source_id

    claims = build_claims(blocks, references["by_marker"], sources, snapshots, by_claim_id)
    if not claims:
        raise CannotAudit("no checkable claim found in the report")

    claims_path = run_dir / "claims" / "claims.jsonl"
    manifest = util.read_json(run_dir / "manifest.json", default={}) or {}
    # Never overwrite the claim ledger of an existing research run: that ledger
    # is the run's own evidence.  Audit claims go to claims.audit.jsonl instead.
    is_audit_run = bool(manifest.get("audit_report")) or not claims_path.exists()
    target_claims_path = claims_path if is_audit_run else run_dir / "claims" / "claims.audit.jsonl"
    normalized = claims_mod.normalize_claims(claims)
    claims_mod.write_claims(target_claims_path, normalized)
    claims_mod.write_claims(run_dir / "claims" / "claims.audit.jsonl", normalized)

    verification = verify_mod.verify_all(run_dir, config, claims_path=target_claims_path)
    verified = util.read_jsonl(run_dir / "claims" / "claims.verified.jsonl")

    # Independent LLM pass (V3).  Deterministic checks decide "is the number
    # literally in the snapshot"; the LLM decides the semantic questions the
    # deterministic layer cannot (rounded values, scope wording, whether the
    # quote really supports the sentence).  Never the writer's model context.
    llm_info: dict[str, Any] = {"requested": llm_mode, "ran": False, "reason": ""}
    if verdicts:
        try:
            import llm_verify  # noqa: E402
            llm_result = llm_verify.merge_host_verdicts(run_dir, verdicts, config)
            merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
            usable = [
                claim for claim in merged
                if str(claim.get("llm_verdict") or "") not in ("error", "skipped")
            ]
            if usable:
                verified = merged
            llm_info.update(
                ran=bool(usable),
                provider="host",
                verdicts_path=str(verdicts),
                counts=llm_result.get("counts"),
                llm_counts=llm_result.get("llm_counts"),
                provided=llm_result.get("provided"),
                errors=len(llm_result.get("errors") or []),
                reason="" if usable else "no usable host verdict",
            )
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - V3 is optional
            llm_info.update(ran=False, reason=f"{type(exc).__name__}: {exc}")
    else:
        settings, reason = resolve_llm(config, llm_mode, llm_provider, llm_command, llm_model)
        if settings and settings["provider"] == "host":
            try:
                import llm_verify  # noqa: E402
                pack = llm_verify.build_host_pack(run_dir, config, only_unsafe=only_unsafe)
                llm_info.update(
                    ran=False,
                    provider="host",
                    waiting_for_verdicts=True,
                    pack=pack.get("pack"),
                    verdicts_path=pack.get("verdicts_path"),
                    claims=int(pack.get("claims") or 0),
                    reason="等待宿主 agent 回填语义判定（V3 尚未完成）",
                )
            except (Exception, SystemExit) as exc:  # noqa: BLE001
                llm_info.update(ran=False, reason=f"{type(exc).__name__}: {exc}")
        elif settings:
            try:
                import llm_verify  # noqa: E402 - optional dependency-free module
                llm_result = llm_verify.verify_run(
                    run_dir, config,
                    provider=settings["provider"],
                    command=settings.get("command"),
                    model=settings.get("model"),
                )
                merged = util.read_jsonl(run_dir / "claims" / "claims.llm-verified.jsonl")
                usable = [
                    claim for claim in merged
                    if str(claim.get("llm_verdict") or "") not in ("error", "skipped")
                ]
                errors = llm_result.get("errors") or []
                if usable:
                    verified = merged
                    llm_info.update(
                        ran=True,
                        provider=settings["provider"],
                        counts=llm_result.get("counts"),
                        llm_counts=llm_result.get("llm_counts"),
                        errors=len(errors),
                    )
                else:
                    reason = (
                        str(errors[0].get("error")) if errors
                        else "verifier returned no usable verdict"
                    )
                    llm_info.update(ran=False, reason=reason, errors=len(errors))
            except (Exception, SystemExit) as exc:  # noqa: BLE001 - LLM is optional
                llm_info.update(ran=False, reason=f"{type(exc).__name__}: {exc}")
        else:
            llm_info["reason"] = reason
            if llm_mode == "auto":
                # Agent-first default: when no external verifier is configured,
                # still prepare the host pass instead of silently skipping V3.
                try:
                    import llm_verify  # noqa: E402
                    pack = llm_verify.build_host_pack(run_dir, config, only_unsafe=only_unsafe)
                    llm_info.update(
                        ran=False,
                        provider="host",
                        waiting_for_verdicts=True,
                        pack=pack.get("pack"),
                        verdicts_path=pack.get("verdicts_path"),
                        claims=int(pack.get("claims") or 0),
                        reason=(
                            "未配置外部复核模型，已生成宿主复核包（V3 待回填）"
                            + (f"：{reason}" if reason else "")
                        ),
                    )
                except (Exception, SystemExit) as exc:  # noqa: BLE001
                    llm_info["reason"] = f"{reason}；host pack failed: {exc}"

    conflict_result = conflicts_mod.detect_conflicts(verified)
    util.write_json(run_dir / "outputs" / "conflicts.json", conflict_result)
    (run_dir / "outputs" / "conflicts.md").write_text(
        conflicts_mod.render_markdown(conflict_result), encoding="utf-8"
    )

    summary = summarize(verified, sources, conflict_result, report_path)
    summary["snapshot_errors"] = snapshot_errors
    summary["verification"] = {
        "counts": verification.get("counts"),
        "failed": verification.get("failed"),
        "coverage": verification.get("coverage"),
    }
    summary["run"] = str(run_dir)
    summary["references_resolved"] = len(references["by_marker"])
    summary["references_unresolved"] = references["unresolved_markers"]
    summary["llm"] = llm_info
    if llm_info.get("ran"):
        levels: dict[str, int] = {}
        for claim in verified:
            level = str(claim.get("evidence_level") or "-")
            levels[level] = levels.get(level, 0) + 1
        summary["evidence_levels"] = levels
    util.write_json(run_dir / "outputs" / "audit.json", summary)

    report_title = title or report_path.stem
    audit_md = render_markdown(summary, verified, sources, conflict_result, report_title)
    audit_path = run_dir / "outputs" / "audit.md"
    audit_path.write_text(audit_md, encoding="utf-8")
    try:
        import checks as checks_mod
        result = checks_mod.check_file(
            audit_path,
            {"format": "markdown", "heading_level": 1, "min_chars": 200},
            within=run_dir,
        )
        util.write_json(run_dir / "self-check" / "audit-check.json", result)
    except Exception as exc:  # noqa: BLE001 - self-check must never break the audit
        print(f"[self-check] skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
    summary["audit_path"] = str(audit_path)
    workspace.update_manifest(
        run_dir,
        status="audited",
        audited_at=util.now_iso(),
        audit_report=str(report_path),
        claim_counts=verification.get("counts"),
        verification_failed=verification.get("failed"),
    )
    return summary


def _is_research_run(run_dir: Path) -> bool:
    """True when ``run_dir`` is a research-mode run we must not overwrite.

    Audit runs are re-rendered in place on purpose (``--run`` + ``--verdicts``
    is the documented V3 flow).  A research run, however, owns
    ``outputs/report.md`` and its own ledger; re-auditing it in place used to
    overwrite ``claims.verified.jsonl`` / ``verification.*`` / the manifest
    counts, destroying the original evidence pack.
    """
    if not (run_dir / "outputs" / "report.md").exists():
        return False
    manifest = util.read_json(run_dir / "manifest.json", default={}) or {}
    return not manifest.get("audit_report")


def audit_exit_code(summary: dict[str, Any]) -> int:
    """0 = nothing unsafe found, 1 = the audit ran and found problems.

    This is the single gate for BOTH entry points (``vr audit`` and
    ``python scripts/run.py audit``).  It uses the wide ``unsafe`` set
    (not_found + contradicted + partially_supported + stale + ambiguous) plus
    the ancillary findings, and fails when some sources never produced a
    snapshot.  A weak-only report must fail the gate: "证据不足" is not "通过".
    """
    total_sources = int(summary.get("sources") or 0)
    ok_sources = int(summary.get("sources_ok") or 0)
    unsafe = bool(
        summary.get("uncited_claims")
        or summary.get("citation_mismatches")
        or summary.get("conflicts")
        or summary.get("failed")
        or summary.get("weak")
        or (total_sources and ok_sources < total_sources)
    )
    return 1 if unsafe else 0


def run_audit_command(args: Any) -> int:
    """Execute one ``audit`` invocation from an argparse namespace.

    Shared by ``audit.py``'s own CLI and by ``run.py audit`` so the two entry
    points cannot drift again (they used to disagree on the exit code).
    """
    config = config_mod.resolve()
    report_path = Path(getattr(args, "report"))
    if not report_path.exists():
        raise CannotAudit(f"report not found: {report_path}")

    urls = _read_url_file(Path(args.urls)) if getattr(args, "urls", None) else []

    if getattr(args, "run", None):
        run_dir = workspace.find_run(args.run)
        if _is_research_run(run_dir) and not getattr(args, "in_place", False):
            raise CannotAudit(
                f"{run_dir} looks like a research-mode run (it has outputs/report.md). "
                "Re-auditing it in place would overwrite its claims.verified.jsonl, "
                "verification.* and manifest counts. Copy the run first, or pass "
                "--in-place if overwriting it is really what you want."
            )
    else:
        root = storage.resolve_output_root(
            getattr(args, "root", None), config, ask=not getattr(args, "no_ask", False)
        )
        slug = util.slugify(getattr(args, "title", None) or report_path.stem)
        run_dir = workspace.create_run(root, f"audit-{slug}", config)

    summary = audit_report(
        report_path, run_dir, config,
        urls=urls, allow_fetch=not getattr(args, "no_fetch", False),
        title=getattr(args, "title", None),
        max_sources=getattr(args, "max_sources", 30),
        ledger_path=getattr(args, "ledger", None),
        llm_mode=getattr(args, "llm_mode", "auto"),
        llm_provider=getattr(args, "llm_provider", None),
        llm_command=getattr(args, "llm_command", None),
        llm_model=getattr(args, "llm_model", None),
        verdicts=getattr(args, "verdicts", None),
        only_unsafe=getattr(args, "only_unsafe", False),
    )
    if getattr(args, "json", False):
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"audit: {summary['audit_path']}")
        print(
            f"claims {summary['claims']} / passed {summary['passed']}"
            f" / weak {summary.get('weak')} / failed {summary['failed']}"
            f" / uncited {len(summary['uncited_claims'])}"
            f" / mismatched {len(summary['citation_mismatches'])}"
            f" / conflicts {summary['conflicts']}"
            f" / llm {'ran' if (summary.get('llm') or {}).get('ran') else 'skipped'}"
        )
    return audit_exit_code(summary)


def main(argv: list[str] | None = None) -> int:
    util.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Audit an existing report and build an evidence pack."
    )
    parser.add_argument("--report", required=True, help="Report to audit (.md/.txt/.html).")
    parser.add_argument("--run", default=None, help="Existing run directory to reuse.")
    parser.add_argument("--root", default=None, help="Output root for a new run.")
    parser.add_argument("--urls", default=None, help="Extra URL list file (title<TAB>URL or URL per line).")
    parser.add_argument("--title", default=None)
    parser.add_argument("--no-fetch", action="store_true", help="Only use snapshots already in the run.")
    parser.add_argument("--max-sources", type=int, default=30)
    parser.add_argument("--ledger", default=None,
                        help="Existing claim ledger; resolves [cN] markers to its source ids.")
    parser.add_argument("--in-place", dest="in_place", action="store_true",
                        help="Allow overwriting a research run's verification artefacts.")
    parser.add_argument("--llm", dest="llm_mode", default="auto", choices=list(LLM_MODES),
                        help="Independent LLM pass: auto / none / command / openai / host.")
    parser.add_argument("--llm-provider", default=None, choices=["command", "openai"])
    parser.add_argument("--llm-command", default=None, help="Verifier CLI; the prompt is sent on stdin.")
    parser.add_argument("--llm-model", default=None)
    parser.add_argument("--verdicts", default=None,
                        help="Host-agent verdicts JSONL to merge as the V3 pass.")
    parser.add_argument("--only-unsafe", action="store_true",
                        help="Host pack: only the uncertain claims (cheaper, lower recall).")
    parser.add_argument("--no-ask", action="store_true")
    parser.add_argument("--json", action="store_true", help="Print the summary JSON.")
    args = parser.parse_args(argv)
    try:
        return run_audit_command(args)
    except CannotAudit as exc:
        print(f"[audit] {exc}", file=sys.stderr)
        return 2


def _read_url_file(path: Path) -> list[str]:
    urls: list[str] = []
    if not path.exists():
        raise CannotAudit(f"urls file not found: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return urls
    if text.startswith(("{", "[")):
        data = util.read_json(path, default=[])
        rows = data.get("urls", []) if isinstance(data, dict) else data
        for item in rows:
            if isinstance(item, str):
                urls.append(item)
            elif isinstance(item, dict) and item.get("url"):
                urls.append(str(item["url"]))
        return urls
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            line = line.split("\t", 1)[1]
        if line.startswith(("http://", "https://")):
            urls.append(line.strip())
    return urls


if __name__ == "__main__":
    raise SystemExit(main())
