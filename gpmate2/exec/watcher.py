"""Intraday watcher: rule-based position monitoring, event-triggered LLM re-checks,
Telegram approval before anything other than a retry of a planned exit is done.

Runs between the daily 08:15 JST cycles (see scripts/watch.py). Per tick:

1. Skip while run_daily holds logs/daily.lock.
2. Reconcile the ledger with MT5 (stop-loss hits, manual closes) and report them.
3. Retry exits the daily run could not send (market closed) - no approval needed,
   the decision was already taken by the daily rules.
4. Checks on every open position: SL still attached, adverse move in ATR since
   entry; on the account: margin level, month-to-date drawdown; each alert once.
5. Triggers for an LLM re-check (only when an LLM is configured): adverse move
   >= 2 ATR (once per position) or a high-impact calendar event for the
   instrument's currencies released in the last 45 minutes (once per event).
   The model may use web search; it answers hold / close with a reason. A
   "close" becomes a proposal sent to Telegram with approve / reject buttons
   and expires after 90 minutes. Every proposal (and every "hold") is logged to
   logs/proposals.jsonl with the price at the time, so the layer can be scored.
6. Telegram commands: /status, /report, /halt, /resume, /help.

Nothing here opens new positions.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from gpmate2.data import calendar as cal
from gpmate2.exec import broker
from gpmate2.exec.engine import Engine
from gpmate2.exec.ledger import Ledger, close_row, load_state, save_state
from gpmate2.exec.rules import Limits
from gpmate2.forecast.llm import LLM
from gpmate2.forecast.runner import read_jsonl
from gpmate2.notify.telegram import Telegram, parse_update
from gpmate2.universe import by_symbol

LOGGER = logging.getLogger(__name__)

ADVERSE_ALERT_ATR = 2.0
EVENT_LOOKBACK_MIN = 45
PROPOSAL_TTL_MIN = 90
MARGIN_LEVEL_ALERT = 300.0  # percent
DD_ALERT = 0.07  # month-to-date, before the -10% pause
LOCK_MAX_AGE_MIN = 30

RECHECK_SYSTEM = """You are the risk desk of a systematic macro portfolio. A position was opened on a
10-trading-day directional forecast made by another model. Something happened intraday
(given as `trigger`). Decide whether the ORIGINAL THESIS is now invalidated.

Rules:
- Default is "hold". Ordinary volatility inside the 3 ATR disaster stop is not a reason to close.
- Recommend "close" only when the forecast's own invalidation condition has clearly been met,
  or a scheduled/unscheduled event changed the fundamental picture against the position
  (central bank surprise, geopolitical shock, data far outside consensus).
- You may use web search to find out what actually happened in the last hours. Cite what you found.
- Never suggest adding, reversing or moving the stop.

Answer with ONE JSON object only:
{"action": "hold" | "close", "confidence": 0.0-1.0, "what_happened": "<1-2 sentences, Japanese>",
 "reason": "<1-2 sentences, Japanese>", "sources": ["<url>", ...]}"""


def adverse_atr(row: dict[str, Any], price: float) -> float:
    """How far price has moved against the position since entry, in entry-time ATR (negative = in profit)."""
    atr = float(row.get("atr") or 0.0)
    if atr <= 0:
        return 0.0
    entry = float(row["entry_price"])
    move = (entry - price) if row["side"] == "long" else (price - entry)
    return move / atr


def pending_proposals(state: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    out = []
    for prop in state.get("proposals", {}).values():
        if prop.get("decision") is None and datetime.fromisoformat(prop["expires_utc"]) > now:
            out.append(prop)
    return out


def parse_callback(data: str) -> tuple[str, str] | None:
    """'ok:<id>' / 'no:<id>' -> (verb, id)."""
    if ":" not in data:
        return None
    verb, _, pid = data.partition(":")
    return (verb, pid) if verb in ("ok", "no") and pid else None


class Watcher:
    def __init__(self, log_dir: Path, limits: Limits, telegram: Telegram, llm: LLM | None = None, dry_run: bool = False) -> None:
        self.log_dir = Path(log_dir)
        self.limits = limits
        self.tg = telegram
        self.llm = llm
        self.dry_run = dry_run
        self.state_path = self.log_dir / "watch_state.json"
        self.state = load_state(self.state_path)
        self.state.setdefault("alerts", {})
        self.state.setdefault("proposals", {})
        self.state.setdefault("tg_offset", 0)
        if not self.tg.chat_id and self.state.get("chat_id"):
            self.tg.chat_id = str(self.state["chat_id"])
        self._events: list[dict[str, Any]] = []
        self._events_fetched: datetime | None = None

    # ------------------------------------------------------------- helpers
    def _save(self) -> None:
        save_state(self.state_path, self.state)

    def _log_event(self, kind: str, **fields: Any) -> None:
        row = {"ts_utc": datetime.now(UTC).isoformat(), "kind": kind, **fields}
        with (self.log_dir / "watch_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def _alert(self, key: str, text: str, now: datetime, once_per_hours: float | None = None) -> bool:
        """Send `text` unless the same key was alerted (within once_per_hours, or ever when None)."""
        last = self.state["alerts"].get(key)
        if last and (once_per_hours is None or datetime.fromisoformat(last) > now - timedelta(hours=once_per_hours)):
            return False
        self.state["alerts"][key] = now.isoformat()
        LOGGER.info("ALERT %s: %s", key, text.replace("\n", " | "))
        self._log_event("alert", key=key, text=text)
        self.tg.send(text)
        return True

    def _daily_locked(self, now: datetime) -> bool:
        lock = self.log_dir / "daily.lock"
        if not lock.exists():
            return False
        age = now - datetime.fromtimestamp(lock.stat().st_mtime, tz=UTC)
        return age < timedelta(minutes=LOCK_MAX_AGE_MIN)

    def _calendar(self, now: datetime) -> list[dict[str, Any]]:
        if self._events_fetched is None or now - self._events_fetched > timedelta(minutes=30):
            try:
                self._events = cal.fetch_events()
            except Exception as exc:  # pragma: no cover
                LOGGER.warning("calendar fetch failed: %s", exc)
                self._events = []
            self._events_fetched = now
        return self._events

    def _recent_high_impact(self, currencies: tuple[str, ...], now: datetime) -> list[dict[str, Any]]:
        out = []
        for event in self._calendar(now):
            when = event.get("when_utc")
            if when is None or event.get("impact") != "high" or event.get("currency") not in currencies:
                continue
            if now - timedelta(minutes=EVENT_LOOKBACK_MIN) <= when <= now:
                out.append(event)
        return out

    @staticmethod
    def _forecast_for(row: dict[str, Any], forecasts: list[dict[str, Any]]) -> dict[str, Any] | None:
        for f in forecasts:
            if f.get("id") == row.get("forecast_id"):
                return f
        return None

    @staticmethod
    def _h1_context(symbol: str, bars: int = 24) -> dict[str, Any]:
        rates = broker.mt5.copy_rates_from_pos(symbol, broker.mt5.TIMEFRAME_H1, 0, bars)
        if rates is None or len(rates) == 0:
            return {}
        highs = [float(r["high"]) for r in rates]
        lows = [float(r["low"]) for r in rates]
        closes = [float(r["close"]) for r in rates]
        return {"h1_bars": len(rates), "last": closes[-1], "high_24h": max(highs), "low_24h": min(lows), "close_24h_ago": closes[0], "last_6_closes": closes[-6:]}

    # ---------------------------------------------------------------- tick
    def tick(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        summary: dict[str, Any] = {"skipped": False, "reconciled": 0, "retried": 0, "alerts": 0, "rechecks": 0, "proposals": 0}
        if self._daily_locked(now):
            summary["skipped"] = "daily run in progress"
            return summary
        ledger = Ledger(self.log_dir / "positions.jsonl")
        engine = Engine(self.log_dir, self.limits, dry_run=self.dry_run)
        engine.ledger = ledger

        # 1. reconcile: positions the broker closed (SL) since the last look
        before = {r["ticket"] for r in ledger.open_rows()}
        summary["reconciled"] = engine.reconcile(now)
        if summary["reconciled"]:
            for row in ledger.rows:
                if row["ticket"] in before and row.get("status") == "closed":
                    self._alert(f"closed:{row['ticket']}", f"決済 {row['symbol']} {row['side']} ({row.get('exit_reason')}) net {row.get('net')} JPY, R {row.get('pnl_r')}", now)
            ledger.save()

        acct = broker.account()
        equity = float(acct["equity"])
        positions = {p["ticket"]: p for p in broker.open_positions()}
        forecasts = read_jsonl(self.log_dir / "forecasts.jsonl")

        # 2. retry exits the daily run could not send
        for row in ledger.open_rows():
            reason = row.get("exit_pending")
            if not reason:
                continue
            result = broker.close_position(row, comment=f"GP2 exit {reason}", dry_run=self.dry_run)
            if not result["ok"]:
                LOGGER.info("retry exit %s still failing: %s %s", row["symbol"], result.get("retcode"), result.get("comment"))
                continue
            if self.dry_run:
                LOGGER.info("[dry] would retry exit %s (%s)", row["symbol"], reason)
                continue
            close_row(row, broker.position_deals(int(row["ticket"])), reason, now.isoformat())
            row.pop("exit_pending", None)
            ledger.save()
            summary["retried"] += 1
            self._alert(f"retried:{row['ticket']}", f"遅れて決済 {row['symbol']} {row['side']} ({reason}) net {row.get('net')} JPY, R {row.get('pnl_r')}", now)

        # 3. account-level checks
        month = now.strftime("%Y-%m")
        start = float(engine.state.get("month_start_equity", {}).get(month, equity))
        dd = (start - equity) / start if start else 0.0
        if dd >= DD_ALERT:
            summary["alerts"] += self._alert(f"dd:{month}:{int(dd * 100)}", f"月初比 -{dd:.1%} (有効証拠金 {equity:,.0f} / 月初 {start:,.0f})。-10% で新規停止。", now)
        info = broker.mt5.account_info()
        margin_level = float(getattr(info, "margin_level", 0.0) or 0.0)
        if margin_level and margin_level < MARGIN_LEVEL_ALERT:
            summary["alerts"] += self._alert("margin", f"証拠金維持率 {margin_level:.0f}% (警告 {MARGIN_LEVEL_ALERT:.0f}%)", now, once_per_hours=6)
        if (self.log_dir / "HALT").exists():
            summary["alerts"] += self._alert("halt", "HALT ファイルがあるため日次の新規・決済は止まっています(照合のみ)。", now, once_per_hours=24)

        # 4. per-position checks and re-check triggers
        for row in ledger.open_rows():
            pos = positions.get(int(row["ticket"]))
            if pos is None:
                continue  # closed since positions_get; next tick reconciles
            if not pos["sl"]:
                summary["alerts"] += self._alert(f"nosl:{row['ticket']}", f"{row['symbol']} に SL がありません (想定 {row.get('sl')})", now, once_per_hours=6)
            tick = broker.mt5.symbol_info_tick(row["symbol"])
            if tick is None:
                continue
            price = float(tick.bid if row["side"] == "long" else tick.ask)
            adverse = adverse_atr(row, price)
            inst = by_symbol(row["symbol"])
            triggers: list[dict[str, Any]] = []
            if adverse >= ADVERSE_ALERT_ATR and f"adverse2:{row['ticket']}" not in self.state["alerts"]:
                summary["alerts"] += self._alert(f"adverse2:{row['ticket']}", f"{row['symbol']} {row['side']} が建値から {adverse:.1f} ATR 逆行 (価格 {price}, SL {row.get('sl')}, 含み {pos['profit']:+.0f} JPY)", now)
                triggers.append({"type": "adverse_move", "adverse_atr": round(adverse, 2)})
            if inst:
                for event in self._recent_high_impact(inst.currencies, now):
                    key = f"event:{row['ticket']}:{event.get('title')}:{event['when_utc'].isoformat()}"
                    if key in self.state["alerts"]:
                        continue
                    self.state["alerts"][key] = now.isoformat()
                    triggers.append({"type": "high_impact_event", "event": cal._serial(event)})
            for trigger in triggers:
                if self.llm is None:
                    continue
                summary["rechecks"] += 1
                if self._recheck(row, pos, price, adverse, trigger, forecasts, now):
                    summary["proposals"] += 1

        self._save()
        return summary

    # ------------------------------------------------------------ re-check
    def _recheck(self, row: dict[str, Any], pos: dict[str, Any], price: float, adverse: float, trigger: dict[str, Any], forecasts: list[dict[str, Any]], now: datetime) -> bool:
        forecast = self._forecast_for(row, forecasts) or {}
        payload = {
            "now_utc": now.isoformat(),
            "position": {"symbol": row["symbol"], "side": row["side"], "entry_bar": row["entry_bar"], "entry_price": row["entry_price"], "sl": row["sl"], "atr_d1_at_entry": row["atr"], "current_price": price, "adverse_move_atr": round(adverse, 2), "unrealized_jpy": pos.get("profit")},
            "forecast": {k: forecast.get(k) for k in ("p_up_10d", "confidence", "reasons", "invalidation", "regime") if k in forecast},
            "trigger": trigger,
            "recent_h1": self._h1_context(row["symbol"]),
        }
        result = self.llm.json_call(RECHECK_SYSTEM, payload, tools=[{"type": "web_search"}])
        if not result.ok or not result.payload:
            LOGGER.warning("recheck %s failed: %s", row["symbol"], result.error)
            self._log_event("recheck_failed", ticket=row["ticket"], symbol=row["symbol"], trigger=trigger, error=result.error)
            return False
        verdict = result.payload
        action = str(verdict.get("action", "hold")).lower()
        prop = {
            "id": uuid.uuid4().hex[:10],
            "ts_utc": now.isoformat(),
            "ticket": row["ticket"],
            "symbol": row["symbol"],
            "side": row["side"],
            "trigger": trigger,
            "action": action,
            "confidence": verdict.get("confidence"),
            "what_happened": verdict.get("what_happened"),
            "reason": verdict.get("reason"),
            "sources": verdict.get("sources"),
            "price_at": price,
            "unrealized_at": pos.get("profit"),
            "model": result.model,
            "tokens": result.usage.get("total_tokens"),
            "decision": None,
            "expires_utc": (now + timedelta(minutes=PROPOSAL_TTL_MIN)).isoformat(),
        }
        with (self.log_dir / "proposals.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(prop, ensure_ascii=False, default=str) + "\n")
        if action != "close":
            self.tg.send(f"再判定 {row['symbol']} {row['side']}: 持続 (確信 {verdict.get('confidence')})\n{verdict.get('what_happened')}\n{verdict.get('reason')}")
            return False
        text = (f"提案 {prop['id']}: {row['symbol']} {row['side']} を決済\n"
                f"きっかけ: {trigger['type']} / 建値 {row['entry_price']} → 現在 {price} ({adverse:+.1f} ATR 逆行, 含み {pos.get('profit'):+.0f} JPY)\n"
                f"起きたこと: {verdict.get('what_happened')}\n理由: {verdict.get('reason')}\n確信 {verdict.get('confidence')} / {PROPOSAL_TTL_MIN} 分で失効")
        prop["message_id"] = self.tg.send(text, buttons=[("承認して決済", f"ok:{prop['id']}"), ("却下", f"no:{prop['id']}")])
        self.state["proposals"][prop["id"]] = prop
        self._save()
        return True

    # ------------------------------------------------------------ telegram
    def poll_telegram(self, now: datetime | None = None) -> int:
        """Handle button presses and commands. Returns the number of updates processed."""
        now = now or datetime.now(UTC)
        if not self.tg.enabled:
            return 0
        updates = self.tg.updates(int(self.state.get("tg_offset", 0)))
        for update in updates:
            self.state["tg_offset"] = int(update["update_id"]) + 1
            item = parse_update(update)
            if not item:
                continue
            if not self.tg.chat_id:
                if item["kind"] == "command":
                    self.tg.chat_id = item["chat_id"]
                    self.state["chat_id"] = item["chat_id"]
                    self.tg.send("GP-MATE2 watcher 接続完了。/help でコマンド一覧。")
                continue
            if item["chat_id"] != self.tg.chat_id:
                LOGGER.warning("ignoring update from chat %s", item["chat_id"])
                continue
            if item["kind"] == "callback":
                self._handle_callback(item, now)
            else:
                self._handle_command(item["text"], now)
        self._expire_proposals(now)
        self._save()
        return len(updates)

    def _handle_callback(self, item: dict[str, Any], now: datetime) -> None:
        parsed = parse_callback(item["data"])
        if not parsed:
            return
        verb, pid = parsed
        prop = self.state["proposals"].get(pid)
        if not prop:
            self.tg.answer_callback(item["callback_id"], "不明な提案")
            return
        if prop.get("decision") is not None:
            self.tg.answer_callback(item["callback_id"], f"既に {prop['decision']}")
            return
        if datetime.fromisoformat(prop["expires_utc"]) <= now:
            prop["decision"] = "expired"
            self.tg.answer_callback(item["callback_id"], "失効済み")
            return
        if verb == "no":
            prop["decision"] = "rejected"
            prop["decided_utc"] = now.isoformat()
            self.tg.answer_callback(item["callback_id"], "却下")
            self.tg.send(f"却下 {pid}: {prop['symbol']} はそのまま")
        else:
            prop["decision"] = "approved"
            prop["decided_utc"] = now.isoformat()
            self.tg.answer_callback(item["callback_id"], "承認")
            self._execute_close(prop, now)
        if prop.get("message_id"):
            self.tg.edit_buttons(int(prop["message_id"]), None)
        self._log_event("proposal_decision", **{k: prop.get(k) for k in ("id", "ticket", "symbol", "decision", "executed", "net", "pnl_r")})

    def _execute_close(self, prop: dict[str, Any], now: datetime) -> None:
        ledger = Ledger(self.log_dir / "positions.jsonl")
        row = ledger.by_ticket(int(prop["ticket"]))
        if row is None or row.get("status") != "open":
            prop["executed"] = False
            self.tg.send(f"{prop['symbol']} は既に閉じています")
            return
        result = broker.close_position(row, comment=f"GP2 exit approved {prop['id']}", dry_run=self.dry_run)
        if not result["ok"]:
            prop["executed"] = False
            row["exit_pending"] = "approved"
            ledger.save()
            self.tg.send(f"決済失敗 {prop['symbol']}: {result.get('retcode')} {result.get('comment')}。市場が開いたら再試行します。")
            return
        if self.dry_run:
            prop["executed"] = "dry"
            self.tg.send(f"[dry] {prop['symbol']} を決済するところ")
            return
        close_row(row, broker.position_deals(int(row["ticket"])), "approved", now.isoformat())
        row["proposal_id"] = prop["id"]
        ledger.save()
        prop["executed"] = True
        prop["net"] = row.get("net")
        prop["pnl_r"] = row.get("pnl_r")
        self.tg.send(f"決済済み {prop['symbol']} {prop['side']}: net {row.get('net')} JPY, R {row.get('pnl_r')}")

    def _expire_proposals(self, now: datetime) -> None:
        for prop in self.state["proposals"].values():
            if prop.get("decision") is None and datetime.fromisoformat(prop["expires_utc"]) <= now:
                prop["decision"] = "expired"
                if prop.get("message_id"):
                    self.tg.edit_buttons(int(prop["message_id"]), None)
                self.tg.send(f"提案 {prop['id']} ({prop['symbol']}) は失効しました。建玉はそのまま。")

    def _handle_command(self, text: str, now: datetime) -> None:
        cmd = text.split()[0].lower() if text else ""
        if cmd in ("/status", "/s"):
            self.tg.send(self.status_text())
        elif cmd == "/report":
            path = self.log_dir / "exec_report.md"
            self.tg.send(path.read_text(encoding="utf-8")[:3900] if path.exists() else "レポートなし")
        elif cmd == "/halt":
            (self.log_dir / "HALT").write_text(f"telegram {now.isoformat()}\n", encoding="utf-8")
            self.tg.send("HALT を置きました。日次の新規・決済は止まります(SL は有効)。/resume で解除。")
        elif cmd == "/resume":
            halt = self.log_dir / "HALT"
            if halt.exists():
                halt.unlink()
            self.tg.send("HALT を解除しました。")
        elif cmd in ("/help", "/start"):
            self.tg.send("/status 建玉と口座\n/report 日次レポート\n/halt 全停止(照合のみ)\n/resume 停止解除")
        else:
            self.tg.send("不明なコマンド。/help")

    def status_text(self) -> str:
        try:
            acct = broker.account()
            positions = {p["ticket"]: p for p in broker.open_positions()}
        except Exception as exc:
            return f"MT5 に接続できません: {exc}"
        ledger = Ledger(self.log_dir / "positions.jsonl")
        lines = [f"有効証拠金 {acct['equity']:,.0f} {acct['currency']} (残高 {acct['balance']:,.0f})"]
        total = 0.0
        for row in ledger.open_rows():
            pos = positions.get(int(row["ticket"]))
            profit = pos["profit"] if pos else float("nan")
            total += profit if pos else 0.0
            lines.append(f"{row['symbol']} {row['side']} {row['volume']} 建値 {row['entry_price']} 含み {profit:+.0f} リスク {row['risk_pct']:.2%}")
        lines.append(f"建玉 {len(ledger.open_rows())}  含み合計 {total:+.0f}")
        pend = pending_proposals(self.state, datetime.now(UTC))
        if pend:
            lines.append(f"承認待ち: {', '.join(p['id'] + ' ' + p['symbol'] for p in pend)}")
        return "\n".join(lines)
