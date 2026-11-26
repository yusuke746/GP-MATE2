from datetime import UTC, datetime, timedelta

from gpmate2.exec.watcher import adverse_atr, parse_callback, pending_proposals
from gpmate2.notify.telegram import parse_update


def test_adverse_atr_sign_by_side():
    long_row = {"side": "long", "entry_price": 100.0, "atr": 2.0}
    assert adverse_atr(long_row, 96.0) == 2.0  # 4 points against a long = 2 ATR
    assert adverse_atr(long_row, 102.0) == -1.0  # in profit
    short_row = {"side": "short", "entry_price": 100.0, "atr": 2.0}
    assert adverse_atr(short_row, 104.0) == 2.0
    assert adverse_atr({"side": "long", "entry_price": 1.0, "atr": 0}, 0.9) == 0.0


def test_parse_callback_and_update():
    assert parse_callback("ok:abc") == ("ok", "abc")
    assert parse_callback("no:abc") == ("no", "abc")
    assert parse_callback("maybe:abc") is None
    assert parse_callback("ok:") is None
    cb = parse_update({"callback_query": {"id": "7", "data": "ok:abc", "message": {"message_id": 3, "chat": {"id": 42}}}})
    assert cb == {"kind": "callback", "chat_id": "42", "data": "ok:abc", "callback_id": "7", "message_id": 3}
    msg = parse_update({"message": {"chat": {"id": 42}, "text": " /status "}})
    assert msg == {"kind": "command", "chat_id": "42", "text": "/status"}
    assert parse_update({"edited_message": {}}) is None


def test_pending_proposals_filters_decided_and_expired():
    now = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
    state = {"proposals": {
        "a": {"id": "a", "decision": None, "expires_utc": (now + timedelta(minutes=30)).isoformat()},
        "b": {"id": "b", "decision": "rejected", "expires_utc": (now + timedelta(minutes=30)).isoformat()},
        "c": {"id": "c", "decision": None, "expires_utc": (now - timedelta(minutes=1)).isoformat()},
    }}
    assert [p["id"] for p in pending_proposals(state, now)] == ["a"]
