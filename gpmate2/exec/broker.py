"""Thin MetaTrader 5 trading wrappers: account, positions, market orders, deal history.

Everything is tagged with MAGIC so the engine only ever touches its own
positions. Functions raise on hard failures and return plain dicts otherwise.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

try:  # pragma: no cover - Windows only
    import MetaTrader5 as mt5  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    mt5 = None

LOGGER = logging.getLogger(__name__)
MAGIC = 220011
DEVIATION_POINTS = 50
RETCODE_DONE = 10009
RETCODE_DONE_PARTIAL = 10010
RETCODE_MARKET_CLOSED = 10018
DEAL_REASONS = {0: "client", 1: "mobile", 2: "web", 3: "expert", 4: "sl", 5: "tp", 6: "stop_out", 7: "rollover", 8: "vmargin", 9: "split"}


def account() -> dict[str, Any]:
    info = mt5.account_info()
    if info is None:
        raise RuntimeError(f"account_info failed: {mt5.last_error()}")
    return {"login": int(info.login), "currency": str(info.currency), "balance": float(info.balance), "equity": float(info.equity), "margin_free": float(info.margin_free), "leverage": int(info.leverage), "trade_allowed": bool(info.trade_allowed)}


def _side(position_type: int) -> str:
    return "long" if position_type == mt5.POSITION_TYPE_BUY else "short"


def open_positions(magic: int = MAGIC) -> list[dict[str, Any]]:
    out = []
    for pos in mt5.positions_get() or []:
        if int(pos.magic) != magic:
            continue
        out.append({"ticket": int(pos.ticket), "symbol": str(pos.symbol), "side": _side(int(pos.type)), "volume": float(pos.volume), "price_open": float(pos.price_open), "sl": float(pos.sl), "tp": float(pos.tp), "profit": float(pos.profit), "swap": float(pos.swap), "time_utc": datetime.fromtimestamp(int(pos.time), tz=UTC).isoformat(), "comment": str(pos.comment)})
    return out


def risk_per_lot(symbol: str, side: str, stop_distance: float) -> float | None:
    """Loss in account currency for 1.0 lot if price moves ``stop_distance`` against the position."""
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None or not tick.ask:
        return None
    volume = float(info.volume_min)
    if side == "long":
        loss = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, symbol, volume, float(tick.ask), float(tick.ask) - stop_distance)
    else:
        loss = mt5.order_calc_profit(mt5.ORDER_TYPE_SELL, symbol, volume, float(tick.bid), float(tick.bid) + stop_distance)
    if loss is None:
        LOGGER.warning("order_calc_profit %s failed: %s", symbol, mt5.last_error())
        return None
    return abs(float(loss)) / volume


def _filling(info: Any) -> int:
    flags = int(info.filling_mode)
    if flags & 2:  # SYMBOL_FILLING_IOC
        return mt5.ORDER_FILLING_IOC
    if flags & 1:  # SYMBOL_FILLING_FOK
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


def _result(result: Any) -> dict[str, Any]:
    if result is None:
        return {"ok": False, "retcode": None, "comment": f"order_send returned None: {mt5.last_error()}"}
    return {
        "ok": int(result.retcode) in (RETCODE_DONE, RETCODE_DONE_PARTIAL),
        "retcode": int(result.retcode),
        "comment": str(result.comment),
        "deal": int(result.deal),
        "order": int(result.order),
        "price": float(result.price),
        "volume": float(result.volume),
    }


def market_order(symbol: str, side: str, volume: float, sl: float | None, comment: str, magic: int = MAGIC, dry_run: bool = False) -> dict[str, Any]:
    """Open a market position with an optional stop loss. ``dry_run`` only runs order_check."""
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        raise RuntimeError(f"no symbol info for {symbol}")
    mt5.symbol_select(symbol, True)
    is_buy = side == "long"
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(volume),
        "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
        "price": float(tick.ask if is_buy else tick.bid),
        "sl": round(float(sl), int(info.digits)) if sl else 0.0,
        "tp": 0.0,
        "deviation": DEVIATION_POINTS,
        "magic": magic,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling(info),
    }
    check = mt5.order_check(request)
    if check is None or int(check.retcode) != 0:
        return {"ok": False, "retcode": int(check.retcode) if check else None, "comment": f"order_check: {check.comment if check else mt5.last_error()}", "request": request}
    if dry_run:
        return {"ok": True, "dry_run": True, "retcode": 0, "comment": "order_check passed", "price": request["price"], "volume": volume, "margin": float(check.margin), "request": request}
    out = _result(mt5.order_send(request))
    out["request"] = request
    return out


def close_position(position: dict[str, Any], comment: str, magic: int = MAGIC, dry_run: bool = False) -> dict[str, Any]:
    symbol = position["symbol"]
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        raise RuntimeError(f"no symbol info for {symbol}")
    closing_buy = position["side"] == "short"
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": int(position["ticket"]),
        "symbol": symbol,
        "volume": float(position["volume"]),
        "type": mt5.ORDER_TYPE_BUY if closing_buy else mt5.ORDER_TYPE_SELL,
        "price": float(tick.ask if closing_buy else tick.bid),
        "deviation": DEVIATION_POINTS,
        "magic": magic,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling(info),
    }
    check = mt5.order_check(request)
    if check is None or int(check.retcode) != 0:
        return {"ok": False, "retcode": int(check.retcode) if check else None, "comment": f"order_check: {check.comment if check else mt5.last_error()}"}
    if dry_run:
        return {"ok": True, "dry_run": True, "retcode": 0, "comment": "order_check passed", "price": request["price"], "volume": request["volume"]}
    return _result(mt5.order_send(request))


def position_deals(ticket: int) -> list[dict[str, Any]]:
    """Every deal of one position (entry, partial closes, final close) with the close reason."""
    out = []
    for deal in mt5.history_deals_get(position=int(ticket)) or []:
        out.append({
            "deal": int(deal.ticket),
            "time_utc": datetime.fromtimestamp(int(deal.time), tz=UTC).isoformat(),
            "entry": "in" if int(deal.entry) == mt5.DEAL_ENTRY_IN else "out" if int(deal.entry) == mt5.DEAL_ENTRY_OUT else str(int(deal.entry)),
            "price": float(deal.price),
            "volume": float(deal.volume),
            "profit": float(deal.profit),
            "swap": float(deal.swap),
            "commission": float(deal.commission),
            "reason": DEAL_REASONS.get(int(deal.reason), str(int(deal.reason))),
        })
    return out


def ensure_history(days: int = 60) -> None:
    """Deal history needs a time window request once per connection before position= lookups work."""
    now = datetime.now(UTC)
    mt5.history_deals_get(now - timedelta(days=days), now + timedelta(days=1))
