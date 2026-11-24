"""Forward-test scorecard: Brier, directional hit rate and ATR edge by cluster."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

CONFIDENT = 0.15  # |p - 0.5| at or above this counts as a directional call


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    probs = [float(r["p_up_10d"]) for r in rows]
    ups = [1.0 if r["up_10d"] else 0.0 for r in rows]
    base = sum(ups) / n
    brier = sum((p - y) ** 2 for p, y in zip(probs, ups)) / n
    brier_base = sum((base - y) ** 2 for y in ups) / n
    signed = [(1 if p > 0.5 else -1 if p < 0.5 else 0) * float(r["ret_10d_atr"]) for p, r in zip(probs, rows)]
    confident = [(p, y, r) for p, y, r in zip(probs, ups, rows) if abs(p - 0.5) >= CONFIDENT]
    hits = [1.0 if (p > 0.5) == bool(y) else 0.0 for p, y, _ in confident]
    edge_conf = [(1 if p > 0.5 else -1) * float(r["ret_10d_atr"]) for p, _, r in confident]
    return {
        "n": n,
        "brier": round(brier, 4),
        "brier_base_rate": round(brier_base, 4),
        "skill_vs_base": round(brier_base - brier, 4),
        "up_share": round(base, 3),
        "edge_atr_all": round(sum(signed) / n, 3),
        "n_confident": len(confident),
        "hit_rate_confident": round(sum(hits) / len(hits), 3) if hits else None,
        "edge_atr_confident": round(sum(edge_conf) / len(edge_conf), 3) if edge_conf else None,
    }


def scorecard(rows: list[dict[str, Any]]) -> dict[str, Any]:
    resolved = [r for r in rows if r.get("resolved") and r.get("up_10d") is not None]
    by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_bucket: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in resolved:
        by_cluster[str(row.get("cluster"))].append(row)
        distance = abs(float(row["p_up_10d"]) - 0.5)
        by_bucket["|p-0.5| < 0.10" if distance < 0.10 else "0.10-0.15" if distance < 0.15 else "0.15-0.25" if distance < 0.25 else ">= 0.25"].append(row)
    return {
        "total_rows": len(rows),
        "resolved_rows": len(resolved),
        "pending_rows": sum(1 for r in rows if r.get("ok") and not r.get("resolved")),
        "overall": _stats(resolved),
        "by_cluster": {k: _stats(v) for k, v in sorted(by_cluster.items())},
        "by_confidence_bucket": {k: _stats(v) for k, v in by_bucket.items()},
    }


def format_report(card: dict[str, Any]) -> str:
    lines = [f"# Forecast scorecard", "", f"rows={card['total_rows']} resolved={card['resolved_rows']} pending={card['pending_rows']}", ""]

    def table(title: str, groups: dict[str, dict[str, Any]]) -> None:
        lines.append(f"## {title}")
        lines.append("| group | n | Brier | base | skill | hit(conf) | n conf | edge ATR (conf) | edge ATR (all) |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for name, s in groups.items():
            if s.get("n", 0) == 0:
                lines.append(f"| {name} | 0 | | | | | | | |")
                continue
            lines.append(f"| {name} | {s['n']} | {s['brier']} | {s['brier_base_rate']} | {s['skill_vs_base']:+} | {s['hit_rate_confident']} | {s['n_confident']} | {s['edge_atr_confident']} | {s['edge_atr_all']} |")
        lines.append("")

    table("Overall", {"all": card["overall"]})
    table("By cluster", card["by_cluster"])
    table("By confidence bucket", card["by_confidence_bucket"])
    lines.append("Brier: lower is better, 0.25 = coin flip. skill = base-rate Brier minus model Brier (positive = model adds information). edge ATR = mean signed 10-day move in ATR units in the direction the model leaned.")
    return "\n".join(lines)


def model_comparison(named_rows: dict[str, list[dict[str, Any]]]) -> str:
    """Markdown table comparing forecasters scored on the same bars (main model vs shadow models)."""
    cards = {name: scorecard(rows) for name, rows in named_rows.items()}
    lines = ["## By model", "", "| model | rows | resolved | Brier | base | skill | hit(conf) | n conf | edge ATR (conf) | edge ATR (all) |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, card in cards.items():
        s = card["overall"]
        if s.get("n", 0) == 0:
            lines.append(f"| {name} | {card['total_rows']} | 0 | | | | | | | |")
        else:
            lines.append(f"| {name} | {card['total_rows']} | {s['n']} | {s['brier']} | {s['brier_base_rate']} | {s['skill_vs_base']:+} | {s['hit_rate_confident']} | {s['n_confident']} | {s['edge_atr_confident']} | {s['edge_atr_all']} |")
    lines.append("")
    return "\n".join(lines)

