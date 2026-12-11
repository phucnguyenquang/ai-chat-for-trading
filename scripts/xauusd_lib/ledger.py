"""Persistent JSONL setup ledger and longitudinal trader expectancy analytics."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

from .constants import PERIOD
from .indicators import hourly_ema20
from .journal import grade_journal
from .pricing import fmt
from .schedule import classify_killzone

DEFAULT_LEDGER = Path("reports/journal.jsonl")


def _h1_alignment(direction: str | None, ema_info: dict[str, Any]) -> str:
    if direction is None or "unavailable" in ema_info or ema_info.get("slope") is None:
        return "unknown"
    pos = ema_info["close_position"]
    slope = ema_info["slope"]
    if direction == "long":
        if pos == "above" and slope == "rising":
            return "aligned"
        if pos == "below" and slope == "falling":
            return "countertrend"
        return "mixed"
    if pos == "below" and slope == "falling":
        return "aligned"
    if pos == "above" and slope == "rising":
        return "countertrend"
    return "mixed"


def _load_ledger(ledger_path: Path) -> list[dict[str, Any]]:
    if not ledger_path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            records.append(json.loads(stripped))
    return records


def _save_ledger(ledger_path: Path, records: list[dict[str, Any]]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(
        json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n" for r in records
    )
    with tempfile.NamedTemporaryFile(
        dir=ledger_path.parent, delete=False, mode="w", encoding="utf-8"
    ) as f:
        tmp_name = f.name
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            os.unlink(tmp_name)
            raise
    os.replace(tmp_name, ledger_path)


def record_snapshot_to_ledger(
    snapshot: dict[str, Any],
    ledger_path: Path = DEFAULT_LEDGER,
) -> dict[str, Any]:
    graded = grade_journal(snapshot)

    _, current_open, next_open = snapshot["session"]
    session_close = next_open
    for a, b in snapshot["breaks"]:
        if current_open < a and b == next_open:
            session_close = a
            break

    rules_by_id = {r["id"]: r for r in snapshot["rules"]}
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    # SQLite supplies a crash-released, cross-process lock for the JSONL transaction.
    with closing(sqlite3.connect(str(ledger_path) + ".lock", timeout=30)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        return _upsert(snapshot, graded, current_open, session_close, rules_by_id, ledger_path)


def _upsert(snapshot: dict[str, Any], graded: dict[str, Any], current_open: int,
            session_close: int, rules_by_id: dict[str, Any], ledger_path: Path) -> dict[str, Any]:
    existing = _load_ledger(ledger_path)
    by_key: dict[tuple[str, str, int, str], dict[str, Any]] = {
        (r["feed"], r["symbol"], r["session_open"], r["id"]): r for r in existing
    }

    upserted = 0
    for item in graded["setups"]:
        rule = rules_by_id[item["id"]]
        ref_ts = item.get("triggered_at") or rule["after"]
        kz = classify_killzone(ref_ts, current_open, session_close) or "unknown"
        direction = item.get("direction") or rule.get("plan", {}).get("direction")
        completed = [r for r in snapshot["bars"]["H_1"] if r["timestamp"] + PERIOD["H_1"] <= ref_ts]
        ema_info = hourly_ema20({"digits": snapshot["digits"], "bars": {"H_1": completed}})
        record: dict[str, Any] = {
            "feed": snapshot["feed"],
            "symbol": snapshot["symbol"],
            "session_open": current_open,
            "asof": snapshot["asof"],
            "h1_alignment": _h1_alignment(direction, ema_info),
            "killzone": kz,
            **item,
        }
        if direction is not None:
            record["direction"] = direction
        key = (record["feed"], record["symbol"], record["session_open"], record["id"])
        if key in by_key and by_key[key]["asof"] > record["asof"]:
            continue
        by_key[key] = record
        upserted += 1

    ordered = sorted(by_key.values(), key=lambda r: (r["session_open"], r["id"]))
    _save_ledger(ledger_path, ordered)
    return {
        "ledger": str(ledger_path),
        "upserted": upserted,
        "total_records": len(ordered),
    }


def _bucket_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    triggered = [r for r in items if r.get("status") == "triggered"]
    filled = [r for r in triggered if r.get("fill_status") == "filled"]
    resolved = [r for r in filled if r.get("terminal", True) and "realized_gross_R" in r]
    wins = [r for r in resolved if Decimal(r["realized_gross_R"]) > 0]
    gross_rs = [
        Decimal(r["realized_gross_R"])
        for r in resolved
        if "realized_gross_R" in r
    ]
    net_rs = [
        Decimal(r["realized_net_R"])
        for r in resolved
        if "realized_net_R" in r
    ]
    out: dict[str, Any] = {
        "setups": len(items),
        "triggered": len(triggered),
        "filled": len(filled),
        "resolved": len(resolved),
        "wins": len(wins),
    }
    for name, values in (("gross_R", gross_rs), ("net_R", net_rs)):
        out[name + "_samples"] = len(values)
    for field in ("mfe_R", "mae_R"):
        excursions = [Decimal(r[field]) for r in filled if field in r]
        out[field + "_samples"] = len(excursions)
        if excursions:
            out["avg_" + field] = fmt(sum(excursions, Decimal(0)) / len(excursions), 2)
    if items:
        out["trigger_rate"] = fmt(Decimal(len(triggered)) / len(items), 2)
    if triggered:
        out["fill_rate"] = fmt(Decimal(len(filled)) / len(triggered), 2)
    if resolved:
        out["win_rate"] = fmt(Decimal(len(wins)) / Decimal(len(resolved)), 2)
    if gross_rs:
        total_g = sum(gross_rs, Decimal(0))
        out["expectancy_gross_R"] = fmt(total_g / Decimal(len(gross_rs)), 2)
        out["total_gross_R"] = fmt(total_g, 2)
    if net_rs:
        total_n = sum(net_rs, Decimal(0))
        out["expectancy_net_R"] = fmt(total_n / Decimal(len(net_rs)), 2)
        out["total_net_R"] = fmt(total_n, 2)
    return out


def summarize_ledger(ledger_path: Path = DEFAULT_LEDGER) -> dict[str, Any]:
    records = _load_ledger(ledger_path)
    overall = _bucket_summary(records)
    filled = [r for r in records if r.get("fill_status") == "filled"]
    status_counts: dict[str, int] = {}
    for r in records:
        st = r.get("status", "unknown")
        status_counts[st] = status_counts.get(st, 0) + 1

    by_direction: dict[str, Any] = {}
    for d in ("long", "short"):
        subset = [r for r in records if r.get("direction") == d]
        if subset:
            by_direction[d] = _bucket_summary(subset)

    by_killzone: dict[str, Any] = {}
    for kz in sorted({r.get("killzone", "unknown") for r in records}):
        subset = [r for r in records if r.get("killzone", "unknown") == kz]
        by_killzone[kz] = _bucket_summary(subset)

    by_alignment: dict[str, Any] = {}
    for al in sorted({r.get("h1_alignment", "unknown") for r in records}):
        subset = [r for r in records if r.get("h1_alignment", "unknown") == al]
        by_alignment[al] = _bucket_summary(subset)

    summary_out: dict[str, Any] = {
        "ledger": str(ledger_path),
        **overall,
        "status_counts": status_counts,
        "ambiguous": sum(1 for r in filled if r.get("outcome") == "ambiguous_bar"),
        "unfilled": sum(1 for r in records if r.get("fill_status") == "unfilled"),
    }
    if by_direction:
        summary_out["by_direction"] = by_direction
    if by_killzone:
        summary_out["by_killzone"] = by_killzone
    if by_alignment:
        summary_out["by_h1_alignment"] = by_alignment
    return summary_out
