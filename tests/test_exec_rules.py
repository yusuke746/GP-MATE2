"""Portfolio rules and ledger math, without MT5."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from gpmate2.exec.ledger import close_row
from gpmate2.exec.rules import Limits, cap_violation, direction, exit_reason, house_money, position_volume, select_candidates

NOW = datetime(2026, 11, 24, 0, 0, tzinfo=UTC)


def _rows(fake_pack, **probs):
    return [{"id": f"f-{s}", "symbol": s, "cluster": fake_pack["instruments"][s]["cluster"], "p_up_10d": p, "confidence": 0.6, "bar_date": fake_pack["as_of_bar"], "ok": True} for s, p in probs.items()]


def test_direction_threshold():
    assert direction(0.66, 0.15) == "long"
    assert direction(0.34, 0.15) == "short"
    assert direction(0.60, 0.15) is None
    assert direction(0.65, 0.15) == "long"


def test_select_ranks_and_rejects(fake_pack):
    rows = _rows(fake_pack, **{"EURUSD#": 0.70, "GBPUSD#": 0.66, "USDJPY#": 0.30, "GOLD#": 0.55})
    rows[2]["confidence"] = 0.75  # the synthetic series trends up, so the short is counter-trend
    limits = Limits()
    cands, rejected = select_candidates(rows, fake_pack, held_symbols=set(), now=NOW, limits=limits)
    assert [c.symbol for c in cands] == ["USDJPY#", "EURUSD#", "GBPUSD#"]  # tie on |p-0.5| broken by confidence
    assert cands[0].side == "short"
    assert dict(rejected)["GOLD#"].startswith("p=0.55")


def test_select_guardrails(fake_pack):
    pack = fake_pack
    # held symbol
    rows = _rows(pack, **{"EURUSD#": 0.70})
    cands, rejected = select_candidates(rows, pack, held_symbols={"EURUSD#"}, now=NOW, limits=Limits())
    assert not cands and dict(rejected)["EURUSD#"] == "already held"
    # high-impact event inside 24h blocks, one at 30h does not
    pack["instruments"]["EURUSD#"]["events_next_72h"] = [{"impact": "high", "currency": "USD", "title": "CPI", "when_utc": (NOW + timedelta(hours=5)).isoformat()}]
    cands, rejected = select_candidates(rows, pack, set(), NOW, Limits())
    assert not cands and "high-impact" in dict(rejected)["EURUSD#"]
    pack["instruments"]["EURUSD#"]["events_next_72h"][0]["when_utc"] = (NOW + timedelta(hours=30)).isoformat()
    cands, _ = select_candidates(rows, pack, set(), NOW, Limits())
    assert len(cands) == 1
    pack["instruments"]["EURUSD#"]["events_next_72h"] = []
    # counter-trend needs confidence >= 0.70 (synthetic bars trend UP, so shorts are counter-trend)
    assert pack["instruments"]["EURUSD#"]["price"]["trend_50d"] == "UP"
    short_rows = _rows(pack, **{"EURUSD#": 0.30})
    cands, rejected = select_candidates(short_rows, pack, set(), NOW, Limits())
    assert not cands and "against 50d trend" in dict(rejected)["EURUSD#"]
    short_rows[0]["confidence"] = 0.75
    cands, _ = select_candidates(short_rows, pack, set(), NOW, Limits())
    assert len(cands) == 1 and cands[0].notes == ["counter-trend"]
    # expected edge must clear 3x the holding cost
    pack["instruments"]["EURUSD#"]["costs"]["hold_long_atr"] = 0.5
    cands, rejected = select_candidates(rows, pack, set(), NOW, Limits())
    assert not cands and "edge" in dict(rejected)["EURUSD#"]


def _pos(symbol, cluster, side, risk):
    return {"symbol": symbol, "cluster": cluster, "side": side, "risk_pct": risk}


def test_bet_direction_uses_cluster_sign():
    from gpmate2.exec.rules import bet_direction

    assert bet_direction("AUDUSD#", "short") == "long"  # short AUD/USD = long USD
    assert bet_direction("USDCAD#", "long") == "long"
    assert bet_direction("EURUSD#", "long") == "short"
    assert bet_direction("US500Cash#", "short") == "short"
    assert bet_direction("USDJPY#", "long") == "long"


def test_caps_with_house_money():
    limits = Limits()
    # the 2026-11-26 book: AUDUSD short 0.56% then USDCAD long 1.73% (both USD long) pass, GBPUSD short 1.5% is blocked
    book = [_pos("AUDUSD#", "dollar", "short", 0.0056)]
    assert cap_violation("dollar", "USDCAD#", "long", 0.0173, book, 0.0, limits) is None
    book.append(_pos("USDCAD#", "dollar", "long", 0.0173))
    assert "same-direction cap" in cap_violation("dollar", "GBPUSD#", "short", 0.015, book, 0.0, limits)
    # the opposite bet (USD short via EURUSD long) is still allowed up to the 4% cluster cap
    assert cap_violation("dollar", "EURUSD#", "long", 0.015, book, 0.0, limits) is None
    assert "cluster dollar cap" in cap_violation("dollar", "EURUSD#", "long", 0.02, book, 0.0, limits)
    # first position betting a way is never blocked by the same-direction cap (minimum-lot positions rely on this)
    assert cap_violation("jp_eu_equity", "UK100Cash#", "long", 0.035, [_pos("JP225Cash#", "jp_eu_equity", "short", 0.004)], 0.0, limits) is None
    # equity group: US500 short 1.68% + JP225 short 1.95% (different clusters) ok; a 2% US100 short breaks the 5% group cap
    eq = [_pos("US500Cash#", "us_equity", "short", 0.0168), _pos("JP225Cash#", "jp_eu_equity", "short", 0.0195)]
    assert "same-direction cap" in cap_violation("us_equity", "US100Cash#", "short", 0.02, eq, 0.0, limits)
    assert "group equity cap" in cap_violation("us_equity", "US100Cash#", "long", 0.02, eq, 0.0, limits)
    assert cap_violation("us_equity", "US100Cash#", "long", 0.01, eq, 0.0, limits) is None
    # total cap 10%
    big = [_pos("EURUSD#", "dollar", "short", 0.04), _pos("BRENTCash#", "oil", "short", 0.03), _pos("GOLD#", "precious", "long", 0.02)]
    assert "total risk cap" in cap_violation("yen", "USDJPY#", "long", 0.02, big, 0.0, limits)
    # house money raises every cap
    assert cap_violation("dollar", "GBPUSD#", "short", 0.015, book, 0.013, limits) is None
    assert cap_violation("yen", "USDJPY#", "long", 0.02, big, 0.01, limits) is None
    assert house_money(550_000, 534_923, limits) == 0.5 * (550_000 - 534_923)
    assert house_money(500_000, 534_923, limits) == 0.0


def test_position_volume_target_and_min_lot_ceiling():
    equity = 534_923
    target, ceiling = 0.02 * equity, 0.04 * equity  # 10,698 / 21,397
    # FX: 1 lot risks 300k -> 0.03 lots (rounded down) risks 9,000
    volume, risk, note = position_volume(target, 300_000, 0.01, 0.01, 100, ceiling)
    assert volume == 0.03 and risk == 9_000 and note == ""
    # UK100: min lot 0.1 risks 11,645 > target but under the ceiling -> accepted at min lot
    volume, risk, note = position_volume(target, 116_450, 0.1, 0.1, 100, ceiling)
    assert volume == 0.1 and round(risk) == 11_645 and "min lot" in note
    # GER40: min lot risks 28,422 > ceiling -> refused; with 8,000 of house money it passes
    volume, risk, note = position_volume(target, 284_220, 0.1, 0.1, 100, ceiling)
    assert volume is None and "allowed" in note
    volume, _, _ = position_volume(target, 284_220, 0.1, 0.1, 100, ceiling + 8_000)
    assert volume == 0.1
    volume, _, _ = position_volume(1_000_000, 10, 0.01, 0.01, 50, ceiling)
    assert volume == 50


def test_exit_reasons():
    limits = Limits()
    long_pos, short_pos = {"side": "long"}, {"side": "short"}
    assert exit_reason(long_pos, 10, None, limits) == "time"
    assert exit_reason(long_pos, 9, None, limits) is None
    assert exit_reason(long_pos, 3, {"p_up_10d": 0.45}, limits) == "flip"
    assert exit_reason(long_pos, 3, {"p_up_10d": 0.47}, limits) is None
    assert exit_reason(short_pos, 3, {"p_up_10d": 0.55}, limits) == "flip"
    assert exit_reason(short_pos, 3, {"p_up_10d": 0.52}, limits) is None


def test_close_row_from_deals():
    row = {"symbol": "EURUSD#", "side": "long", "risk_money": 2675.0, "status": "open"}
    deals = [
        {"entry": "in", "time_utc": "2026-11-24T00:10:00+00:00", "price": 1.1, "volume": 0.01, "profit": 0.0, "swap": 0.0, "commission": 0.0, "reason": "expert"},
        {"entry": "out", "time_utc": "2026-12-08T00:10:00+00:00", "price": 1.12, "volume": 0.01, "profit": 3100.0, "swap": -120.0, "commission": 0.0, "reason": "expert"},
    ]
    close_row(row, deals, "time", "2026-12-08T00:11:00+00:00")
    assert row["status"] == "closed" and row["exit_price"] == 1.12 and row["net"] == 2980.0
    assert row["pnl_r"] == round(2980 / 2675, 3)
