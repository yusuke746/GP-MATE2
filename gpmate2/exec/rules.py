"""Pure portfolio rules: who to enter, who to exit, how big. No I/O, fully testable.

Agreed design (2026-11-23): long and short, 0.5% risk per position, 2% per
correlation cluster, 8% total, disaster stop 3 ATR, 10 trading-day hold or
exit on probability flip, no new entries within 24h of a high-impact event,
against the 50-day trend only with confidence >= 0.70, skip when the expected
edge does not clear 3x the holding cost, pause new entries at -10% on the month.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from gpmate2.universe import by_symbol


@dataclass(frozen=True)
class Limits:
    risk_per_position: float = 0.005
    risk_per_cluster: float = 0.02
    risk_total: float = 0.08
    entry_threshold: float = 0.15  # |p - 0.5| needed to open
    stop_atr: float = 3.0
    hold_days: int = 10  # completed D1 bars after the forecast bar
    flip_margin: float = 0.05  # long exits when p <= 0.45, short when p >= 0.55
    event_block_hours: float = 24.0
    counter_trend_min_confidence: float = 0.70
    min_edge_multiple: float = 3.0  # expected edge must be >= this x holding cost
    typical_move_atr: float = 2.0  # mean absolute 10-day move used for the edge estimate
    min_lot_tolerance: float = 1.5  # accept volume_min when its risk is <= this x target
    monthly_pause_dd: float = 0.10


def load_limits() -> Limits:
    """Defaults, with optional overrides from the environment (GP2_RISK_PER_POSITION, GP2_ENTRY_THRESHOLD)."""
    overrides: dict[str, float] = {}
    for env, field in (("GP2_RISK_PER_POSITION", "risk_per_position"), ("GP2_ENTRY_THRESHOLD", "entry_threshold")):
        raw = os.getenv(env, "").strip()
        if raw:
            try:
                overrides[field] = float(raw)
            except ValueError:
                pass
    return replace(Limits(), **overrides) if overrides else Limits()


def direction(p_up: float, threshold: float) -> str | None:
    if p_up - 0.5 >= threshold:
        return "long"
    if 0.5 - p_up >= threshold:
        return "short"
    return None


def expected_edge_atr(p_up: float, typical_move_atr: float) -> float:
    """Expected signed 10-day move in ATR if the direction is taken: |2p-1| x typical move."""
    return abs(2 * p_up - 1) * typical_move_atr


@dataclass
class Candidate:
    symbol: str
    cluster: str
    side: str
    p_up: float
    confidence: float
    atr: float
    edge_atr: float
    cost_atr: float
    forecast_id: str
    notes: list[str]


def _event_block(inst_row: dict[str, Any], now: datetime, hours: float) -> str | None:
    for event in inst_row.get("events_next_72h") or []:
        if event.get("impact") != "high" or not event.get("when_utc"):
            continue
        when = datetime.fromisoformat(event["when_utc"])
        if now <= when <= now + timedelta(hours=hours):
            return f"high-impact {event.get('currency')} {event.get('title')} at {event['when_utc'][:16]}"
    return None


def _counter_trend(side: str, trend: str) -> bool:
    return (side == "long" and trend == "DOWN") or (side == "short" and trend == "UP")


def select_candidates(forecasts: list[dict[str, Any]], pack: dict[str, Any], held_symbols: set[str], now: datetime, limits: Limits) -> tuple[list[Candidate], list[tuple[str, str]]]:
    """Forecast rows for today's bar -> ranked candidates and (symbol, reason) rejections.

    Quotas are not applied here (see :func:`apply_quotas`) so the caller can
    log the whole ranked list.
    """
    out: list[Candidate] = []
    rejected: list[tuple[str, str]] = []
    for row in forecasts:
        symbol = str(row["symbol"])
        inst_row = pack["instruments"].get(symbol)
        if not inst_row:
            rejected.append((symbol, "not in pack"))
            continue
        p_up = float(row["p_up_10d"])
        side = direction(p_up, limits.entry_threshold)
        if side is None:
            rejected.append((symbol, f"p={p_up:.2f} inside +/-{limits.entry_threshold:.2f}"))
            continue
        if symbol in held_symbols:
            rejected.append((symbol, "already held"))
            continue
        if not inst_row.get("tradeable", True):
            rejected.append((symbol, "trade_mode not full"))
            continue
        block = _event_block(inst_row, now, limits.event_block_hours)
        if block:
            rejected.append((symbol, block))
            continue
        price = inst_row["price"]
        trend = str(price.get("trend_50d", "UNKNOWN"))
        confidence = float(row.get("confidence") or 0.0)
        if _counter_trend(side, trend) and confidence < limits.counter_trend_min_confidence:
            rejected.append((symbol, f"against 50d trend {trend} with confidence {confidence:.2f}"))
            continue
        cost = inst_row["costs"].get("hold_long_atr" if side == "long" else "hold_short_atr")
        cost = float(cost) if cost is not None else 0.0
        edge = expected_edge_atr(p_up, limits.typical_move_atr)
        if edge < limits.min_edge_multiple * cost:
            rejected.append((symbol, f"edge {edge:.2f} ATR < {limits.min_edge_multiple:.0f}x cost {cost:.2f} ATR"))
            continue
        notes = ["counter-trend"] if _counter_trend(side, trend) else []
        cluster = str(row.get("cluster") or by_symbol(symbol).cluster)
        out.append(Candidate(symbol, cluster, side, p_up, confidence, float(price["atr14"]), edge, cost, str(row.get("id", "")), notes))
    out.sort(key=lambda c: (abs(c.p_up - 0.5), c.confidence), reverse=True)
    return out, rejected


def apply_quotas(candidates: list[Candidate], open_risk_by_cluster: dict[str, float], limits: Limits) -> tuple[list[Candidate], list[tuple[str, str]]]:
    """Greedy fill, best signal first, under the cluster and total caps (risk as fractions of equity)."""
    cluster_risk = dict(open_risk_by_cluster)
    total = sum(cluster_risk.values())
    eps = 1e-9
    accepted: list[Candidate] = []
    rejected: list[tuple[str, str]] = []
    for cand in candidates:
        new_total = total + limits.risk_per_position
        new_cluster = cluster_risk.get(cand.cluster, 0.0) + limits.risk_per_position
        if new_total > limits.risk_total + eps:
            rejected.append((cand.symbol, f"total risk cap {limits.risk_total:.0%}"))
            continue
        if new_cluster > limits.risk_per_cluster + eps:
            rejected.append((cand.symbol, f"cluster {cand.cluster} cap {limits.risk_per_cluster:.0%}"))
            continue
        total, cluster_risk[cand.cluster] = new_total, new_cluster
        accepted.append(cand)
    return accepted, rejected


def position_volume(risk_money: float, risk_per_lot: float, volume_min: float, volume_step: float, volume_max: float, tolerance: float) -> tuple[float | None, str]:
    """Lots so that a stop-out loses about ``risk_money``; (None, reason) when the minimum lot is too big."""
    if risk_per_lot <= 0 or volume_step <= 0:
        return None, "bad risk per lot"
    steps = math.floor(risk_money / risk_per_lot / volume_step + 1e-9)
    volume = round(steps * volume_step, 8)
    if volume < volume_min:
        ratio = volume_min * risk_per_lot / risk_money
        if ratio <= tolerance:
            return volume_min, f"min lot = {ratio:.2f}x target risk"
        return None, f"min lot risks {ratio:.1f}x target"
    return min(volume, volume_max), ""


def exit_reason(position: dict[str, Any], bars_since_entry: int, today_forecast: dict[str, Any] | None, limits: Limits) -> str | None:
    """'time' after hold_days completed bars, 'flip' when today's probability crosses the margin."""
    if bars_since_entry >= limits.hold_days:
        return "time"
    if today_forecast is not None:
        p_up = float(today_forecast["p_up_10d"])
        if position["side"] == "long" and p_up <= 0.5 - limits.flip_margin:
            return "flip"
        if position["side"] == "short" and p_up >= 0.5 + limits.flip_margin:
            return "flip"
    return None
