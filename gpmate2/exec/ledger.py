"""Position ledger (logs/positions.jsonl) and small engine state (logs/exec_state.json).

One row per position for its whole life; closed rows keep the exit details so
the trade log can be scored against the forecasts that produced it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gpmate2.forecast.runner import read_jsonl, write_jsonl


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = read_jsonl(path)

    def open_rows(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if r.get("status") == "open"]

    def by_ticket(self, ticket: int) -> dict[str, Any] | None:
        for row in self.rows:
            if int(row.get("ticket", -1)) == int(ticket):
                return row
        return None

    def add(self, row: dict[str, Any]) -> None:
        self.rows.append(row)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_jsonl(self.path, self.rows)

    def open_exposure(self) -> list[dict[str, Any]]:
        """symbol / cluster / side / risk_pct of every open position (input for the cap rules)."""
        return [{"symbol": r["symbol"], "cluster": r["cluster"], "side": r["side"], "risk_pct": float(r.get("risk_pct", 0.0))} for r in self.open_rows()]

    def open_risk_by_cluster(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for row in self.open_rows():
            out[row["cluster"]] = out.get(row["cluster"], 0.0) + float(row.get("risk_pct", 0.0))
        return out


def close_row(row: dict[str, Any], deals: list[dict[str, Any]], reason: str, now_iso: str) -> None:
    """Fill the exit fields of a ledger row from its MT5 deals."""
    outs = [d for d in deals if d["entry"] == "out"]
    pnl = sum(d["profit"] for d in deals)
    swap = sum(d["swap"] for d in deals)
    commission = sum(d["commission"] for d in deals)
    risk_money = float(row.get("risk_money") or 0.0)
    row.update(
        status="closed",
        exit_utc=outs[-1]["time_utc"] if outs else now_iso,
        exit_price=outs[-1]["price"] if outs else None,
        exit_reason=reason,
        pnl=round(pnl, 2),
        swap=round(swap, 2),
        commission=round(commission, 2),
        net=round(pnl + swap + commission, 2),
        pnl_r=round((pnl + swap + commission) / risk_money, 3) if risk_money else None,
    )


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"month_start_equity": {}, "paused": False, "pause_reason": ""}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
