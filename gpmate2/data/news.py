"""Headlines: Google News queries per cluster plus two FX wires, deduplicated and
matched to instruments by whole-word terms."""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import requests

from gpmate2.universe import MACRO_TERMS, RSS_QUERIES, RSS_STATIC, Instrument

LOGGER = logging.getLogger(__name__)
HEADERS = {"User-Agent": "Mozilla/5.0 (GP-MATE2 news)"}
TIMEOUT = 15
GOOGLE = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
PAUSE_SECONDS = 1.5  # Google answers back-to-back requests with 429
NOISE = ("patent", "ptab", "law360", "mortgage rate", "credit card", "savings account", "stocks to buy", "price target", "recipe", "fed up", "fed. circ",
         "million yen", "billion yen", "trillion yen", "yen (", "signs for", "contract worth")


def _parse_time(text: str) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
    except Exception:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_feed(xml_text: str, source: str) -> list[dict[str, Any]]:
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []
    items = []
    for node in root.findall(".//item"):
        items.append({"title": (node.findtext("title") or "").strip(), "published": _parse_time(node.findtext("pubDate") or ""), "source": source})
    atom = "{http://www.w3.org/2005/Atom}"
    for node in root.findall(f".//{atom}entry"):
        items.append({"title": (node.findtext(f"{atom}title") or "").strip(), "published": _parse_time(node.findtext(f"{atom}updated") or ""), "source": source})
    return [i for i in items if i["title"]]


def fetch_url(url: str, source: str) -> list[dict[str, Any]]:
    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
    except Exception as exc:
        LOGGER.warning("rss %s failed: %s", source, exc)
        return []
    return parse_feed(response.text, source)


def _dedupe_key(title: str) -> str:
    base = re.split(r"\s+[-|]\s+", title)[0].lower()
    return " ".join(re.findall(r"[a-z0-9$%']+", base)[:7])


def fetch_all(hours: int = 36, now: datetime | None = None, pause: float = PAUSE_SECONDS) -> dict[str, list[dict[str, Any]]]:
    """{group: headlines} for every RSS_QUERIES group plus 'wires', newest first."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=hours)
    out: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()

    def keep(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept = []
        for item in sorted(items, key=lambda i: i["published"] or cutoff, reverse=True):
            if item["published"] and item["published"] < cutoff:
                continue
            key = _dedupe_key(item["title"])
            if not key or key in seen or any(n in item["title"].lower() for n in NOISE):
                continue
            seen.add(key)
            kept.append({"title": item["title"], "published": item["published"].isoformat() if item["published"] else None, "source": item["source"]})
        return kept

    for group, queries in RSS_QUERIES.items():
        items: list[dict[str, Any]] = []
        for query in queries:
            items.extend(fetch_url(GOOGLE.format(q=requests.utils.quote(query, safe="")), f"google:{group}"))
            time.sleep(pause)
        out[group] = keep(items)
    wires: list[dict[str, Any]] = []
    for url in RSS_STATIC:
        wires.extend(fetch_url(url, url.split("/")[2]))
    out["wires"] = keep(wires)
    return out


def _matches(title: str, terms: tuple[str, ...]) -> int:
    text = title.lower()
    return sum(1 for term in terms if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?:e?s)?(?![a-z0-9])", text))


def headlines_for(inst: Instrument, groups: dict[str, list[dict[str, Any]]], limit: int = 8) -> list[str]:
    """Most relevant recent headlines for one instrument: own cluster feed first, then wires."""
    pool = list(groups.get(inst.cluster, [])) + list(groups.get("wires", []))
    scored = [(_matches(h["title"], inst.news_terms), i, h) for i, h in enumerate(pool)]
    picked = [h for score, _, h in sorted(scored, key=lambda t: (-t[0], t[1])) if score > 0][:limit]
    return [f"{h['title']} ({(h['published'] or '')[:10]})" for h in picked]


def macro_headlines(groups: dict[str, list[dict[str, Any]]], limit: int = 12) -> list[str]:
    pool = list(groups.get("macro", [])) + list(groups.get("wires", []))
    scored = [(_matches(h["title"], MACRO_TERMS), i, h) for i, h in enumerate(pool)]
    picked = [h for score, _, h in sorted(scored, key=lambda t: (-t[0], t[1])) if score > 0][:limit]
    return [f"{h['title']} ({(h['published'] or '')[:10]})" for h in picked]
