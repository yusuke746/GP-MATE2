"""FRED daily series: rates, real yields, breakevens, credit spreads, policy rates."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import requests

LOGGER = logging.getLogger(__name__)
BASE_URL = "https://api.stlouisfed.org/fred/series/observations"
TIMEOUT = 20

SERIES: dict[str, tuple[str, str]] = {
    # key: (series_id, description shown to the model)
    "us2y": ("DGS2", "US 2-year Treasury yield, %"),
    "us10y_close": ("DGS10", "US 10-year Treasury yield, % (prior close)"),
    "real10y": ("DFII10", "US 10-year TIPS real yield, %"),
    "breakeven10y": ("T10YIE", "US 10-year breakeven inflation, %"),
    "hy_spread": ("BAMLH0A0HYM2", "ICE BofA US high-yield OAS, % (credit stress)"),
    "vix_close": ("VIXCLS", "VIX close"),
    "dxy_broad": ("DTWEXBGS", "Fed broad dollar index (weekly lag)"),
    "sofr": ("SOFR", "US overnight rate SOFR, %"),
    "ecb_deposit": ("ECBDFR", "ECB deposit facility rate, %"),
    "sonia": ("IUDSOIA", "UK overnight rate SONIA, %"),
}

Point = tuple[date, float]


def fetch_points(series_id: str, api_key: str, limit: int = 120) -> list[Point]:
    """Latest ``limit`` observations, oldest first. Empty on any failure."""
    if not api_key:
        return []
    try:
        response = requests.get(
            BASE_URL,
            params={"series_id": series_id, "api_key": api_key, "file_type": "json", "sort_order": "desc", "limit": limit},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        rows = response.json().get("observations", [])
    except Exception as exc:
        LOGGER.warning("FRED %s failed: %s", series_id, exc)
        return []
    points: list[Point] = []
    for row in rows:
        try:
            points.append((date.fromisoformat(str(row["date"])), float(row["value"])))
        except (KeyError, ValueError, TypeError):
            continue  # '.' placeholders
    points.sort()
    return points


def snapshot(points: list[Point]) -> dict[str, Any] | None:
    """value, as_of and the change over the last 5 / 20 observations."""
    if not points:
        return None
    value = points[-1][1]
    out: dict[str, Any] = {"value": value, "as_of": points[-1][0].isoformat()}
    out["chg_5"] = round(value - points[-6][1], 4) if len(points) > 5 else None
    out["chg_20"] = round(value - points[-21][1], 4) if len(points) > 20 else None
    return out


def macro_series(api_key: str, series: dict[str, tuple[str, str]] = SERIES) -> tuple[dict[str, Any], list[str]]:
    """{key: snapshot + description} for every series that answered, plus warnings."""
    out: dict[str, Any] = {}
    warnings: list[str] = []
    for key, (series_id, description) in series.items():
        snap = snapshot(fetch_points(series_id, api_key))
        if snap is None:
            warnings.append(f"fred:{series_id} unavailable")
            continue
        snap["series"] = series_id
        snap["what"] = description
        out[key] = snap
    return out, warnings
