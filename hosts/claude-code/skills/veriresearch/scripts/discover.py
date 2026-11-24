"""Source discovery: DuckDuckGo HTML, Bing RSS, or a manual URL list."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import util  # noqa: E402

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)


class _ResultParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._in_link = False
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() != "a":
            return
        attrs_dict = {key.lower(): (value or "") for key, value in attrs}
        classes = attrs_dict.get("class", "")
        if "result__a" in classes and attrs_dict.get("href"):
            self._current = {"url": attrs_dict["href"], "title": ""}
            self._in_link = True
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._in_link and self._current is not None:
            title = " ".join("".join(self._text).split()).strip()
            self._current["title"] = title
            self.results.append(self._current)
            self._current = None
            self._in_link = False
            self._text = []


def _decode_ddg_url(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    parsed = urllib.parse.urlparse(url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        query = urllib.parse.parse_qs(parsed.query)
        if "uddg" in query and query["uddg"]:
            return urllib.parse.unquote(query["uddg"][0])
    return url


def ddg_search(query: str, max_results: int = 10, timeout: int = 30) -> list[dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8", errors="replace")
    parser = _ResultParser()
    parser.feed(body)
    results: list[dict[str, str]] = []
    seen = set()
    for item in parser.results:
        link = _decode_ddg_url(item["url"])
        if not link.startswith(("http://", "https://")):
            continue
        if link in seen:
            continue
        seen.add(link)
        results.append({"title": item["title"], "url": link})
        if len(results) >= max_results:
            break
    return results


def bing_rss(query: str, max_results: int = 10, timeout: int = 30) -> list[dict[str, str]]:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({
        "q": query, "format": "rss", "count": max_results,
    })
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    root = ET.fromstring(body)
    results: list[dict[str, str]] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if link.startswith(("http://", "https://")):
            results.append({"title": html.unescape(title), "url": link})
        if len(results) >= max_results:
            break
    return results


def manual_urls(path: str | Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            title, url = line.split("\t", 1)
        elif re.match(r"^https?://", line):
            title, url = "", line
        else:
            continue
        rows.append({"title": title.strip(), "url": url.strip()})
    return rows


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"\s+", "", text or "").lower()
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[index:index + 2] for index in range(len(cleaned) - 1)}


def query_relevance(results: list[dict[str, str]], query: str) -> float:
    """How much of the query actually shows up in the returned titles/URLs.

    Search engines answer a query they cannot satisfy with something generic
    (a homepage, an encyclopedia entry).  Reporting those as a successful
    discovery is worse than failing: the user will fetch irrelevant pages and
    write a report on top of them.  0..1, higher is better.
    """
    tokens = [token for token in re.split(r"[\s,，、;；]+", query or "") if token.strip()]
    if not tokens:
        return 0.0
    haystack = " ".join(
        f"{row.get('title') or ''} {row.get('url') or ''}" for row in results
    ).lower()
    matched = 0
    for token in tokens:
        grams = _bigrams(token)
        if not grams:
            continue
        if token.lower() in haystack:
            matched += 1
            continue
        coverage = len({gram for gram in grams if gram in haystack}) / len(grams)
        if coverage >= 0.5:
            matched += 1
    return round(matched / len(tokens), 4)


WEAK_SEARCH_RELEVANCE = 0.5


def search(query: str, max_results: int = 10, timeout: int = 30) -> dict[str, Any]:
    """Run the available search backends and describe the result honestly."""
    errors: list[str] = []
    rows: list[dict[str, str]] = []
    engine = ""
    for name, fn in (("duckduckgo", ddg_search), ("bing-rss", bing_rss)):
        try:
            rows = fn(query, max_results=max_results, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            continue
        if rows:
            engine = name
            break
    relevance = query_relevance(rows, query) if rows else 0.0
    return {
        "engine": engine,
        "urls": rows,
        "relevance": relevance,
        "errors": errors,
        "weak": bool(rows) and relevance < WEAK_SEARCH_RELEVANCE,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Discover source URLs.")
    parser.add_argument("--query", default=None)
    parser.add_argument("--manual", default=None, help="Text file: URL per line, or title<TAB>URL.")
    parser.add_argument("--out", required=True)
    parser.add_argument("--max", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--allow-weak-search", action="store_true",
                        help="Accept search results even if they look unrelated to the query.")
    args = parser.parse_args(argv)

    results: list[dict[str, str]] = []
    if args.manual:
        results = manual_urls(args.manual)
        info = {"engine": "manual", "relevance": None, "errors": [], "weak": False}
    elif args.query:
        info = search(args.query, max_results=args.max, timeout=args.timeout)
        results = info["urls"]
        for error in info.get("errors") or []:
            print("  " + error, file=sys.stderr)
        if not results:
            print("search failed; use --manual with a URL list", file=sys.stderr)
            return 2
        if info["weak"] and not args.allow_weak_search:
            print(
                "search returned results that do not match the query "
                f"(relevance={info['relevance']}, engine={info['engine']}).\n"
                "Refusing to pretend this is a usable source list. "
                "Prepare URLs yourself and use --manual, or pass --allow-weak-search.",
                file=sys.stderr,
            )
            payload = {
                "query": args.query,
                "engine": info["engine"],
                "relevance": info["relevance"],
                "weak": True,
                "urls": results,
            }
            util.write_json(Path(args.out), payload)
            return 2
    else:
        parser.error("provide --query or --manual")

    payload = {
        "query": args.query or "",
        "engine": info.get("engine"),
        "relevance": info.get("relevance"),
        "urls": results,
    }
    util.write_json(Path(args.out), payload)
    print(json.dumps({
        "out": str(args.out),
        "count": len(results),
        "engine": info.get("engine"),
        "relevance": info.get("relevance"),
    }, ensure_ascii=False, indent=2))
    return 0 if results else 2


if __name__ == "__main__":
    raise SystemExit(main())
