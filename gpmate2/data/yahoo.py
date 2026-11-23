"""Same-day quotes from Yahoo's chart endpoint: yields, VIX term, DXY, copper."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

import requests

from gpmate2.data.fred import snapshot

LOGGER = logging.getLogger(__name__)
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
HEADERS = {"User-Agent": "Mozilla/5.0 (GP-MATE2 data)"}
TIMEOUT = 15

SYMBOLS: dict[str, tuple[str, str]] = {
    "us5y": ("^FVX", "US 5-year yield, % (live)"),
    "us10y": ("^TNX", "US 10-year yield, % (live)"),
    "us30y": ("^TYX", "US 30-year yield, % (live)"),
    "vix": ("^VIX", "VIX spot"),
    "vix3m": ("^VIX3M", "VIX 3-month"),
    "dxy": ("DX-Y.NYB", "US dollar index DXY"),
    "copper": ("HG=F", "Copper futures, USD/lb (growth / AUD, CAD proxy)"),
}


def chart(symbol: str, range_: str = "3mo") -> dict[str, Any] | None:
    try:
        response = requests.get(URL.format(symbol=requests.utils.quote(symbol, safe="")), params={"range": range_, "interval": "1d"}, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
    except Exception as exc:
        LOGGER.warning("yahoo %s failed: %s", symbol, exc)
        return None
    closes = result.get("indicators", {}).get("quote", [{}])[0].get("close") or []
    points: dict[date, float] = {}
    for ts, close in zip(result.get("timestamp") or [], closes):
        if close is not None:
            points[datetime.fromtimestamp(int(ts), tz=UTC).date()] = float(close)
    meta = result.get("meta", {})
    return {"points": sorted(points.items()), "live": meta.get("regularMarketPrice"), "live_time": meta.get("regularMarketTime")}


def quote_snapshot(symbol: str, now: datetime | None = None) -> dict[str, Any] | None:
    data = chart(symbol)
    if not data:
        return None
    snap = snapshot(data["points"])
    if snap is None:
        return None
    live, live_time = data.get("live"), data.get("live_time")
    if live is not None and live_time:
        now = now or datetime.now(UTC)
        snap["value"] = float(live)
        snap["as_of"] = datetime.fromtimestamp(int(live_time), tz=UTC).isoformat()
        snap["age_hours"] = round((now - datetime.fromtimestamp(int(live_time), tz=UTC)).total_seconds() / 3600, 1)
    return snap


def market_snapshots(symbols: dict[str, tuple[str, str]] = SYMBOLS) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    warnings: list[str] = []
    for key, (symbol, description) in symbols.items():
        snap = quote_snapshot(symbol)
        if snap is None:
            warnings.append(f"yahoo:{symbol} unavailable")
            continue
        snap["what"] = description
        out[key] = snap
    if "vix" in out and "vix3m" in out and out["vix3m"]["value"]:
        ratio = out["vix"]["value"] / out["vix3m"]["value"]
        out["vix_term"] = {"value": round(ratio, 3), "what": "VIX / VIX3M; > 1.0 = backwardation (acute stress)"}
    return out, warnings
