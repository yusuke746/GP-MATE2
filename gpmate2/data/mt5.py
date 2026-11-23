"""MetaTrader 5 access: confirmed D1 bars, symbol specs, swaps, futures curves.

Every function takes an open :class:`MT5Session`; nothing here places orders.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from gpmate2.config import SETTINGS, Settings

try:  # the package only exists on Windows with a terminal installed
    import MetaTrader5 as mt5  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    mt5 = None

LOGGER = logging.getLogger(__name__)
SECONDS_PER_DAY = 86_400

# ENUM_SYMBOL_SWAP_MODE. XM reports 0 for FX symbols while charging points, so
# 0 is treated like POINTS.
SWAP_POINTS = {0, 1}
SWAP_CURRENCY_PER_LOT = {2, 3, 4}
SWAP_ANNUAL_PERCENT = {5, 6}


class MT5Session:
    """Context manager around initialize/login/shutdown."""

    def __init__(self, settings: Settings = SETTINGS) -> None:
        self._s = settings

    def __enter__(self) -> "MT5Session":
        if mt5 is None:
            raise RuntimeError("MetaTrader5 package not available")
        kwargs: dict[str, Any] = {}
        if self._s.mt5_path:
            kwargs["path"] = self._s.mt5_path
        if self._s.mt5_login:
            kwargs.update(login=self._s.mt5_login, password=self._s.mt5_password, server=self._s.mt5_server)
        if not mt5.initialize(**kwargs):
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            mt5.shutdown()
        except Exception:  # pragma: no cover
            pass

    # ------------------------------------------------------------------ bars
    def confirmed_d1(self, symbol: str, count: int) -> pd.DataFrame:
        """Completed daily bars, oldest first, with a ``date`` column (YYYY-MM-DD).

        The forming bar is dropped by comparing its open time with the last
        tick time (both on the server clock).
        """
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"symbol_select({symbol}) failed: {mt5.last_error()}")
        # A symbol selected for the first time serves stale history until the
        # terminal has synced it (JPY crosses answered with September bars on
        # 2026-11-23); retry while the last bar is far behind the last tick.
        frame = None
        now_server = None
        last_open = 0
        for attempt in range(4):
            rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_D1, 0, count + 1)
            if rates is None or len(rates) == 0:
                # "Terminal: Call failed" on the first request after selection (OILCash# 2026-11-24)
                if attempt < 3:
                    LOGGER.info("%s no bars yet (%s); retrying", symbol, mt5.last_error())
                    time.sleep(2.0)
                    continue
                raise RuntimeError(f"no D1 bars for {symbol}: {mt5.last_error()}")
            frame = pd.DataFrame(rates)
            tick = mt5.symbol_info_tick(symbol)
            now_server = int(tick.time) if tick is not None and tick.time else None
            last_open = int(frame["time"].iloc[-1])
            if now_server is None or now_server - last_open < 4 * SECONDS_PER_DAY:
                break
            LOGGER.info("%s history behind by %.1f days; waiting for sync (attempt %d)", symbol, (now_server - last_open) / SECONDS_PER_DAY, attempt + 1)
            time.sleep(2.0)
        if now_server is None or now_server < last_open + SECONDS_PER_DAY:
            frame = frame.iloc[:-1]
        frame = frame.tail(count).copy()
        frame["date"] = pd.to_datetime(frame["time"], unit="s").dt.strftime("%Y-%m-%d")
        frame = frame.drop_duplicates("date", keep="last").reset_index(drop=True)
        return frame[["date", "open", "high", "low", "close", "tick_volume", "spread"]]

    # ------------------------------------------------------------------ specs
    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"symbol_info({symbol}) is None")
        mt5.symbol_select(symbol, True)
        tick = mt5.symbol_info_tick(symbol)
        bid = float(tick.bid) if tick else 0.0
        ask = float(tick.ask) if tick else 0.0
        mid = (bid + ask) / 2 if bid and ask else 0.0
        return {
            "symbol": symbol,
            "bid": bid,
            "ask": ask,
            "spread_pct": round(100.0 * (ask - bid) / mid, 4) if mid else None,
            "digits": int(info.digits),
            "point": float(info.point),
            "contract_size": float(info.trade_contract_size),
            "volume_min": float(info.volume_min),
            "volume_step": float(info.volume_step),
            "swap_mode": int(info.swap_mode),
            "swap_long": float(info.swap_long),
            "swap_short": float(info.swap_short),
            "swap_rollover3days": int(getattr(info, "swap_rollover3days", 3)),
            "currency_profit": str(info.currency_profit),
            "currency_margin": str(info.currency_margin),
            "trade_mode": int(info.trade_mode),
            "path": str(info.path),
            "expiration_time": int(getattr(info, "expiration_time", 0) or 0),
        }

    def futures_curve(self, prefix: str) -> dict[str, Any] | None:
        """Nearest two listed futures for ``prefix`` (e.g. 'BRENT-') with bids."""
        if not prefix:
            return None
        found = []
        for info in mt5.symbols_get(group=f"{prefix}*") or []:
            if info.name.startswith(prefix) and "Futures" in info.path:
                mt5.symbol_select(info.name, True)
                tick = mt5.symbol_info_tick(info.name)
                if not tick or not tick.bid:  # first tick after selection can be empty
                    time.sleep(0.5)
                    tick = mt5.symbol_info_tick(info.name)
                bid = float(tick.bid) if tick and tick.bid else None
                exp = int(getattr(info, "expiration_time", 0) or 0)
                if bid and exp:
                    found.append({"symbol": info.name, "bid": bid, "expires": datetime.fromtimestamp(exp, tz=UTC).strftime("%Y-%m-%d")})
        if not found:
            return None
        found.sort(key=lambda row: row["expires"])
        return {"near": found[0], "next": found[1] if len(found) > 1 else None}

    def closes_since(self, symbol: str, start_date: str, max_bars: int = 400) -> pd.Series:
        """Confirmed D1 closes indexed by date string, from ``start_date`` on (for scoring)."""
        frame = self.confirmed_d1(symbol, max_bars)
        frame = frame[frame["date"] >= start_date]
        return pd.Series(frame["close"].astype(float).values, index=frame["date"].values)


# ---------------------------------------------------------------------- swaps
def swap_price_per_day(spec: dict[str, Any], side: str) -> float | None:
    """Daily swap for one unit of the underlying, in price units (negative = cost).

    Points modes: swap x point. Currency-per-lot modes: swap / contract size,
    assuming the margin currency is the quote currency (true for XM's index
    and FX CFDs). Annual-percent modes: price x pct / 100 / 360.
    """
    swap = float(spec["swap_long"] if side == "long" else spec["swap_short"])
    mode = int(spec.get("swap_mode", 0))
    if mode in SWAP_POINTS:
        return swap * float(spec["point"])
    if mode in SWAP_CURRENCY_PER_LOT:
        contract = float(spec.get("contract_size") or 0)
        return swap / contract if contract else None
    if mode in SWAP_ANNUAL_PERCENT:
        mid = (float(spec.get("bid") or 0) + float(spec.get("ask") or 0)) / 2
        return mid * swap / 100.0 / 360.0 if mid else None
    return None


@dataclass(frozen=True)
class HoldingCost:
    spread_atr: float | None
    swap_long_atr_per_day: float | None
    swap_short_atr_per_day: float | None
    hold_long_atr: float | None  # spread + horizon days of swap, in ATR
    hold_short_atr: float | None


def holding_cost(spec: dict[str, Any], atr: float, horizon_days: int) -> HoldingCost:
    """Round-trip cost of a ``horizon_days`` hold in ATR units, per side."""
    if not atr or atr <= 0:
        return HoldingCost(None, None, None, None, None)
    spread = (float(spec.get("ask") or 0) - float(spec.get("bid") or 0)) / atr if spec.get("bid") else None
    # ~7 calendar-days of swap per 5 trading days (triple-swap day included).
    calendar_days = horizon_days * 7 / 5
    out: dict[str, float | None] = {}
    for side in ("long", "short"):
        per_day = swap_price_per_day(spec, side)
        out[side] = per_day / atr if per_day is not None else None
    def total(side: str) -> float | None:
        if spread is None or out[side] is None:
            return None
        return round(spread + max(0.0, -out[side]) * calendar_days, 3)
    return HoldingCost(
        spread_atr=round(spread, 3) if spread is not None else None,
        swap_long_atr_per_day=round(out["long"], 4) if out["long"] is not None else None,
        swap_short_atr_per_day=round(out["short"], 4) if out["short"] is not None else None,
        hold_long_atr=total("long"),
        hold_short_atr=total("short"),
    )
