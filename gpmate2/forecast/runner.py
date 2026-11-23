"""Run the cluster forecasts for one pack and append them to forecasts.jsonl.

Idempotent per (bar_date, symbol): rerunning the same day only fills gaps.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gpmate2.forecast.llm import LLM
from gpmate2.forecast.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_cluster_payload, validate_forecasts
from gpmate2.universe import CLUSTERS

LOGGER = logging.getLogger(__name__)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


def append_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def done_keys(rows: list[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(str(r.get("bar_date")), str(r.get("symbol"))) for r in rows if r.get("ok")}


def run_forecasts(pack: dict[str, Any], llm: LLM, out_path: Path, now: datetime | None = None, clusters: tuple[str, ...] = CLUSTERS) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    bar_date = str(pack["as_of_bar"])
    existing = done_keys(read_jsonl(out_path))
    summary: dict[str, Any] = {"bar_date": bar_date, "written": 0, "skipped": 0, "failed": [], "tokens": 0}
    for cluster in clusters:
        payload = build_cluster_payload(pack, cluster)
        wanted = [s for s in payload["instruments"] if (bar_date, s) not in existing]
        summary["skipped"] += len(payload["instruments"]) - len(wanted)
        if not wanted:
            continue
        payload["instruments"] = {s: payload["instruments"][s] for s in wanted}
        result = llm.json_call(SYSTEM_PROMPT, payload)
        summary["tokens"] += result.usage.get("total_tokens", 0)
        rows, problem = validate_forecasts(result.payload, wanted) if result.ok else ([], result.error)
        if problem:
            LOGGER.warning("cluster %s: %s", cluster, problem)
            summary["failed"].append(f"{cluster}: {problem}")
        records = []
        for row in rows:
            inst = pack["instruments"][row["symbol"]]
            records.append(
                {
                    "id": uuid.uuid4().hex[:12],
                    "ts_utc": now.isoformat(),
                    "bar_date": bar_date,
                    "symbol": row["symbol"],
                    "cluster": cluster,
                    "p0": inst["price"]["close"],
                    "atr_d1": inst["price"]["atr14"],
                    "horizon_days": pack["horizon_days"],
                    "hold_long_atr": inst["costs"].get("hold_long_atr"),
                    "hold_short_atr": inst["costs"].get("hold_short_atr"),
                    **{k: row[k] for k in ("p_up_10d", "confidence", "drivers", "invalidation", "inputs_used", "regime")},
                    "model": result.model,
                    "prompt_version": PROMPT_VERSION,
                    "usage_cluster_call": result.usage,  # shared by every symbol of this cluster call
                    "tokens_per_symbol": round(result.usage.get("total_tokens", 0) / max(1, len(rows))),
                    "ok": True,
                    "resolved": False,
                }
            )
        if records:
            append_jsonl(out_path, records)
            summary["written"] += len(records)
    return summary
