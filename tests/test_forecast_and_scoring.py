import json
from datetime import UTC, datetime

import pandas as pd

from gpmate2.forecast.llm import LLMResult, parse_json_object
from gpmate2.forecast.prompt import build_cluster_payload, validate_forecasts
from gpmate2.forecast.runner import read_jsonl, run_forecasts
from gpmate2.scoring.resolve import resolve_rows
from gpmate2.scoring.score import format_report, scorecard
from gpmate2.universe import in_cluster


def test_parse_json_object_tolerates_fences() -> None:
    assert parse_json_object('```json\n{"a": 1}\n```')["a"] == 1
    assert parse_json_object('Sure: {"a": {"b": 2}} done')["a"]["b"] == 2
    assert parse_json_object("[1,2]") is None and parse_json_object("") is None


def test_cluster_payload_and_validation(fake_pack) -> None:
    payload = build_cluster_payload(fake_pack, "dollar")
    assert set(payload["instruments"]) == {i.symbol for i in in_cluster("dollar")}
    symbols = list(payload["instruments"])
    good = {"regime": "risk-on", "forecasts": [{"symbol": s, "p_up_10d": 0.55, "confidence": 0.4, "drivers": ["a"], "invalidation": "x", "inputs_used": ["price.trend_50d"]} for s in symbols]}
    rows, problem = validate_forecasts(good, symbols)
    assert problem == "" and len(rows) == 6 and rows[0]["regime"] == "risk-on"
    bad = {"forecasts": [{"symbol": symbols[0], "p_up_10d": 1.4, "confidence": 0.5}, {"symbol": "XXX", "p_up_10d": 0.5, "confidence": 0.5}]}
    rows, problem = validate_forecasts(bad, symbols)
    assert rows == [] and "missing or invalid" in problem
    assert validate_forecasts(None, symbols)[1] == "no forecasts array"


class FakeLLM:
    model = "fake"

    def __init__(self, p: float = 0.62) -> None:
        self.calls = 0
        self.p = p

    def json_call(self, system_prompt, user_payload, retries=1):
        self.calls += 1
        symbols = list(user_payload["instruments"])
        return LLMResult(True, {"regime": "test", "forecasts": [{"symbol": s, "p_up_10d": self.p, "confidence": 0.5, "drivers": ["d"], "invalidation": "i", "inputs_used": ["k"]} for s in symbols]}, "fake", {"total_tokens": 100})


def test_runner_is_idempotent_per_bar(fake_pack, tmp_path) -> None:
    out = tmp_path / "forecasts.jsonl"
    llm = FakeLLM()
    first = run_forecasts(fake_pack, llm, out, datetime(2026, 11, 23, 22, 10, tzinfo=UTC))
    assert first["written"] == 20 and first["failed"] == [] and llm.calls == 7 and first["tokens"] == 700
    second = run_forecasts(fake_pack, llm, out, datetime(2026, 11, 23, 23, 0, tzinfo=UTC))
    assert second["written"] == 0 and second["skipped"] == 20 and llm.calls == 7
    rows = read_jsonl(out)
    assert len(rows) == 20 and rows[0]["p0"] == fake_pack["instruments"][rows[0]["symbol"]]["price"]["close"]
    assert rows[0]["resolved"] is False and rows[0]["hold_long_atr"] == 0.1


def test_resolve_and_score(tmp_path) -> None:
    rows = [
        {"id": "a", "ok": True, "resolved": False, "symbol": "X", "cluster": "c1", "bar_date": "2026-11-02", "p0": 100.0, "atr_d1": 2.0, "horizon_days": 10, "p_up_10d": 0.7},
        {"id": "b", "ok": True, "resolved": False, "symbol": "X", "cluster": "c1", "bar_date": "2026-11-03", "p0": 101.0, "atr_d1": 2.0, "horizon_days": 10, "p_up_10d": 0.3},
        {"id": "c", "ok": True, "resolved": False, "symbol": "X", "cluster": "c1", "bar_date": "2026-11-20", "p0": 105.0, "atr_d1": 2.0, "horizon_days": 10, "p_up_10d": 0.5},
    ]
    dates = pd.bdate_range("2026-11-02", periods=20).strftime("%Y-%m-%d")
    closes = pd.Series([100 + i * 0.5 for i in range(20)], index=dates)
    calls = []

    def fetch(symbol, start):
        calls.append((symbol, start))
        return closes[closes.index >= start]

    n = resolve_rows(rows, fetch, datetime(2026, 11, 30, tzinfo=UTC))
    assert n == 2 and calls == [("X", "2026-11-02")]  # one fetch per symbol, from the earliest pending bar
    a, b, c = rows
    assert a["resolved"] and a["up_10d"] is True and a["ret_10d_atr"] == 2.5 and a["bar_date_h"] == dates[10]
    assert b["up_10d"] is True and b["ret_10d_atr"] == 2.25 and b["max_down_atr"] <= b["max_up_atr"]
    assert not c["resolved"]
    card = scorecard(rows)
    assert card["resolved_rows"] == 2 and card["pending_rows"] == 1
    overall = card["overall"]
    assert overall["n"] == 2 and overall["brier"] == round(((0.7 - 1) ** 2 + (0.3 - 1) ** 2) / 2, 4)
    assert overall["n_confident"] == 2 and overall["hit_rate_confident"] == 0.5
    assert overall["edge_atr_confident"] == round((2.5 - 2.25) / 2, 3)
    report = format_report(card)
    assert "## By cluster" in report and "c1" in report
    assert json.dumps(card)  # serialisable


def test_model_comparison_table():
    from gpmate2.scoring.score import model_comparison

    resolved = [{"p_up_10d": 0.7, "up_10d": True, "ret_10d_atr": 1.0, "resolved": True, "ok": True, "cluster": "x"}]
    text = model_comparison({"a (traded)": resolved, "b (shadow)": [{"ok": True, "resolved": False}]})
    assert "## By model" in text
    assert "| a (traded) | 1 | 1 | 0.09 |" in text
    assert "| b (shadow) | 1 | 0 |" in text

