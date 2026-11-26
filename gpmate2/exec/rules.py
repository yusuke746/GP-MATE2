"""Pure portfolio rules: who to enter, who to exit, how big. No I/O, fully testable.

Agreed design (2026-11-23, risk sizes revised 2026-11-24): long and short,
2% risk per position (a minimum-lot position may go up to the 4% cluster cap),
4% per correlation cluster, 10% total, plus half of the month-to-date profit
as extra budget ("house money"); disaster stop 3 ATR, 10 trading-day hold or
exit on probability flip, no new entries within 24h of a high-impact event,
against the 50-day trend only with confidence >= 0.70, skip when the expected
edge does not clear 3x the holding cost, pause new entries at -10% on the month.

Concentration rules added 2026-11-26 after the first book turned out to be two
3.7% bets (three USD-long pairs, two equity shorts): positions betting the same
way on a cluster's factor (USD for the dollar cluster, so AUDUSD short and
USDCAD long are the same bet) may not exceed 2.5% together, and the US and
JP/EU equity clusters share a 5% "equity" group cap.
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
    risk_per_position: float = 0.02  # target risk per position (fraction of equity)
    risk_per_cluster: float = 0.04  # cap per correlation cluster; also the ceiling for a minimum-lot position
    risk_total: float = 0.10
    risk_same_direction: float = 0.025  # positions on the same side of a cluster's factor are one bet
    risk_per_group: float = 0.05  # cap for a group of correlated clusters (CLUSTER_GROUPS)
    profit_share: float = 0.5  # share of month-to-date profit added to every cap ("house money")
    entry_threshold: float = 0.15  # |p - 0.5| needed to open
    stop_atr: float = 3.0
    hold_days: int = 10  # completed D1 bars after the forecast bar
    flip_margin: float = 0.05  # long exits when p <= 0.45, short when p >= 0.55
    event_block_hours: float = 24.0
    counter_trend_min_confidence: float = 0.70
    min_edge_multiple: float = 3.0  # expected edge must be >= this x holding cost
    typical_move_atr: float = 2.0  # mean absolute 10-day move used for the edge estimate
    monthly_pause_dd: float = 0.10


# Clusters whose 10-day returns correlate ~0.6 with each other share one cap.
CLUSTER_GROUPS: dict[str, tuple[str, ...]] = {"equity": ("us_equity", "jp_eu_equity")}


def group_of(cluster: str) -> str | None:
    for name, members in CLUSTER_GROUPS.items():
        if cluster in members:
            return name
    return None


def bet_direction(symbol: str, side: str) -> str:
    """'long'/'short' on the cluster's factor: AUDUSD short and USDCAD long are both 'long' (USD)."""
    inst = by_symbol(symbol)
    sign = inst.cluster_sign if inst else 1
    flip = sign < 0
    return ("short" if side == "long" else "long") if flip else side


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


def house_money(equity: float, month_start_equity: float, limits: Limits) -> float:
    """Extra risk budget in money: a share of the month-to-date gain (unrealized included), never negative."""
    return limits.profit_share * max(0.0, equity - month_start_equity)


def position_volume(risk_money: float, risk_per_lot: float, volume_min: float, volume_step: float, volume_max: float, max_risk_money: float) -> tuple[float | None, float, str]:
    """(lots, actual risk money, note): sized to ``risk_money``; the minimum lot is accepted up to ``max_risk_money``."""
    if risk_per_lot <= 0 or volume_step <= 0:
        return None, 0.0, "bad risk per lot"
    steps = math.floor(risk_money / risk_per_lot / volume_step + 1e-9)
    volume = round(steps * volume_step, 8)
    if volume < volume_min:
        min_risk = volume_min * risk_per_lot
        if min_risk <= max_risk_money + 1e-9:
            return volume_min, min_risk, f"min lot = {min_risk / risk_money:.2f}x target risk"
        return None, min_risk, f"min lot risks {min_risk / risk_money:.1f}x target ({min_risk:.0f} > allowed {max_risk_money:.0f})"
    volume = min(volume, volume_max)
    return volume, volume * risk_per_lot, ""


def cap_violation(cluster: str, symbol: str, side: str, risk_pct: float, open_exposure: list[dict[str, Any]], buffer_pct: float, limits: Limits) -> str | None:
    """Reason the position breaks a cap, or None.

    open_exposure: one dict per open position with symbol, cluster, side, risk_pct
    (fractions of equity). Caps, each raised by the house-money buffer: total,
    cluster, same bet direction inside the cluster (skipped when this is the
    first position betting that way, so a minimum-lot position is governed by
    its own ceiling), and the cluster group.
    """
    eps = 1e-9
    total = sum(float(p["risk_pct"]) for p in open_exposure) + risk_pct
    if total > limits.risk_total + buffer_pct + eps:
        return f"total risk cap {limits.risk_total:.0%} (+{buffer_pct:.2%} buffer): would reach {total:.2%}"
    in_cluster = sum(float(p["risk_pct"]) for p in open_exposure if p["cluster"] == cluster) + risk_pct
    if in_cluster > limits.risk_per_cluster + buffer_pct + eps:
        return f"cluster {cluster} cap {limits.risk_per_cluster:.0%} (+{buffer_pct:.2%} buffer): would reach {in_cluster:.2%}"
    bet = bet_direction(symbol, side)
    same_bet = sum(float(p["risk_pct"]) for p in open_exposure if p["cluster"] == cluster and bet_direction(p["symbol"], p["side"]) == bet)
    if same_bet > eps and same_bet + risk_pct > limits.risk_same_direction + buffer_pct + eps:
        return f"same-direction cap {limits.risk_same_direction:.1%} in {cluster} (+{buffer_pct:.2%} buffer): already {same_bet:.2%} {bet} the factor, would reach {same_bet + risk_pct:.2%}"
    group = group_of(cluster)
    if group:
        members = CLUSTER_GROUPS[group]
        in_group = sum(float(p["risk_pct"]) for p in open_exposure if p["cluster"] in members) + risk_pct
        if in_group > limits.risk_per_group + buffer_pct + eps:
            return f"group {group} cap {limits.risk_per_group:.0%} (+{buffer_pct:.2%} buffer): would reach {in_group:.2%}"
    return None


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
