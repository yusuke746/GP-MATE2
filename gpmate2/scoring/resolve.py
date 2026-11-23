"""Label forecasts whose horizon has passed, using confirmed D1 closes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable

import pandas as pd


def resolve_rows(rows: list[dict[str, Any]], closes: Callable[[str, str], pd.Series], now: datetime | None = None) -> int:
    """Fill outcome fields in place for every unresolved row with enough bars.

    ``closes(symbol, start_date)`` returns confirmed closes indexed by date string.
    Outcome: up_10d (close after `horizon` bars > p0), ret_10d_atr, and the
    5-bar checkpoint for an early read.
    """
    now = now or datetime.now(UTC)
    pending = [r for r in rows if r.get("ok") and not r.get("resolved")]
    cache: dict[str, pd.Series] = {}
    count = 0
    for row in pending:
        symbol, bar_date = str(row["symbol"]), str(row["bar_date"])
        if symbol not in cache:
            earliest = min(str(r["bar_date"]) for r in pending if r["symbol"] == symbol)
            cache[symbol] = closes(symbol, earliest)
        series = cache[symbol]
        after = series[series.index > bar_date]
        horizon = int(row.get("horizon_days", 10))
        if len(after) < horizon:
            continue
        p0, atr = float(row["p0"]), float(row["atr_d1"]) or float("nan")
        close_h = float(after.iloc[horizon - 1])
        close_5 = float(after.iloc[4]) if len(after) >= 5 else None
        row.update(
            resolved=True,
            resolved_utc=now.isoformat(),
            bar_date_h=str(after.index[horizon - 1]),
            close_h=close_h,
            up_10d=bool(close_h > p0),
            ret_10d_atr=round((close_h - p0) / atr, 3),
            ret_5d_atr=round((close_5 - p0) / atr, 3) if close_5 is not None else None,
            max_up_atr=round((float(after.iloc[:horizon].max()) - p0) / atr, 3),
            max_down_atr=round((float(after.iloc[:horizon].min()) - p0) / atr, 3),
        )
        count += 1
    return count
