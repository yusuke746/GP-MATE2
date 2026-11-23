"""Economic calendar (ForexFactory weekly XML, times in UTC)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from xml.etree import ElementTree

import requests

LOGGER = logging.getLogger(__name__)
URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
HEADERS = {"User-Agent": "Mozilla/5.0 (GP-MATE2 data)"}
TIMEOUT = 20


def fetch_xml(url: str = URL) -> str | None:
    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        return response.text
    except Exception as exc:
        LOGGER.warning("calendar %s failed: %s", url, exc)
        return None


def parse_events(xml_text: str) -> list[dict[str, Any]]:
    root = ElementTree.fromstring(xml_text)
    events = []
    for node in root.findall(".//event"):
        when = None
        date_text, time_text = (node.findtext("date") or "").strip(), (node.findtext("time") or "").strip()
        for fmt in ("%m-%d-%Y %I:%M%p", "%m-%d-%Y %H:%M"):
            try:
                when = datetime.strptime(f"{date_text} {time_text}", fmt).replace(tzinfo=UTC)
                break
            except ValueError:
                continue
        events.append(
            {
                "title": (node.findtext("title") or "").strip(),
                "currency": (node.findtext("country") or node.findtext("currency") or "").strip().upper(),
                "impact": (node.findtext("impact") or "").strip().lower(),
                "when_utc": when,
                "forecast": (node.findtext("forecast") or "").strip(),
                "previous": (node.findtext("previous") or "").strip(),
            }
        )
    return events


def fetch_events() -> list[dict[str, Any]]:
    """This week's events (the feed publishes one week at a time)."""
    text = fetch_xml(URL)
    if not text:
        return []
    try:
        return parse_events(text)
    except ElementTree.ParseError as exc:
        LOGGER.warning("calendar parse failed: %s", exc)
        return []


def _serial(event: dict[str, Any]) -> dict[str, Any]:
    out = dict(event)
    out["when_utc"] = event["when_utc"].isoformat() if event["when_utc"] else None
    return out


def upcoming(events: list[dict[str, Any]], currencies: tuple[str, ...] | set[str], hours: float, now: datetime | None = None, min_impact: str = "medium") -> list[dict[str, Any]]:
    """Events for ``currencies`` in the next ``hours``, medium impact and above by default."""
    now = now or datetime.now(UTC)
    ranks = {"low": 0, "medium": 1, "high": 2, "holiday": 1}
    floor = ranks.get(min_impact, 1)
    out = []
    for event in events:
        when = event["when_utc"]
        if when is None or event["currency"] not in currencies:
            continue
        if now <= when <= now + timedelta(hours=hours) and ranks.get(event["impact"], 0) >= floor:
            out.append(_serial(event))
    return sorted(out, key=lambda e: e["when_utc"])


def high_impact_within(events: list[dict[str, Any]], currencies: tuple[str, ...] | set[str], hours: float, now: datetime | None = None) -> list[dict[str, Any]]:
    return [e for e in upcoming(events, currencies, hours, now, min_impact="high")]
