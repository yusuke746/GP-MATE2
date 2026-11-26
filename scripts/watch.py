"""Intraday watcher process: Telegram polling every minute, position checks every 15 minutes.

    python scripts/watch.py                 # loop until killed (Task Scheduler "GP-MATE2 watch", at logon)
    python scripts/watch.py --once          # one check + one Telegram poll, then exit
    python scripts/watch.py --dry-run       # never sends orders (retries and approved closes stop at order_check)
    python scripts/watch.py --no-llm        # monitoring and alerts only, no re-checks

Telegram: TELEGRAM_BOT_TOKEN (and optionally TELEGRAM_CHAT_ID) in .env. Without a
chat id the first chat that messages the bot is adopted and remembered in
logs/watch_state.json.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from gpmate2.config import SETTINGS  # noqa: E402
from gpmate2.data.mt5 import MT5Session  # noqa: E402
from gpmate2.exec.rules import load_limits  # noqa: E402
from gpmate2.exec.watcher import Watcher  # noqa: E402
from gpmate2.forecast.llm import LLM  # noqa: E402
from gpmate2.notify.telegram import Telegram  # noqa: E402

LOGGER = logging.getLogger("gpmate2.watch")


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "watch.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-llm", action="store_true")
    parser.add_argument("--check-every", type=int, default=15, help="minutes between position checks")
    parser.add_argument("--poll-every", type=int, default=60, help="seconds between Telegram polls")
    args = parser.parse_args()

    settings = SETTINGS
    setup_logging(settings.log_dir)
    tg = Telegram(settings.telegram_token, settings.telegram_chat_id)
    llm = None if args.no_llm or not settings.openai_api_key else LLM(settings.openai_api_key, settings.model_watch or settings.model_forecast)
    watcher = Watcher(settings.log_dir, load_limits(), tg, llm, dry_run=args.dry_run)
    LOGGER.info("watch start once=%s dry_run=%s telegram=%s llm=%s", args.once, args.dry_run, tg.enabled, llm.model if llm else None)

    def check() -> None:
        try:
            with MT5Session(settings):
                summary = watcher.tick(datetime.now(UTC))
            LOGGER.info("tick %s", summary)
        except Exception as exc:
            LOGGER.exception("tick failed: %s", exc)
            watcher._alert("tick_failed", f"監視の実行に失敗: {exc}", datetime.now(UTC), once_per_hours=3)

    def poll() -> None:
        try:
            if not tg.enabled:  # token added to .env after start: pick it up without a restart
                load_dotenv(ROOT / ".env", override=True)
                tg.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
                tg.chat_id = tg.chat_id or os.getenv("TELEGRAM_CHAT_ID", "").strip()
                if tg.enabled:
                    LOGGER.info("telegram token loaded")
            watcher.poll_telegram(datetime.now(UTC))
        except Exception as exc:
            LOGGER.exception("telegram poll failed: %s", exc)

    if args.once:
        check()
        with MT5Session(settings):
            poll()
        return 0

    last_check = 0.0
    while True:
        now = time.time()
        if now - last_check >= args.check_every * 60:
            check()
            last_check = now
        # approvals need MT5 for the close itself; open a session only while handling updates
        try:
            with MT5Session(settings):
                poll()
        except Exception as exc:
            LOGGER.warning("poll session failed: %s", exc)
        time.sleep(args.poll_every)


if __name__ == "__main__":
    sys.exit(main())
