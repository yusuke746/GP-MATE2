"""Daily execution cycle: reconcile -> exits -> entries, on the forecasts of today's bar.

Order of operations:
1. Reconcile the ledger with MT5 (positions closed by the broker: stop loss,
   manual close) and record their deals.
2. Monthly drawdown check; a pause only blocks new entries. A HALT file in the
   log dir blocks everything except reconciliation.
3. Exits: 10 completed bars since the forecast bar, or a probability flip.
4. Entries: ranked candidates, sized so a 3 ATR stop loses risk_per_position
   of equity (a minimum lot may risk up to the cluster cap), checked against the
   total / cluster / same-direction / group caps raised by the house-money
   buffer, sent as market orders with the SL.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Callable

import pandas as pd

from gpmate2.exec import broker
from gpmate2.exec.ledger import Ledger, close_row, load_state, save_state
from gpmate2.exec.rules import Limits, cap_violation, exit_reason, house_money, position_volume, select_candidates
from gpmate2.universe import by_symbol

LOGGER = logging.getLogger(__name__)
ClosesFn = Callable[[str, str], pd.Series]


class Engine:
    def __init__(self, log_dir, limits: Limits, dry_run: bool = False) -> None:
        self.log_dir = log_dir
        self.limits = limits
        self.dry_run = dry_run
        self.ledger = Ledger(log_dir / "positions.jsonl")
        self.state_path = log_dir / "exec_state.json"
        self.state = load_state(self.state_path)
        self.report: list[str] = []

    # ------------------------------------------------------------- helpers
    def _say(self, line: str) -> None:
        LOGGER.info(line)
        self.report.append(line)

    def _halted(self) -> bool:
        return (self.log_dir / "HALT").exists()

    # ----------------------------------------------------------- reconcile
    def reconcile(self, now: datetime) -> int:
        broker.ensure_history()
        live = {p["ticket"]: p for p in broker.open_positions()}
        closed = 0
        for row in self.ledger.open_rows():
            ticket = int(row["ticket"])
            if ticket in live:
                row["sl_live"] = live[ticket]["sl"]
                row["unrealized"] = live[ticket]["profit"]
                continue
            deals = broker.position_deals(ticket)
            reason = next((d["reason"] for d in deals if d["entry"] == "out"), "unknown")
            close_row(row, deals, reason, now.isoformat())
            closed += 1
            self._say(f"reconciled {row['symbol']} {row['side']} closed by broker ({reason}) net={row['net']} R={row['pnl_r']}")
        known = {int(r["ticket"]) for r in self.ledger.rows}
        for ticket, pos in live.items():
            if ticket not in known:
                self._say(f"WARNING: MT5 position {ticket} {pos['symbol']} carries our magic but is not in the ledger")
        return closed

    # --------------------------------------------------------------- pause
    def drawdown_check(self, acct: dict[str, Any], now: datetime) -> bool:
        month = now.strftime("%Y-%m")
        starts = self.state.setdefault("month_start_equity", {})
        if month not in starts:
            starts[month] = acct["equity"]
            self.state["paused"] = False
            self.state["pause_reason"] = ""
        start = float(starts[month])
        dd = acct["equity"] / start - 1 if start else 0.0
        if dd <= -self.limits.monthly_pause_dd and not self.state.get("paused"):
            self.state["paused"] = True
            self.state["pause_reason"] = f"{month} drawdown {dd:.1%} (equity {acct['equity']:.0f} vs month start {start:.0f}); delete 'paused' in exec_state.json to resume"
            self._say(f"PAUSED: {self.state['pause_reason']}")
        return bool(self.state.get("paused"))

    # --------------------------------------------------------------- exits
    def run_exits(self, today: dict[str, dict[str, Any]], closes: ClosesFn, now: datetime) -> int:
        count = 0
        for row in self.ledger.open_rows():
            try:
                series = closes(row["symbol"], row["entry_bar"])
                bars_since = int((series.index > row["entry_bar"]).sum())
            except Exception as exc:  # pragma: no cover - broker quirks
                LOGGER.warning("bars since entry %s failed: %s", row["symbol"], exc)
                bars_since = 0
            reason = exit_reason(row, bars_since, today.get(row["symbol"]), self.limits)
            if not reason:
                continue
            result = broker.close_position(row, comment=f"GP2 exit {reason}", dry_run=self.dry_run)
            if not result["ok"]:
                row["exit_pending"] = reason  # the watcher retries once the market reopens
                self._say(f"exit {row['symbol']} {reason} FAILED: {result['retcode']} {result['comment']} (retry by watcher)")
                continue
            row.pop("exit_pending", None)
            if self.dry_run:
                self._say(f"[dry] would close {row['symbol']} {row['side']} ({reason}, bars={bars_since})")
                continue
            deals = broker.position_deals(int(row["ticket"]))
            close_row(row, deals, reason, now.isoformat())
            count += 1
            self._say(f"closed {row['symbol']} {row['side']} ({reason}, bars={bars_since}) net={row['net']} R={row['pnl_r']}")
        return count

    # ------------------------------------------------------------- entries
    def run_entries(self, pack: dict[str, Any], today_rows: list[dict[str, Any]], acct: dict[str, Any], now: datetime) -> int:
        held = {r["symbol"] for r in self.ledger.open_rows()}
        candidates, rejected = select_candidates(today_rows, pack, held, now, self.limits)
        for symbol, reason in rejected:
            self._say(f"skip {symbol}: {reason}")
        equity = acct["equity"]
        month_start = float(self.state.get("month_start_equity", {}).get(now.strftime("%Y-%m"), equity))
        buffer_money = house_money(equity, month_start, self.limits)
        buffer_pct = buffer_money / equity if equity else 0.0
        exposure = self.ledger.open_exposure()
        self._say(f"budget: target {self.limits.risk_per_position:.0%} = {equity * self.limits.risk_per_position:.0f} {acct['currency']}, min-lot ceiling {self.limits.risk_per_cluster:.0%}, same-direction {self.limits.risk_same_direction:.1%}, house money {buffer_money:.0f} ({buffer_pct:.2%}), open risk {sum(p['risk_pct'] for p in exposure):.2%}")
        opened = 0
        for cand in candidates:
            risk_money = equity * self.limits.risk_per_position
            max_risk_money = equity * self.limits.risk_per_cluster + buffer_money
            stop_distance = self.limits.stop_atr * cand.atr
            per_lot = broker.risk_per_lot(cand.symbol, cand.side, stop_distance)
            if per_lot is None:
                self._say(f"skip {cand.symbol}: cannot price the stop")
                continue
            info = broker.mt5.symbol_info(cand.symbol)
            volume, actual_risk, note = position_volume(risk_money, per_lot, float(info.volume_min), float(info.volume_step), float(info.volume_max), max_risk_money)
            if volume is None:
                self._say(f"skip {cand.symbol} {cand.side}: {note}")
                continue
            risk_pct = actual_risk / equity
            violation = cap_violation(cand.cluster, cand.symbol, cand.side, risk_pct, exposure, buffer_pct, self.limits)
            if violation:
                self._say(f"skip {cand.symbol} {cand.side} ({risk_pct:.2%}): {violation}")
                continue
            tick = broker.mt5.symbol_info_tick(cand.symbol)
            entry_ref = float(tick.ask if cand.side == "long" else tick.bid)
            sl = entry_ref - stop_distance if cand.side == "long" else entry_ref + stop_distance
            label = f"{cand.symbol} {cand.side} p={cand.p_up:.2f} conf={cand.confidence:.2f} vol={volume} risk={actual_risk:.0f} {acct['currency']} ({risk_pct:.2%}) sl={sl:.{int(info.digits)}f}"
            result = broker.market_order(cand.symbol, cand.side, volume, sl, comment=f"GP2 {cand.forecast_id}", dry_run=self.dry_run)
            if not result["ok"]:
                tag = " (market closed)" if result.get("retcode") == broker.RETCODE_MARKET_CLOSED else ""
                self._say(f"entry FAILED {label}: {result.get('retcode')} {result.get('comment')}{tag}")
                continue
            exposure.append({"symbol": cand.symbol, "cluster": cand.cluster, "side": cand.side, "risk_pct": risk_pct})
            if self.dry_run:
                self._say(f"[dry] would open {label} margin={result.get('margin')}")
                continue
            ticket = self._position_ticket(result, cand.symbol)
            self.ledger.add({
                "id": uuid.uuid4().hex[:12],
                "forecast_id": cand.forecast_id,
                "ticket": ticket,
                "order": result.get("order"),
                "deal": result.get("deal"),
                "symbol": cand.symbol,
                "cluster": cand.cluster,
                "side": cand.side,
                "volume": result.get("volume") or volume,
                "entry_bar": pack["as_of_bar"],
                "entry_utc": now.isoformat(),
                "entry_price": round(float(result.get("price") or entry_ref), int(info.digits)),
                "sl": round(sl, int(info.digits)),
                "atr": cand.atr,
                "stop_atr": self.limits.stop_atr,
                "risk_money": round(actual_risk, 2),
                "risk_pct": round(risk_pct, 5),
                "p_up_10d": cand.p_up,
                "confidence": cand.confidence,
                "edge_atr": round(cand.edge_atr, 3),
                "cost_atr": cand.cost_atr,
                "notes": cand.notes + ([note] if note else []),
                "status": "open",
            })
            opened += 1
            self._say(f"opened {label} fill={float(result.get('price') or entry_ref):.{int(info.digits)}f}")
        return opened

    @staticmethod
    def _position_ticket(result: dict[str, Any], symbol: str) -> int:
        """Position id of a fresh market fill (deal -> position_id; falls back to the order id)."""
        deal = int(result.get("deal") or 0)
        if deal:
            rows = broker.mt5.history_deals_get(ticket=deal)
            if rows:
                return int(rows[0].position_id)
        for pos in broker.mt5.positions_get(symbol=symbol) or []:
            if int(pos.identifier) == int(result.get("order") or -1):
                return int(pos.ticket)
        return int(result.get("order") or 0)

    # ---------------------------------------------------------------- run
    def run(self, pack: dict[str, Any], forecasts: list[dict[str, Any]], closes: ClosesFn, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        bar = str(pack["as_of_bar"])
        today_rows = [r for r in forecasts if r.get("ok") and str(r.get("bar_date")) == bar]
        today = {r["symbol"]: r for r in today_rows}
        acct = broker.account()
        self._say(f"execution start bar={bar} dry_run={self.dry_run} equity={acct['equity']:.0f} {acct['currency']} forecasts_today={len(today_rows)} open={len(self.ledger.open_rows())}")
        summary: dict[str, Any] = {"bar": bar, "reconciled": 0, "closed": 0, "opened": 0, "paused": False, "halted": False}
        summary["reconciled"] = self.reconcile(now)
        if self._halted():
            self._say("HALT file present: no exits, no entries")
            summary["halted"] = True
        else:
            summary["paused"] = self.drawdown_check(acct, now)
            summary["closed"] = self.run_exits(today, closes, now)
            if summary["paused"]:
                self._say("paused: exits only, no new entries")
            elif not today_rows:
                self._say("no forecasts for today's bar: no new entries")
            else:
                acct = broker.account()
                summary["opened"] = self.run_entries(pack, today_rows, acct, now)
        if not self.dry_run:
            self.ledger.save()
            save_state(self.state_path, self.state)
        open_rows = self.ledger.open_rows()
        summary["open_after"] = len(open_rows)
        summary["open_risk_pct"] = round(sum(float(r.get("risk_pct", 0)) for r in open_rows), 4)
        self._say(f"execution end open={summary['open_after']} risk={summary['open_risk_pct']:.2%} opened={summary['opened']} closed={summary['closed']}")
        return summary

    def write_report(self, now: datetime) -> None:
        path = self.log_dir / "exec_report.md"
        open_rows = self.ledger.open_rows()
        lines = [f"# Execution report {now.strftime('%Y-%m-%d %H:%M')} UTC", ""]
        lines += ["## Today", ""] + [f"- {line}" for line in self.report] + [""]
        lines += ["## Open positions", "", "| symbol | side | vol | entry bar | entry | SL | risk % | p | conf | unrealized |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in open_rows:
            lines.append(f"| {r['symbol']} | {r['side']} | {r['volume']} | {r['entry_bar']} | {r['entry_price']} | {r['sl']} | {float(r['risk_pct']):.2%} | {r['p_up_10d']} | {r['confidence']} | {r.get('unrealized', '')} |")
        closed = [r for r in self.ledger.rows if r.get("status") == "closed"]
        lines += ["", f"## Closed ({len(closed)})", "", "| symbol | side | entry bar | exit | reason | net | R |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for r in closed[-30:]:
            lines.append(f"| {r['symbol']} | {r['side']} | {r['entry_bar']} | {str(r.get('exit_utc', ''))[:10]} | {r.get('exit_reason')} | {r.get('net')} | {r.get('pnl_r')} |")
        if closed:
            total_r = sum(float(r.get("pnl_r") or 0) for r in closed)
            lines += ["", f"closed trades: {len(closed)}, total R: {total_r:+.2f}, mean R: {total_r / len(closed):+.3f}"]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
