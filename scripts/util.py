"""Shared helpers for VeriResearch."""

from __future__ import annotations

import hashlib
import json
import re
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


def safe_filename(text: str, max_len: int = 80) -> str:
    text = unicodedata.normalize("NFKC", text or "").strip()
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return (text[:max_len].rstrip(" .") or "file")


def write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    # utf-8-sig: Windows editors (and PowerShell) like to write a BOM.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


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


def quote_ratio(quote: str, snapshot: str) -> float:
    """Return 0..1: how well the quote appears in the snapshot.

    Exact normalized substring => 1.0. Otherwise slide a window over the
    snapshot and take the best SequenceMatcher ratio. This is intentionally
    deterministic and dependency-free; an LLM verifier can add semantic checks
    later.
    """
    q = compact_text(quote)
    t = compact_text(snapshot)
    if not q or not t:
        return 0.0
    if q in t:
        return 1.0
    if len(q) > len(t):
        return SequenceMatcher(None, q, t).ratio()

    best = 0.0
    window = len(q)
    step = max(1, window // 12)
    # Limit work on very large snapshots: sample windows.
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


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "贰": 2, "三": 3, "叁": 3,
    "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7,
    "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000,
             "万": 10000, "亿": 100000000}
_CN_NUMERAL_RE = re.compile(
    "(百分之[零〇一二两三四五六七八九十百]+)|"
    "([零〇一二两三四五六七八九十百千万亿]{2,})|"
    "([一二两三四五六七八九十])成"
)
_CN_WORD_STOP = ("统一", "一批", "一定", "一起", "一般", "一贯", "万一", "千万", "一般性")


def chinese_numeral_to_int(text: str) -> int | None:
    """Convert 三十 / 一百二十 / 三千五百万 to an integer (best effort)."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.startswith("百分之"):
        base = chinese_numeral_to_int(raw[3:])
        return None if base is None else base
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


def normalize_chinese_numbers(text: str) -> str:
    """Rewrite 百分之三十 / 十二点五亿 style numerals into ASCII digits.

    Only converts forms that are unambiguously numerals, so ordinary words such
    as 统一 / 一批 / 一定 are left untouched.
    """
    def replace(match: re.Match) -> str:
        token = match.group(0)
        if any(stop in token for stop in _CN_WORD_STOP):
            return token
        if match.group(1):  # 百分之X -> X% (X already numeric)
            value = chinese_numeral_to_int(match.group(1)[3:])
            return f"{value}%" if value is not None else token
        if match.group(3):  # 三成 -> 30%
            value = chinese_numeral_to_int(match.group(3))
            return f"{value * 10}%" if value is not None else token
        value = chinese_numeral_to_int(token)
        return str(value) if value is not None else token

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


def parse_date(text: str | None):
    if not text:
        return None
    text = str(text).strip()
    # Explicit Chinese/ISO forms first, so "2025年7月" keeps its month instead of
    # collapsing to 2025-01-01 when only "%Y" matches.
    for fmt in (
        "%Y年%m月%d日", "%Y年%m月", "%Y年",
        "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m", "%Y/%m", "%Y.%m", "%Y%m%d",
    ):
        candidate = text[: len(fmt) + 4]
        try:
            return datetime.strptime(candidate, fmt)
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(text[: len(fmt) + 2], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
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
)
_DOWN_DIRECTION_TOKENS = (
    "同比下滑", "环比下滑", "同比下降", "环比下降", "大幅下滑", "大幅下降",
    "下降", "下滑", "减少", "降低", "收窄", "亏损", "下跌", "跌至", "降至",
    "跌到", "降到", "缩减", "负增长", "回落", "走低", "恶化", "腰斩",
    "转亏", "由盈转亏", "创新低", "新低", "跌破",
)
_DIRECTION_POLARITY: dict[str, str] = {
    token: "up" for token in _UP_DIRECTION_TOKENS
}
_DIRECTION_POLARITY.update({token: "down" for token in _DOWN_DIRECTION_TOKENS})
# Longest token first at every position, so 负增长/同比下滑 are not re-read as
# 增长/下滑.
_DIRECTION_RE = re.compile(
    "|".join(
        re.escape(token)
        for token in sorted(_DIRECTION_POLARITY, key=len, reverse=True)
    )
)

# Markers that negate a following direction word inside the same clause.
_NEGATION_MARKERS = (
    "未能", "尚未", "没有", "没能", "无法", "不会", "不再", "并非",
    "未", "不", "无", "没",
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


def _direction_window(prepared: str, start: int, width: int = 6) -> str:
    """Text right before a direction token, cut at the previous clause boundary."""
    window = prepared[max(0, start - width):start]
    for index in range(len(window) - 1, -1, -1):
        if window[index] in _CLAUSE_BOUNDARY_CHARS:
            return window[index + 1:]
    return window


def direction_events(text: str) -> list[dict[str, Any]]:
    """Extract direction mentions from text, with negation-aware polarity.

    Each event is ``{"token": ..., "direction": "up"|"down", "index": int}``.
    A negation marker (不/未/没有/无/并非/未能 ...) within 6 characters before
    the token and inside the same clause flips the polarity, so "未能增长" is
    ``down`` and "并未下滑" is ``up``.  Phrases such as 不仅/不断/未来 are not
    treated as negations.  Events under an uncertainty marker (未必/或许) are
    dropped because the direction cannot be decided deterministically.
    """
    prepared = _prepare_direction_text(text)
    events: list[dict[str, Any]] = []
    for match in _DIRECTION_RE.finditer(prepared):
        token = match.group(0)
        window = _direction_window(prepared, match.start())
        if any(marker in window for marker in _UNCERTAIN_MARKERS):
            continue
        direction = _DIRECTION_POLARITY[token]
        negated = any(marker in window for marker in _NEGATION_MARKERS)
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
    """Return "up", "down" or "neutral" for the single direction stated in text.

    A text that mentions both directions (e.g. "营收增长、利润下降") collapses
    to "neutral": the deterministic conflict check must not fire on it.
    """
    directions = {str(event["direction"]) for event in direction_events(text)}
    if len(directions) == 1:
        return directions.pop()
    return "neutral"


def direction_conflict(claim_text: str, quote: str) -> tuple[str, str] | None:
    """Return ``(claim_direction, quote_direction)`` when they deterministically conflict.

    Both sides must state a single direction and the directions must be
    opposite ("增至" vs "降至", or "增长" vs "下降").  Missing, mixed or
    uncertain directions return ``None`` and are left to the semantic verifier.
    """
    claim_direction = direction_of(claim_text)
    quote_direction = direction_of(quote)
    if (
        claim_direction in ("up", "down")
        and quote_direction in ("up", "down")
        and claim_direction != quote_direction
    ):
        return claim_direction, quote_direction
    return None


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
