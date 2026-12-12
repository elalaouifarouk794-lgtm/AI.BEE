"""Web search helpers.

Bing's RSS endpoint is used first (no API key, no captcha from most IPs); the
Wikipedia API is the fallback. Results are plain dicts so they can be logged and
rendered by the UI.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET

import httpx

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _strip_html(fragment: str) -> str:
    fragment = re.sub(r"(?s)<(script|style).*?</\1>", " ", fragment)
    fragment = re.sub(r"(?s)<[^>]+>", " ", fragment)
    return html.unescape(re.sub(r"\s+", " ", fragment)).strip()


def parse_rss(xml_text: str) -> list[dict]:
    """Parse a Bing/RSS search feed into {title, url, snippet} dicts."""
    root = ET.fromstring(xml_text)
    results: list[dict] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        snippet = _strip_html(item.findtext("description") or "")
        if title and link:
            results.append({"title": title, "url": link, "snippet": snippet})
    return results


async def web_search(query: str, num_results: int = 5) -> list[dict]:
    query = (query or "").strip()
    if not query:
        raise ValueError("query must not be empty")
    try:
        limit = max(1, min(int(num_results), 10))
    except (TypeError, ValueError):
        limit = 5

    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"},
        ) as client:
            resp = await client.get(
                "https://www.bing.com/search",
                params={"q": query, "format": "rss", "count": 10, "mkt": "en-US", "setlang": "en"},
            )
            resp.raise_for_status()
            items = parse_rss(resp.text)
        if items:
            return items[:limit]
    except Exception:
        pass  # fall through to Wikipedia

    # Fallback: Wikipedia's public search API (always keyless).
    try:
        async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "format": "json",
                    "srlimit": limit,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        hits = []
        for row in data.get("query", {}).get("search", []):
            title = row.get("title", "")
            hits.append(
                {
                    "title": title,
                    "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
                    "snippet": _strip_html(row.get("snippet", "")),
                }
            )
        return hits[:limit]
    except Exception as exc:
        raise RuntimeError(f"Search failed: {exc}") from exc