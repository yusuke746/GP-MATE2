"""Shared fixtures: no network, no MT5, no OpenAI in tests."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def synthetic_bars(n: int = 260, start: float = 100.0, drift: float = 0.003, vol: float = 0.005, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = [start]
    for _ in range(n - 1):
        closes.append(closes[-1] * math.exp(drift + vol * rng.standard_normal()))
    close = np.array(closes)
    high = close * (1 + np.abs(rng.standard_normal(n)) * vol / 2)
    low = close * (1 - np.abs(rng.standard_normal(n)) * vol / 2)
    open_ = np.concatenate([[start], close[:-1]])
    dates = pd.bdate_range("2025-11-01", periods=n).strftime("%Y-%m-%d")
    return pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close, "tick_volume": 1000, "spread": 10})


@pytest.fixture
def bars() -> pd.DataFrame:
    return synthetic_bars()


@pytest.fixture
def fake_pack(bars: pd.DataFrame) -> dict:
    from gpmate2.data.features import price_structure
    from gpmate2.universe import UNIVERSE

    structure = price_structure(bars)
    instruments = {}
    for inst in UNIVERSE:
        instruments[inst.symbol] = {
            "symbol": inst.symbol,
            "cluster": inst.cluster,
            "kind": inst.kind,
            "bar_date": structure["bar_date"],
            "price": structure,
            "costs": {"hold_long_atr": 0.1, "hold_short_atr": 0.15},
            "tradeable": True,
            "positioning_cot": [],
            "term_structure": None,
            "events_next_72h": [],
            "headlines": [],
        }
    return {"as_of_bar": structure["bar_date"], "generated_utc": "2026-11-23T22:05:00+00:00", "horizon_days": 10, "macro": {"rates": {}}, "instruments": instruments, "warnings": []}
