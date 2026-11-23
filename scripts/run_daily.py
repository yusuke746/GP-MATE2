"""Daily entry point: data pack -> cluster forecasts -> resolve -> scorecard.

Run once after the D1 rollover (XM server midnight = about 07:05 JST).
No orders are placed. Safe to rerun: forecasts are deduplicated per bar.

    python scripts/run_daily.py            # full run
    python scripts/run_daily.py --no-llm   # pack + scoring only
    python scripts/run_daily.py --pack logs/packs/2026-11-23.json --no-pack
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gpmate2.config import SETTINGS  # noqa: E402
from gpmate2.data.mt5 import MT5Session  # noqa: E402
from gpmate2.data.pack import build_pack, load_pack, save_pack  # noqa: E402
from gpmate2.forecast.llm import LLM  # noqa: E402
from gpmate2.forecast.runner import read_jsonl, run_forecasts, write_jsonl  # noqa: E402
from gpmate2.scoring.resolve import resolve_rows  # noqa: E402
from gpmate2.scoring.score import format_report, scorecard  # noqa: E402

LOGGER = logging.getLogger("gpmate2.daily")


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "run_daily.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-llm", action="store_true", help="build the pack and score, skip the forecasts")
    parser.add_argument("--no-pack", action="store_true", help="reuse --pack instead of fetching data")
    parser.add_argument("--pack", type=Path, help="pack JSON to reuse with --no-pack")
    parser.add_argument("--no-resolve", action="store_true", help="skip labelling and scoring")
    args = parser.parse_args()

    settings = SETTINGS
    setup_logging(settings.log_dir)
    forecasts_path = settings.log_dir / "forecasts.jsonl"
    now = datetime.now(UTC)
    LOGGER.info("run_daily start model=%s", settings.model_forecast)

    with MT5Session(settings) as session:
        if args.no_pack:
            if not args.pack:
                parser.error("--no-pack needs --pack")
            pack = load_pack(args.pack)
        else:
            pack = build_pack(session, settings, now)
            path = save_pack(pack, settings.log_dir)
            LOGGER.info("pack saved %s instruments=%d warnings=%d", path, len(pack["instruments"]), len(pack["warnings"]))
            for warning in pack["warnings"]:
                LOGGER.warning("pack: %s", warning)

        if not args.no_llm:
            if not pack.get("as_of_bar") or not pack["instruments"]:
                LOGGER.error("pack is empty; no forecasts")
                return 2
            llm = LLM(settings.openai_api_key, settings.model_forecast)
            summary = run_forecasts(pack, llm, forecasts_path, now)
            LOGGER.info("forecasts %s", summary)

        if not args.no_resolve:
            rows = read_jsonl(forecasts_path)
            resolved = resolve_rows(rows, lambda symbol, start: session.closes_since(symbol, start), now)
            if resolved:
                write_jsonl(forecasts_path, rows)
            LOGGER.info("resolved %d forecasts", resolved)
            card = scorecard(rows)
            report = format_report(card)
            (settings.log_dir / "score_report.md").write_text(report, encoding="utf-8")
            print(report)
    LOGGER.info("run_daily end")
    return 0


if __name__ == "__main__":
    sys.exit(main())
