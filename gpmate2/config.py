"""Settings loaded from the repo-root .env (never printed, never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_int(name: str) -> int | None:
    raw = _env(name)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Settings:
    mt5_login: int | None
    mt5_password: str
    mt5_server: str
    mt5_path: str
    openai_api_key: str
    fred_api_key: str
    model_forecast: str
    model_shadow: str  # optional second forecaster, scored but never traded
    model_watch: str  # model for intraday re-checks (web search); empty = model_forecast
    telegram_token: str
    telegram_chat_id: str
    log_dir: Path
    horizon_days: int = 10
    universe_bars: int = 320  # D1 bars fetched per instrument (200-day SMA + margin)


def load_settings() -> Settings:
    log_dir = ROOT / _env("LOG_DIR", "logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        mt5_login=_env_int("MT5_LOGIN"),
        mt5_password=_env("MT5_PASSWORD"),
        mt5_server=_env("MT5_SERVER"),
        mt5_path=_env("MT5_PATH"),
        openai_api_key=_env("OPENAI_API_KEY"),
        fred_api_key=_env("FRED_API_KEY"),
        model_forecast=_env("MODEL_FORECAST", "gpt-5.6-terra"),
        model_shadow=_env("MODEL_SHADOW"),
        model_watch=_env("MODEL_WATCH"),
        telegram_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        log_dir=log_dir,
    )


SETTINGS = load_settings()
