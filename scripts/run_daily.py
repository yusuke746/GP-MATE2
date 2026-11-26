"""Daily entry point: data pack -> cluster forecasts -> resolve/scorecard -> execution.

Run once after the D1 rollover (XM server midnight = about 07:05 JST).
Safe to rerun: forecasts are deduplicated per bar, and the engine never opens
a second position in a symbol it already holds.

    python scripts/run_daily.py                    # full run (orders on the account in .env)
    python scripts/run_daily.py --dry-run          # everything, but orders stop at order_check
    python scripts/run_daily.py --stage forecast   # pack + forecasts + scorecard, no execution
    python scripts/run_daily.py --stage execute    # execution only, on the latest pack/forecasts
    python scripts/run_daily.py --no-llm           # pack + scoring only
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
from gpmate2.exec.engine import Engine  # noqa: E402
from gpmate2.exec.rules import load_limits  # noqa: E402
from gpmate2.forecast.llm import LLM  # noqa: E402
from gpmate2.forecast.runner import read_jsonl, run_forecasts, write_jsonl  # noqa: E402
from gpmate2.scoring.resolve import resolve_rows  # noqa: E402
from gpmate2.scoring.score import format_report, model_comparison, scorecard  # noqa: E402

LOGGER = logging.getLogger("gpmate2.daily")


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "run_daily.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )


def latest_pack(log_dir: Path) -> Path | None:
    packs = sorted((log_dir / "packs").glob("*.json"))
    return packs[-1] if packs else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", choices=("all", "forecast", "execute"), default="all")
    parser.add_argument("--dry-run", action="store_true", help="execution runs order_check only; nothing is sent")
    parser.add_argument("--no-llm", action="store_true", help="build the pack and score, skip the forecasts")
    parser.add_argument("--no-pack", action="store_true", help="reuse --pack (or the latest pack) instead of fetching data")
    parser.add_argument("--pack", type=Path, help="pack JSON to reuse with --no-pack")
    parser.add_argument("--no-resolve", action="store_true", help="skip labelling and scoring")
    args = parser.parse_args()

    settings = SETTINGS
    setup_logging(settings.log_dir)
    forecasts_path = settings.log_dir / "forecasts.jsonl"
    shadow_path = settings.log_dir / "forecasts_shadow.jsonl"  # second model, scored but never traded
    now = datetime.now(UTC)
    LOGGER.info("run_daily start stage=%s dry_run=%s model=%s", args.stage, args.dry_run, settings.model_forecast)
    lock = settings.log_dir / "daily.lock"  # the intraday watcher skips its checks while this exists
    lock.write_text(now.isoformat(), encoding="utf-8")
    try:
        return _run(args, parser, settings, forecasts_path, shadow_path, now)
    finally:
        lock.unlink(missing_ok=True)


def _run(args, parser, settings, forecasts_path, shadow_path, now) -> int:
    with MT5Session(settings) as session:
        if args.no_pack or args.stage == "execute":
            path = args.pack or latest_pack(settings.log_dir)
            if not path:
                parser.error("no pack available; run the forecast stage first")
            pack = load_pack(path)
            LOGGER.info("pack loaded %s as_of_bar=%s", path, pack.get("as_of_bar"))
        else:
            pack = build_pack(session, settings, now)
            path = save_pack(pack, settings.log_dir)
            LOGGER.info("pack saved %s instruments=%d warnings=%d", path, len(pack["instruments"]), len(pack["warnings"]))
            for warning in pack["warnings"]:
                LOGGER.warning("pack: %s", warning)

        if args.stage != "execute" and not args.no_llm:
            if not pack.get("as_of_bar") or not pack["instruments"]:
                LOGGER.error("pack is empty; no forecasts")
                return 2
            llm = LLM(settings.openai_api_key, settings.model_forecast)
            summary = run_forecasts(pack, llm, forecasts_path, now)
            LOGGER.info("forecasts %s", summary)
            if settings.model_shadow:
                shadow = run_forecasts(pack, LLM(settings.openai_api_key, settings.model_shadow), shadow_path, now)
                LOGGER.info("shadow forecasts (%s) %s", settings.model_shadow, shadow)

        rows = read_jsonl(forecasts_path)
        if args.stage != "execute" and not args.no_resolve:
            resolved = resolve_rows(rows, lambda symbol, start: session.closes_since(symbol, start), now)
            if resolved:
                write_jsonl(forecasts_path, rows)
            LOGGER.info("resolved %d forecasts", resolved)
            report = format_report(scorecard(rows))
            shadow_rows = read_jsonl(shadow_path)
            if shadow_rows:
                if resolve_rows(shadow_rows, lambda symbol, start: session.closes_since(symbol, start), now):
                    write_jsonl(shadow_path, shadow_rows)
                by_model = {f"{settings.model_forecast} (traded)": rows, f"{settings.model_shadow or 'shadow'} (shadow)": shadow_rows}
                report += "\n" + model_comparison(by_model)
            (settings.log_dir / "score_report.md").write_text(report, encoding="utf-8")
            print(report)

        if args.stage != "forecast":
            engine = Engine(settings.log_dir, load_limits(), dry_run=args.dry_run)
            summary = engine.run(pack, rows, lambda symbol, start: session.closes_since(symbol, start), now)
            engine.write_report(now)
            LOGGER.info("execution %s", summary)
    LOGGER.info("run_daily end")
    return 0


if __name__ == "__main__":
    sys.exit(main())
