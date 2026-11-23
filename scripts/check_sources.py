"""Ping every data source and print what each one returned (no LLM, no orders)."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gpmate2.config import SETTINGS  # noqa: E402
from gpmate2.data import calendar as cal  # noqa: E402
from gpmate2.data import fred, news, yahoo  # noqa: E402
from gpmate2.data.cot import CotCache  # noqa: E402
from gpmate2.data.features import price_structure  # noqa: E402
from gpmate2.data.mt5 import MT5Session, holding_cost  # noqa: E402
from gpmate2.universe import UNIVERSE  # noqa: E402


def main() -> int:
    now = datetime.now(UTC)
    print(f"== GP-MATE2 source check {now.isoformat()}")
    print("\n[MT5]")
    with MT5Session(SETTINGS) as session:
        for inst in UNIVERSE:
            try:
                bars = session.confirmed_d1(inst.symbol, SETTINGS.universe_bars)
                spec = session.symbol_spec(inst.symbol)
                ps = price_structure(bars)
                cost = holding_cost(spec, ps["atr14"], SETTINGS.horizon_days)
                curve = session.futures_curve(inst.futures_prefix) if inst.futures_prefix else None
                print(f"  {inst.symbol:12s} bars={len(bars)} last={ps['bar_date']} close={ps['close']} atr%={ps['atr_pct']} spread%={spec['spread_pct']} mode={spec['trade_mode']} hold10 L/S atr={cost.hold_long_atr}/{cost.hold_short_atr} curve={(curve or {}).get('near', {}).get('symbol')}")
            except Exception as exc:
                print(f"  {inst.symbol:12s} ERROR {exc}")
    print("\n[FRED]")
    data, warnings = fred.macro_series(SETTINGS.fred_api_key)
    for key, snap in data.items():
        print(f"  {key:14s} {snap['value']} as_of={snap['as_of']} chg5={snap['chg_5']} chg20={snap['chg_20']}")
    for w in warnings:
        print("  WARN", w)
    print("\n[Yahoo]")
    data, warnings = yahoo.market_snapshots()
    for key, snap in data.items():
        print(f"  {key:10s} {snap['value']} as_of={snap.get('as_of')} chg5={snap.get('chg_5')} chg20={snap.get('chg_20')}")
    for w in warnings:
        print("  WARN", w)
    print("\n[COT]")
    cache = CotCache()
    for inst in UNIVERSE:
        for leg in cache.legs_for(inst):
            print(f"  {inst.symbol:12s} {leg['market'][:40]:40s} net_for_symbol={leg['net_for_symbol']:>10.0f} pct2y={leg['net_percentile_2y']} {leg['crowding']} ({leg['report_date']})")
    print("\n[Calendar]")
    events = cal.fetch_events()
    print(f"  events={len(events)} high-impact next 7d={len(cal.upcoming(events, {'USD','EUR','JPY','GBP','AUD','NZD','CAD','CHF'}, 24*7, now, 'high'))}")
    for e in cal.upcoming(events, {"USD", "JPY", "EUR"}, 72, now, "high")[:8]:
        print(f"   {e['when_utc'][:16]} {e['currency']} {e['title']} f={e['forecast']} p={e['previous']}")
    print("\n[News]")
    groups = news.fetch_all(now=now)
    for group, items in groups.items():
        print(f"  {group:12s} {len(items):3d} headlines; first: {items[0]['title'][:90] if items else '-'}")
    print("\n  USDJPY# picks:", *news.headlines_for(next(i for i in UNIVERSE if i.symbol == 'USDJPY#'), groups, 5), sep="\n   ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
