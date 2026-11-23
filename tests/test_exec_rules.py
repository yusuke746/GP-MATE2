"""Portfolio rules and ledger math, without MT5."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from gpmate2.exec.ledger import close_row
from gpmate2.exec.rules import Limits, apply_quotas, direction, exit_reason, position_volume, select_candidates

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


def test_quotas_per_cluster_and_total(fake_pack):
    probs = {s: 0.70 for s in ("EURUSD#", "GBPUSD#", "AUDUSD#", "NZDUSD#", "USDCAD#", "USDCHF#")}
    cands, _ = select_candidates(_rows(fake_pack, **probs), fake_pack, set(), NOW, Limits())
    accepted, rejected = apply_quotas(cands, {}, Limits())
    assert len(accepted) == 4  # 2% cluster cap / 0.5% each
    assert len(rejected) == 2 and all("cluster dollar cap" in r for _, r in rejected)
    # already 7.5% open in other clusters leaves room for one more
    accepted, rejected = apply_quotas(cands, {"precious": 0.02, "oil": 0.02, "us_equity": 0.02, "yen": 0.015}, Limits())
    assert len(accepted) == 1 and "total risk cap" in rejected[0][1]


def test_position_volume_rounding_and_min_lot():
    volume, note = position_volume(2675, 300_000, 0.01, 0.01, 100, 1.5)  # 1 lot risks 300k -> 0.0089 -> 0 steps -> min lot 3000 = 1.12x
    assert volume == 0.01 and "1.12x" in note
    volume, _ = position_volume(2675, 900_000, 0.01, 0.01, 100, 1.5)  # min lot would risk 9000 = 3.4x
    assert volume is None
    volume, note = position_volume(26_750, 300_000, 0.01, 0.01, 100, 1.5)
    assert volume == 0.08 and note == ""
    volume, _ = position_volume(1_000_000, 10, 0.01, 0.01, 50, 1.5)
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
