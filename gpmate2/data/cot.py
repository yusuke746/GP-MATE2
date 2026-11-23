"""CFTC Commitments of Traders: speculative positioning per futures market.

Financial futures (currencies, equity indices) come from the Traders in
Financial Futures report (leveraged funds); commodities from the
Disaggregated report (managed money). Both via the public Socrata API.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import requests

from gpmate2.universe import COT_COMMODITY, COT_FINANCIAL, CotLeg, Instrument

LOGGER = logging.getLogger(__name__)
HEADERS = {"User-Agent": "Mozilla/5.0 (GP-MATE2 data)"}
TIMEOUT = 30
WEEKS = 104  # two years for the percentile window

DATASETS: dict[str, dict[str, str]] = {
    COT_FINANCIAL: {"url": "https://publicreporting.cftc.gov/resource/gpe5-46if.json", "long": "lev_money_positions_long", "short": "lev_money_positions_short", "who": "leveraged funds"},
    COT_COMMODITY: {"url": "https://publicreporting.cftc.gov/resource/72hh-3qpy.json", "long": "m_money_positions_long_all", "short": "m_money_positions_short_all", "who": "managed money"},
}


def _f(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def summarize(rows: list[dict[str, Any]], dataset: str) -> dict[str, Any] | None:
    """Socrata rows (any order) -> net speculative position and its history percentile."""
    spec = DATASETS[dataset]
    points: list[tuple[date, float, float]] = []
    for row in rows:
        long_, short, oi = _f(row.get(spec["long"])), _f(row.get(spec["short"])), _f(row.get("open_interest_all"))
        try:
            when = date.fromisoformat(str(row.get("report_date_as_yyyy_mm_dd", ""))[:10])
        except ValueError:
            continue
        if long_ is None or short is None:
            continue
        points.append((when, long_ - short, oi or 0.0))
    if not points:
        return None
    points.sort()
    nets = [p[1] for p in points]
    net = nets[-1]
    below = sum(1 for n in nets if n < net) + 0.5 * sum(1 for n in nets if n == net)
    pct = round(100.0 * below / len(nets), 1)
    oi = points[-1][2]
    return {
        "who": spec["who"],
        "report_date": points[-1][0].isoformat(),
        "net_contracts": net,
        "net_change_1w": net - nets[-2] if len(nets) > 1 else None,
        "net_change_4w": net - nets[-5] if len(nets) > 4 else None,
        "net_percentile_2y": pct,
        "net_pct_of_oi": round(100.0 * net / oi, 1) if oi else None,
        "crowding": "CROWDED_LONG" if pct >= 85 else "CROWDED_SHORT" if pct <= 15 else "NORMAL",
    }


def fetch_market(market: str, dataset: str, weeks: int = WEEKS) -> dict[str, Any] | None:
    spec = DATASETS[dataset]
    params = {
        "market_and_exchange_names": market,
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": str(weeks),
        "$select": f"report_date_as_yyyy_mm_dd,open_interest_all,{spec['long']},{spec['short']}",
    }
    try:
        response = requests.get(spec["url"], params=params, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        rows = response.json()
    except Exception as exc:
        LOGGER.warning("COT %s failed: %s", market, exc)
        return None
    return summarize(rows, dataset) if isinstance(rows, list) else None


class CotCache:
    """One fetch per market per run; several symbols share the yen or euro contract."""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any] | None] = {}

    def legs_for(self, inst: Instrument) -> list[dict[str, Any]]:
        out = []
        for leg in inst.cot:
            if leg.market not in self._cache:
                self._cache[leg.market] = fetch_market(leg.market, leg.dataset)
            summary = self._cache[leg.market]
            if summary is None:
                continue
            row = dict(summary)
            row["market"] = leg.market
            row["sign_vs_symbol"] = leg.sign
            row["net_for_symbol"] = leg.sign * summary["net_contracts"]
            row["note"] = "positive net_for_symbol = speculators net long this symbol; crowding and net_percentile_2y are relative to this market's own 2-year history, not to zero (index futures funds are structurally net short)"
            out.append(row)
        return out


def apply_sign(leg: CotLeg, summary: dict[str, Any]) -> float:
    return leg.sign * float(summary["net_contracts"])
