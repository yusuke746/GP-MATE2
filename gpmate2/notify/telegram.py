"""Minimal Telegram Bot API client: send messages with inline buttons, poll updates.

Only one chat is ever talked to: TELEGRAM_CHAT_ID from .env, or the chat that
first messages the bot (stored by the watcher). Commands and button presses from
any other chat are ignored.
"""

from __future__ import annotations

import logging
from typing import Any

import requests

LOGGER = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
TIMEOUT = 15


class Telegram:
    def __init__(self, token: str, chat_id: str = "") -> None:
        self.token = token.strip()
        self.chat_id = str(chat_id).strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _call(self, method: str, **params: Any) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            resp = requests.post(API.format(token=self.token, method=method), json=params, timeout=TIMEOUT)
            data = resp.json()
        except Exception as exc:  # network / JSON
            LOGGER.warning("telegram %s failed: %s", method, exc)
            return None
        if not data.get("ok"):
            LOGGER.warning("telegram %s rejected: %s", method, data.get("description"))
            return None
        return data.get("result")

    def send(self, text: str, buttons: list[tuple[str, str]] | None = None) -> int | None:
        """Send plain text (no markdown parsing). buttons = [(label, callback_data)] on one row."""
        if not self.enabled or not self.chat_id:
            LOGGER.info("telegram (not configured) %s", text.replace("\n", " | "))
            return None
        params: dict[str, Any] = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in buttons]]}
        result = self._call("sendMessage", **params)
        return int(result["message_id"]) if result else None

    def edit_buttons(self, message_id: int, buttons: list[tuple[str, str]] | None) -> None:
        """Replace (or remove, with None) the buttons of an earlier message."""
        if not self.enabled or not self.chat_id:
            return
        markup = {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in buttons]]} if buttons else {"inline_keyboard": []}
        self._call("editMessageReplyMarkup", chat_id=self.chat_id, message_id=message_id, reply_markup=markup)

    def updates(self, offset: int) -> list[dict[str, Any]]:
        result = self._call("getUpdates", offset=offset, timeout=0, allowed_updates=["message", "callback_query"])
        return list(result or [])

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])


def parse_update(update: dict[str, Any]) -> dict[str, Any] | None:
    """Flatten an update into {kind: 'command'|'callback', chat_id, text|data, callback_id}."""
    if "callback_query" in update:
        cq = update["callback_query"]
        chat = (cq.get("message") or {}).get("chat") or {}
        return {"kind": "callback", "chat_id": str(chat.get("id", "")), "data": str(cq.get("data", "")), "callback_id": str(cq.get("id", "")), "message_id": (cq.get("message") or {}).get("message_id")}
    if "message" in update:
        msg = update["message"]
        return {"kind": "command", "chat_id": str((msg.get("chat") or {}).get("id", "")), "text": str(msg.get("text", "")).strip()}
    return None
