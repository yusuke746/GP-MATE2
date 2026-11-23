from datetime import UTC, datetime, timedelta

from gpmate2.data import calendar as cal
from gpmate2.data import news
from gpmate2.data.cot import COT_COMMODITY, COT_FINANCIAL, summarize
from gpmate2.data.fred import snapshot
from gpmate2.universe import by_symbol


def test_fred_snapshot_changes_use_observation_counts() -> None:
    from datetime import date

    points = [(date(2026, 1, 1) + timedelta(days=i), float(i)) for i in range(30)]
    snap = snapshot(points)
    assert snap["value"] == 29.0 and snap["chg_5"] == 5.0 and snap["chg_20"] == 20.0
    assert snapshot([]) is None
    assert snapshot(points[:3])["chg_5"] is None


def test_cot_summary_financial_and_commodity() -> None:
    rows = [{"report_date_as_yyyy_mm_dd": f"2026-{m:02d}-01T00:00:00.000", "lev_money_positions_long": str(1000 + 100 * m), "lev_money_positions_short": "500", "open_interest_all": "10000"} for m in range(1, 11)]
    s = summarize(rows, COT_FINANCIAL)
    assert s["report_date"] == "2026-10-01" and s["net_contracts"] == 1500 and s["net_change_1w"] == 100
    assert s["net_percentile_2y"] == 95.0 and s["crowding"] == "CROWDED_LONG" and s["who"] == "leveraged funds"
    rows_c = [{"report_date_as_yyyy_mm_dd": "2026-11-17T00:00:00.000", "m_money_positions_long_all": "121994", "m_money_positions_short_all": "19052", "open_interest_all": "407834"}]
    c = summarize(rows_c, COT_COMMODITY)
    assert c["net_contracts"] == 102942 and c["net_pct_of_oi"] == 25.2 and c["net_change_1w"] is None
    assert summarize([], COT_FINANCIAL) is None


CAL_XML = """<?xml version="1.0"?><weeklyevents>
<event><title>Core PCE Price Index m/m</title><country>USD</country><date>11-25-2026</date><time>1:30pm</time><impact>High</impact><forecast>0.3%</forecast><previous>0.3%</previous></event>
<event><title>BOJ Gov Ueda Speaks</title><country>JPY</country><date>11-24-2026</date><time>2:00am</time><impact>Medium</impact><forecast></forecast><previous></previous></event>
<event><title>Bank Holiday</title><country>GBP</country><date>11-24-2026</date><time>All Day</time><impact>Holiday</impact><forecast></forecast><previous></previous></event>
</weeklyevents>"""


def test_calendar_parse_and_windows() -> None:
    events = cal.parse_events(CAL_XML)
    assert len(events) == 3
    pce = events[0]
    assert pce["when_utc"] == datetime(2026, 11, 25, 13, 30, tzinfo=UTC) and pce["impact"] == "high"
    assert events[2]["when_utc"] is None  # "All Day" is not a time
    now = datetime(2026, 11, 23, 22, 0, tzinfo=UTC)
    soon = cal.upcoming(events, ("USD", "JPY"), hours=72, now=now)
    assert [e["title"] for e in soon] == ["BOJ Gov Ueda Speaks", "Core PCE Price Index m/m"]
    assert [e["title"] for e in cal.high_impact_within(events, ("USD",), 48, now)] == ["Core PCE Price Index m/m"]
    assert cal.upcoming(events, ("USD",), hours=12, now=now) == []


RSS = """<rss><channel>
<item><title>Yen slides toward 160 as BOJ holds - Reuters</title><pubDate>Mon, 23 Nov 2026 08:00:00 GMT</pubDate></item>
<item><title>Yen slides toward 160 as BOJ holds - TradingView</title><pubDate>Mon, 23 Nov 2026 08:10:00 GMT</pubDate></item>
<item><title>Fed. Circ. upholds PTAB ruling - Law360</title><pubDate>Mon, 23 Nov 2026 09:00:00 GMT</pubDate></item>
<item><title>Goldman Sachs raises targets</title><pubDate>Mon, 23 Nov 2026 09:30:00 GMT</pubDate></item>
<item><title>Old gold story</title><pubDate>Mon, 10 Nov 2026 09:30:00 GMT</pubDate></item>
</channel></rss>"""


def test_news_parse_dedupe_and_relevance(monkeypatch) -> None:
    items = news.parse_feed(RSS, "test")
    assert len(items) == 5 and items[0]["published"].tzinfo is not None
    monkeypatch.setattr(news, "fetch_url", lambda url, source: items if "yen" in url else [])
    monkeypatch.setattr(news, "RSS_STATIC", ())
    groups = news.fetch_all(hours=36, now=datetime(2026, 11, 23, 22, 0, tzinfo=UTC), pause=0)
    titles = [h["title"] for h in groups["yen"]]
    assert titles == ["Goldman Sachs raises targets", "Yen slides toward 160 as BOJ holds - TradingView"]  # newest first; wire duplicate merged, noise and stale dropped
    picks = news.headlines_for(by_symbol("USDJPY#"), groups)
    assert len(picks) == 1 and picks[0].startswith("Yen slides")
    assert news.headlines_for(by_symbol("GOLD#"), groups) == []  # "Goldman" is not gold, and it is the wrong cluster anyway
