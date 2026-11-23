"""Assemble the daily data pack: everything the forecaster is allowed to see.

The pack is JSON, saved under logs/packs/<bar_date>.json, so every forecast
can be reproduced from exactly the inputs it was given.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gpmate2.config import SETTINGS, Settings
from gpmate2.data import calendar as cal
from gpmate2.data import fred, news, yahoo
from gpmate2.data.cot import CotCache
from gpmate2.data.features import price_structure
from gpmate2.data.mt5 import MT5Session, holding_cost
from gpmate2.universe import UNIVERSE, Instrument

LOGGER = logging.getLogger(__name__)


def _curve(session: MT5Session, inst: Instrument, close: float) -> dict[str, Any] | None:
    if not inst.futures_prefix:
        return None
    try:
        curve = session.futures_curve(inst.futures_prefix)
    except Exception as exc:  # pragma: no cover - broker quirks
        LOGGER.warning("futures curve %s failed: %s", inst.symbol, exc)
        return None
    if not curve or not close:
        return None
    near = curve["near"]
    out = {"near_contract": near["symbol"], "near_expires": near["expires"], "near_minus_spot_pct": round(100 * (near["bid"] - close) / close, 3)}
    if curve.get("next"):
        nxt = curve["next"]
        out.update(next_contract=nxt["symbol"], next_minus_near_pct=round(100 * (nxt["bid"] - near["bid"]) / near["bid"], 3))
        out["structure"] = "BACKWARDATION" if nxt["bid"] < near["bid"] else "CONTANGO"
    return out


def build_instrument(session: MT5Session, inst: Instrument, settings: Settings, cot: CotCache, events: list[dict[str, Any]], headlines: dict[str, list[dict[str, Any]]], now: datetime) -> dict[str, Any]:
    bars = session.confirmed_d1(inst.symbol, settings.universe_bars)
    structure = price_structure(bars)
    spec = session.symbol_spec(inst.symbol)
    cost = holding_cost(spec, structure["atr14"], settings.horizon_days)
    return {
        "symbol": inst.symbol,
        "cluster": inst.cluster,
        "kind": inst.kind,
        "bar_date": structure["bar_date"],
        "price": structure,
        "costs": {
            "spread_pct": spec["spread_pct"],
            "swap_long_per_day": spec["swap_long"],
            "swap_short_per_day": spec["swap_short"],
            "swap_mode": spec["swap_mode"],
            **asdict(cost),
            "note": f"hold_*_atr = spread + {settings.horizon_days} trading days of negative swap, in ATR units",
        },
        "tradeable": spec["trade_mode"] == 4,
        "positioning_cot": cot.legs_for(inst),
        "term_structure": _curve(session, inst, structure["close"]),
        "events_next_72h": cal.upcoming(events, inst.currencies, hours=72, now=now),
        "headlines": news.headlines_for(inst, headlines),
    }


def build_macro(settings: Settings, events: list[dict[str, Any]], headlines: dict[str, list[dict[str, Any]]], now: datetime) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    fred_data, w1 = fred.macro_series(settings.fred_api_key)
    yahoo_data, w2 = yahoo.market_snapshots()
    warnings += w1 + w2
    macro = {
        "rates": {k: v for k, v in {**{k: fred_data.get(k) for k in ("us2y", "us10y_close", "real10y", "breakeven10y")}, **{k: yahoo_data.get(k) for k in ("us5y", "us10y", "us30y")}}.items() if v},
        "policy_rates": {k: fred_data[k] for k in ("sofr", "ecb_deposit", "sonia") if k in fred_data},
        "risk_appetite": {k: v for k, v in {**{k: yahoo_data.get(k) for k in ("vix", "vix3m", "vix_term")}, "hy_spread": fred_data.get("hy_spread")}.items() if v},
        "dollar": {k: v for k, v in {"dxy": yahoo_data.get("dxy"), "dxy_broad_fed": fred_data.get("dxy_broad")}.items() if v},
        "growth_proxies": {k: v for k, v in {"copper": yahoo_data.get("copper")}.items() if v},
        "calendar_high_impact_next_7d": cal.upcoming(events, {"USD", "EUR", "JPY", "GBP", "AUD", "NZD", "CAD", "CHF"}, hours=24 * 7, now=now, min_impact="high"),
        "headlines": news.macro_headlines(headlines),
        "field_notes": "chg_5 / chg_20 = change over the last 5 / 20 observations; yields and spreads in percentage points.",
    }
    if "us2y" in fred_data and "us10y_close" in fred_data:
        macro["rates"]["curve_2s10s"] = {"value": round(fred_data["us10y_close"]["value"] - fred_data["us2y"]["value"], 3), "what": "10y minus 2y, pp"}
    return macro, warnings


def build_pack(session: MT5Session, settings: Settings = SETTINGS, now: datetime | None = None, instruments: tuple[Instrument, ...] = UNIVERSE) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    events = cal.fetch_events()
    headlines = news.fetch_all(now=now)
    macro, warnings = build_macro(settings, events, headlines, now)
    cot = CotCache()
    rows: dict[str, Any] = {}
    for inst in instruments:
        try:
            rows[inst.symbol] = build_instrument(session, inst, settings, cot, events, headlines, now)
        except Exception as exc:
            LOGGER.exception("instrument %s failed", inst.symbol)
            warnings.append(f"{inst.symbol}: {exc}")
    bar_dates = sorted({r["bar_date"] for r in rows.values()})
    return {
        "as_of_bar": bar_dates[-1] if bar_dates else None,
        "generated_utc": now.isoformat(),
        "horizon_days": settings.horizon_days,
        "macro": macro,
        "instruments": rows,
        "warnings": warnings,
    }


def save_pack(pack: dict[str, Any], log_dir: Path) -> Path:
    folder = log_dir / "packs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{pack.get('as_of_bar') or 'unknown'}.json"
    path.write_text(json.dumps(pack, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return path


def load_pack(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
