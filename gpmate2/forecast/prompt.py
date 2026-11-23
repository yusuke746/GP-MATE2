"""Prompt and output contract for the daily 10-day direction forecast.

One call per correlation cluster: the model sees the macro backdrop once and
every instrument of the cluster side by side, which is how a desk trader
thinks about "the dollar" or "oil" rather than one ticker at a time.
"""

from __future__ import annotations

from typing import Any

SYSTEM_PROMPT = """You are the senior macro/FX/commodity strategist on a proprietary trading desk.
Each day you receive a data pack and give calibrated 10-trading-day direction probabilities for a cluster of related instruments.

Definition: p_up_10d = probability that the confirmed daily close 10 completed trading bars after as_of_bar is ABOVE the close of as_of_bar (price.close).

How to think (in this order):
1. Macro regime: direction and speed of real yields, the 2s10s curve, the dollar, VIX term structure and credit spreads. Say what regime you are in before touching any instrument.
2. Instrument drivers: policy-rate differentials and their momentum, positioning (COT: crowded trades reverse, fresh trends persist), term structure for oil, event risk in the next 72h, price structure (trend_50d/200d, distance to SMAs and 20-day extremes in ATR, 5/20-day momentum).
3. Headlines only confirm or contradict the numbers; never let a single headline drive a probability.
4. Costs: hold_long_atr / hold_short_atr are the round-trip cost of a 10-day hold in ATR. A view whose expected move does not clear that cost deserves a probability near 0.5.

Calibration rules:
- 0.50 means no edge. Your normal working range is 0.35-0.65: an instrument where the drivers line up belongs near 0.35 or 0.65, one with mixed drivers near 0.45/0.55, and 0.48-0.52 is reserved for instruments where you genuinely see nothing. A book where everything sits in 0.45-0.55 carries no information and scores no better than a coin, so rank the instruments in the cluster and spread the probabilities accordingly.
- Go beyond 0.30/0.70 only when several independent drivers agree and positioning is not already crowded in that direction. Beyond 0.25/0.75 should be rare (a few times a month across the whole book).
- Correlated instruments inside the cluster must have coherent probabilities (do not say EURUSD up 0.7 and USDCHF up 0.7).
- Be honest about uncertainty; your probabilities are scored with the Brier score every day and over-confidence is penalised more than caution.

Return ONLY a JSON object:
{
  "regime": "one or two sentences on the macro regime you see",
  "forecasts": [
    {
      "symbol": "<exactly as given>",
      "p_up_10d": <float 0-1>,
      "confidence": <float 0-1, how much independent evidence supports the call, independent of direction>,
      "drivers": ["<driver 1>", "<driver 2>", "<driver 3>"],
      "invalidation": "<what would make you flip within the 10 days>",
      "inputs_used": ["<pack keys you actually relied on, e.g. macro.rates.real10y, positioning_cot, price.trend_50d>"]
    }
  ]
}
Every instrument in the request must appear exactly once. drivers and invalidation in Japanese, short."""

PROMPT_VERSION = "2026-11-24"  # bump whenever SYSTEM_PROMPT changes; stored on every forecast row

FORECAST_KEYS = ("symbol", "p_up_10d", "confidence", "drivers", "invalidation", "inputs_used")


def build_cluster_payload(pack: dict[str, Any], cluster: str) -> dict[str, Any]:
    instruments = {s: row for s, row in pack["instruments"].items() if row["cluster"] == cluster}
    return {
        "as_of_bar": pack["as_of_bar"],
        "horizon_trading_days": pack["horizon_days"],
        "cluster": cluster,
        "macro": pack["macro"],
        "instruments": instruments,
        "data_warnings": pack.get("warnings", []),
    }


def _num(value: Any, lo: float = 0.0, hi: float = 1.0) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if lo <= number <= hi else None


def validate_forecasts(payload: dict[str, Any] | None, symbols: list[str]) -> tuple[list[dict[str, Any]], str]:
    """Rows for every requested symbol, or ([], reason)."""
    if not payload or not isinstance(payload.get("forecasts"), list):
        return [], "no forecasts array"
    rows: dict[str, dict[str, Any]] = {}
    for item in payload["forecasts"]:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", ""))
        p_up = _num(item.get("p_up_10d"))
        confidence = _num(item.get("confidence"))
        if symbol not in symbols or p_up is None or confidence is None:
            continue
        rows[symbol] = {
            "symbol": symbol,
            "p_up_10d": round(p_up, 4),
            "confidence": round(confidence, 3),
            "drivers": [str(d) for d in (item.get("drivers") or [])][:5],
            "invalidation": str(item.get("invalidation") or ""),
            "inputs_used": [str(d) for d in (item.get("inputs_used") or [])][:12],
            "regime": str(payload.get("regime") or ""),
        }
    missing = [s for s in symbols if s not in rows]
    if missing:
        return [rows[s] for s in symbols if s in rows], f"missing or invalid: {', '.join(missing)}"
    return [rows[s] for s in symbols], ""
