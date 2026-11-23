"""Price-structure features from confirmed D1 bars (what a trader reads off a chart)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

ATR_PERIOD = 14


def true_range(frame: pd.DataFrame) -> pd.Series:
    high, low, close = frame["high"].astype(float), frame["low"].astype(float), frame["close"].astype(float)
    prev = close.shift(1)
    return pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)


def atr(frame: pd.DataFrame, period: int = ATR_PERIOD) -> float:
    return float(true_range(frame).rolling(period).mean().iloc[-1])


def _trend_label(close: float, sma: float, sma_prev: float) -> str:
    if math.isnan(sma) or math.isnan(sma_prev):
        return "UNKNOWN"
    if close > sma and sma > sma_prev:
        return "UP"
    if close < sma and sma < sma_prev:
        return "DOWN"
    return "MIXED"


def price_structure(frame: pd.DataFrame) -> dict[str, Any]:
    """Levels, momentum and volatility of the last confirmed bar, mostly in ATR units."""
    if len(frame) < 60:
        raise ValueError(f"need >= 60 bars, got {len(frame)}")
    close = frame["close"].astype(float)
    high = frame["high"].astype(float)
    low = frame["low"].astype(float)
    tr = true_range(frame)
    atr14 = float(tr.rolling(ATR_PERIOD).mean().iloc[-1])
    atr60 = float(tr.rolling(60).mean().iloc[-1])
    c = float(close.iloc[-1])
    unit = atr14 if atr14 > 0 else float("nan")

    def dist(level: float) -> float | None:
        return None if math.isnan(level) else round((c - level) / unit, 2)

    sma20 = close.rolling(20).mean()
    sma50 = close.rolling(50).mean()
    sma200 = close.rolling(200).mean() if len(close) >= 200 else pd.Series([float("nan")] * len(close))
    log_ret = np.log(close).diff()
    rv20 = float(log_ret.iloc[-20:].std(ddof=1) * math.sqrt(252))
    high20, low20 = float(high.iloc[-20:].max()), float(low.iloc[-20:].min())
    high60, low60 = float(high.iloc[-60:].max()), float(low.iloc[-60:].min())
    ret_5d = c / float(close.iloc[-6]) - 1
    ret_20d = c / float(close.iloc[-21]) - 1
    return {
        "bar_date": str(frame["date"].iloc[-1]),
        "close": c,
        "atr14": round(atr14, 6),
        "atr_pct": round(100 * atr14 / c, 3),
        "atr_vs_60d": round(atr14 / atr60, 2) if atr60 > 0 else None,
        "realized_vol_20d_ann_pct": round(100 * rv20, 1),
        "ret_5d_pct": round(100 * ret_5d, 2),
        "ret_20d_pct": round(100 * ret_20d, 2),
        "ret_5d_atr": round((c - float(close.iloc[-6])) / unit, 2),
        "ret_20d_atr": round((c - float(close.iloc[-21])) / unit, 2),
        "sma20_dist_atr": dist(float(sma20.iloc[-1])),
        "sma50_dist_atr": dist(float(sma50.iloc[-1])),
        "sma200_dist_atr": dist(float(sma200.iloc[-1])),
        "trend_50d": _trend_label(c, float(sma50.iloc[-1]), float(sma50.iloc[-11])),
        "trend_200d": _trend_label(c, float(sma200.iloc[-1]), float(sma200.iloc[-11])) if len(close) >= 211 else "UNKNOWN",
        "high20_dist_atr": round((c - high20) / unit, 2),
        "low20_dist_atr": round((c - low20) / unit, 2),
        "range60_position": round((c - low60) / (high60 - low60), 2) if high60 > low60 else None,
        "last_10_closes": [round(float(v), 6) for v in close.iloc[-10:]],
    }
