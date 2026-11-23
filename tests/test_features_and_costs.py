import pytest

from gpmate2.data.features import atr, price_structure
from gpmate2.data.mt5 import holding_cost, swap_price_per_day


def test_price_structure_on_an_uptrend(bars) -> None:
    ps = price_structure(bars)
    assert ps["atr14"] > 0 and ps["atr_pct"] > 0
    assert ps["trend_50d"] == "UP" and ps["trend_200d"] == "UP"
    assert ps["sma50_dist_atr"] > 0 and ps["sma200_dist_atr"] > 0
    assert ps["ret_20d_pct"] > 0
    assert -0.01 <= ps["high20_dist_atr"] <= 0.0 or ps["high20_dist_atr"] <= 0  # close never above the 20-day high
    assert ps["low20_dist_atr"] >= 0
    assert 0 <= ps["range60_position"] <= 1
    assert len(ps["last_10_closes"]) == 10
    assert ps["bar_date"] == bars["date"].iloc[-1]


def test_price_structure_needs_sixty_bars(bars) -> None:
    with pytest.raises(ValueError):
        price_structure(bars.head(30))


def test_atr_matches_manual_true_range(bars) -> None:
    tail = bars.tail(15).reset_index(drop=True)
    trs = []
    for i in range(1, 15):
        h, l, pc = tail.high[i], tail.low[i], tail.close[i - 1]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    assert atr(bars) == pytest.approx(sum(trs) / 14, rel=1e-9)


def _spec(**over):
    base = {"bid": 100.0, "ask": 100.1, "point": 0.01, "contract_size": 1.0, "swap_mode": 0, "swap_long": -2.0, "swap_short": 1.0}
    base.update(over)
    return base


def test_swap_modes() -> None:
    # points (XM reports mode 0 for FX): -29.59 points on a 3-digit JPY pair
    assert swap_price_per_day(_spec(swap_mode=0, point=0.001, swap_short=-29.59), "short") == pytest.approx(-0.02959)
    # margin currency per lot per day, index CFD with contract 1
    assert swap_price_per_day(_spec(swap_mode=3, swap_long=-1.24, contract_size=1.0), "long") == pytest.approx(-1.24)
    # annual percent of the current price
    assert swap_price_per_day(_spec(swap_mode=5, swap_long=-8.87, bid=482.0, ask=482.0), "long") == pytest.approx(-482 * 8.87 / 100 / 360)
    assert swap_price_per_day(_spec(swap_mode=9), "long") is None


def test_holding_cost_in_atr_units() -> None:
    spec = _spec(swap_mode=3, swap_long=-1.24, swap_short=0.17, bid=7069.0, ask=7069.7, contract_size=1.0)
    cost = holding_cost(spec, atr=70.0, horizon_days=10)
    assert cost.spread_atr == pytest.approx(0.01, abs=1e-3)
    # long pays 1.24/day -> 0.0177 ATR/day x 14 calendar days + spread
    assert cost.hold_long_atr == pytest.approx(0.01 + 1.24 / 70 * 14, abs=0.002)
    # short earns swap: only the spread is a cost
    assert cost.hold_short_atr == pytest.approx(0.01, abs=1e-3)
    assert holding_cost(spec, atr=0.0, horizon_days=10).hold_long_atr is None
