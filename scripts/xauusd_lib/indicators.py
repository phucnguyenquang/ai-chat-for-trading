"""Completed-candle context indicators, session/killzone extremes, and volatility regime."""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise
from statistics import median
from typing import Any

from .constants import PERIOD, SCALE
from .errors import require
from .pricing import fmt, price
from .schedule import compute_ny_killzones


def is_market_open(req: dict[str, Any], asof_ms: int | None = None) -> bool:
    ts = req["asof"] if asof_ms is None else asof_ms
    return not any(a <= ts < b for a, b in req["breaks"])


def trading(req: dict[str, Any], t: int, step: int) -> bool:
    for a, b in req["breaks"]:
        if a < t + step and t < b:
            require(
                a <= t and t + step <= b,
                "partial trading bar: verify manually",
                code="PARTIAL_TRADING_BAR",
                timestamp=t,
                step=step,
            )
            return False
    return True


BarIndex = dict[str, dict[int, dict[str, Any]]]


def bar_index(s: dict[str, Any]) -> BarIndex:
    return {p: {r["timestamp"]: r for r in rows} for p, rows in s["bars"].items()}


def extremes(s: dict[str, Any], start: int, end: int, index: BarIndex | None = None) -> dict[str, list[Any]] | None:
    """Tile [start, end) in disjoint complete bars, preferring the finest available."""
    if index is None:
        index = bar_index(s)
    found: list[tuple[str, dict[str, Any]]] = []
    t = start
    while t + PERIOD["M_5"] <= end:
        if not trading(s, t, PERIOD["M_5"]):
            t += PERIOD["M_5"]
            continue
        for p in reversed(PERIOD):
            if t in index[p] and t + PERIOD[p] <= end:
                found.append((p, index[p][t]))
                t += PERIOD[p]
                break
        else:
            raise ValueError("session extremes lack coverage: extend candle history")
    if not found:
        return None
    result: dict[str, list[Any]] = {}
    for k, choose in [("high", max), ("low", min)]:
        p, r = choose(found, key=lambda pair: pair[1][k])
        result[k] = [fmt(Decimal(r[k]) / SCALE, s["digits"]), p, r["timestamp"]]
    return result


def prior_session_close(s: dict[str, Any]) -> list[Any] | None:
    """Return [formatted_close, period, bar_open_ms] for the final trading bar of the prior session."""
    prior, current, _ = s["session"]
    best: tuple[int, str, dict[str, Any]] | None = None
    for p in ("M_5", "M_15", "H_1"):
        step = PERIOD[p]
        candidates = [
            r for r in s["bars"][p] if prior <= r["timestamp"] and r["timestamp"] + step <= current
        ]
        if candidates:
            last = candidates[-1]
            close_ts = last["timestamp"] + step
            if best is None or close_ts > best[0]:
                best = (close_ts, p, last)
    if best is None:
        return None
    _, p, row = best
    return [fmt(Decimal(row["close"]) / SCALE, s["digits"]), p, row["timestamp"]]


def relative_volume(s: dict[str, Any]) -> dict[str, Any]:
    row = s["bars"]["M_15"][-1]
    start = row["timestamp"]
    current = s["session"][1]
    if start < current:
        return {"unavailable": "no completed current-session M15 bar"}
    step = PERIOD["M_15"]
    result: dict[str, Any] = {"close_time": start + step}
    history = s.get("comparison_sessions", [])
    volumes = {r["timestamp"]: r.get("volume") for r in s["bars"]["M_15"]}
    samples: list[Decimal] = []
    for a, b in history:
        slot = a + start - current
        if slot + step <= b and volumes.get(slot) is not None:
            samples.append(Decimal(volumes[slot]))
    result.update(tick_count=row.get("volume"), samples=len(samples))
    if row.get("volume") is None or len(samples) != 20:
        return {
            **result,
            "unavailable": "need current count and 20 matching session slots",
        }
    typical = median(samples)
    if not typical:
        return {**result, "unavailable": "zero comparison median"}
    return {**result, "median": str(typical), "ratio": fmt(Decimal(row["volume"]) / typical, 2)}


def volatility_regime(s: dict[str, Any], current_tr14_str: str | None = None) -> dict[str, Any]:
    """Compare current 14-bar M15 True Range mean against 20 comparison sessions at the same slot."""
    m15_rows = s["bars"]["M_15"]
    row = m15_rows[-1]
    start = row["timestamp"]
    current = s["session"][1]
    if start < current:
        return {"unavailable": "no completed current-session M15 bar"}
    if len(m15_rows) < 15:
        return {"unavailable": "need 15 completed M15 bars"}
    step = PERIOD["M_15"]
    if current_tr14_str is None:
        tr_cur = [
            max(
                b["high"] - b["low"],
                abs(b["high"] - a["close"]),
                abs(b["low"] - a["close"]),
            )
            for a, b in pairwise(m15_rows[-15:])
        ]
        cur_dec = Decimal(sum(tr_cur)) / (14 * SCALE)
    else:
        cur_dec = Decimal(current_tr14_str)

    history = s.get("comparison_sessions", [])
    idx_by_ts = {r["timestamp"]: idx for idx, r in enumerate(m15_rows)}
    samples: list[Decimal] = []
    for a, b in history:
        slot = a + start - current
        if slot + step <= b and slot in idx_by_ts:
            pos = idx_by_ts[slot]
            if pos >= 14:
                window = m15_rows[pos - 14 : pos + 1]
                tr_hist = [
                    max(
                        y["high"] - y["low"],
                        abs(y["high"] - x["close"]),
                        abs(y["low"] - x["close"]),
                    )
                    for x, y in pairwise(window)
                ]
                samples.append(Decimal(sum(tr_hist)) / (14 * SCALE))

    result: dict[str, Any] = {
        "close_time": start + step,
        "samples": len(samples),
    }
    if len(samples) != 20:
        return {
            **result,
            "unavailable": "need 20 comparison M15 TR14 slots",
        }
    typ = median(samples)
    if typ <= 0:
        return {**result, "unavailable": "zero comparison TR14 median"}
    ratio = cur_dec / typ
    regime = (
        "compressed"
        if ratio < Decimal("0.75")
        else "expanded"
        if ratio > Decimal("1.35")
        else "normal"
    )
    return {
        **result,
        "median": fmt(typ, s["digits"]),
        "ratio": fmt(ratio, 2),
        "regime": regime,
    }


def hourly_ema20(s: dict[str, Any]) -> dict[str, Any]:
    rows = s["bars"]["H_1"]
    if len(rows) < 20:
        return {"unavailable": "need 20 completed H1 closes"}
    ema = Decimal(sum(r["close"] for r in rows[:20])) / 20
    previous: Decimal | None = None
    for row in rows[20:]:
        previous = ema
        ema += (row["close"] - ema) * 2 / 21
    close = rows[-1]["close"]
    return {
        "close_time": rows[-1]["timestamp"] + PERIOD["H_1"],
        "value": fmt(ema / SCALE, s["digits"]),
        "close_position": "above" if close > ema else "below" if close < ema else "at",
        "slope": None
        if previous is None
        else "rising"
        if ema > previous
        else "falling"
        if ema < previous
        else "flat",
    }


def missing_m5_prefix(s: dict[str, Any], start: int, end: int) -> bool:
    step = PERIOD["M_5"]
    return any(
        trading(s, t, step) for t in range(start, min(end, s["since"]["M_5"]), step)
    )


def anchored_m5_vwap(s: dict[str, Any], start: int, label: str = "session") -> dict[str, Any]:
    if s["asof"] <= start:
        return {"unavailable": f"{label} has not opened"}
    if missing_m5_prefix(s, start, s["asof"]):
        return {"unavailable": f"request M5 from {label} start"}
    rows = [r for r in s["bars"]["M_5"] if r["timestamp"] >= start]
    if not rows:
        return {"unavailable": f"no completed {label} M5 bar"}
    weighted_sum = total = 0
    for row in rows:
        volume = row.get("volume")
        if volume is None:
            return {
                "unavailable": f"missing {label} M5 tick count",
                "open_time": row["timestamp"],
            }
        weighted_sum += volume * (row["high"] + row["low"] + row["close"])
        total += volume
    if not total:
        return {"unavailable": f"zero {label} M5 tick count"}
    return {
        "value": fmt(Decimal(weighted_sum) / (3 * total * SCALE), s["digits"]),
        "tick_count": total,
        "close_time": rows[-1]["timestamp"] + PERIOD["M_5"],
    }


def session_vwap(s: dict[str, Any]) -> dict[str, Any]:
    return anchored_m5_vwap(s, s["session"][1], "current session")


def _select_profile_step(s: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[int, bool]:
    raw_step = s.get("profile_step")
    if raw_step is None:
        return SCALE, False
    if raw_step == "auto":
        lo = min(r["low"] for r in rows)
        hi = max(r["high"] for r in rows)
        span_usd = Decimal(hi - lo) / SCALE
        if span_usd < Decimal(15):
            step_dec = Decimal("0.50")
        elif span_usd < Decimal(45):
            step_dec = Decimal("1.00")
        elif span_usd < Decimal(100):
            step_dec = Decimal("2.00")
        else:
            step_dec = Decimal("5.00")
        min_tick = Decimal(1).scaleb(-s["digits"])
        step_dec = max(min_tick, step_dec.quantize(min_tick))
        return int(step_dec * SCALE), True
    step_dec = price(raw_step)
    require(
        step_dec > 0 and step_dec == price(fmt(step_dec, s["digits"])),
        "invalid profile_step",
        code="INVALID_PROFILE_STEP",
    )
    return int(step_dec * SCALE), True


def time_price_profile(s: dict[str, Any]) -> dict[str, Any]:
    prior, current, _ = s["session"]
    if missing_m5_prefix(s, prior, current):
        return {"unavailable": "request M5 from prior session start"}
    prior_rows = [r for r in s["bars"]["M_5"] if prior <= r["timestamp"] < current]
    if not prior_rows:
        return {"unavailable": "no prior-session M5 trading bars"}

    step_int, custom_step = _select_profile_step(s, prior_rows)
    counts: dict[int, int] = {}
    for row in prior_rows:
        for band in range(row["low"] // step_int, row["high"] // step_int + 1):
            counts[band] = counts.get(band, 0) + 1

    poc = max(sorted(counts), key=lambda b: counts[b])
    low = high = poc
    included = counts[poc]
    total = sum(counts.values())
    bottom, top = min(counts), max(counts)
    while 10 * included < 7 * total:
        below = counts.get(low - 1, 0) if low > bottom else -1
        above = counts.get(high + 1, 0) if high < top else -1
        if below >= above:
            low -= 1
            included += below
        else:
            high += 1
            included += above

    def edge(band: int) -> str:
        return fmt(Decimal(band * step_int) / SCALE, s["digits"])

    out: dict[str, Any] = {
        "bars": len(prior_rows),
        "total_touches": total,
        "poc_touches": counts[poc],
        "poc_band": [edge(poc), edge(poc + 1)],
        "value_area": [edge(low), edge(high + 1)],
    }
    if custom_step:
        out["step"] = fmt(Decimal(step_int) / SCALE, s["digits"])
    return out


def killzone_context(s: dict[str, Any], index: BarIndex | None = None) -> dict[str, Any] | None:
    """Compute completed Asia/London/NY killzone extremes and NY-anchored VWAP when applicable."""
    _, current_open, next_open = s["session"]
    # Determine actual current session close (before break to next_open if a break precedes next_open).
    session_close = next_open
    for a, b in s["breaks"]:
        if current_open < a and b == next_open:
            session_close = a
            break
    kz_bounds = compute_ny_killzones(current_open, session_close)
    if not kz_bounds:
        return None
    asof = s["asof"]
    open_now = is_market_open(s, asof)
    active = "rollover" if open_now else "closed"
    ranges: dict[str, Any] = {}
    for name, (kz_start, kz_end) in kz_bounds.items():
        if open_now and kz_start <= asof < kz_end:
            active = name
        if asof >= kz_start + PERIOD["M_5"]:
            ext = extremes(s, kz_start, min(kz_end, asof), index)
            if ext is not None:
                ranges[name] = {
                    "high": ext["high"][0],
                    "low": ext["low"][0],
                    "complete": asof >= kz_end,
                }
    rollover_risk = open_now and (
        asof >= session_close - 3 * PERIOD["M_5"]
        or asof < current_open + 3 * PERIOD["M_5"]
    )
    out: dict[str, Any] = {
        "market_open": open_now,
        "active": active,
        "rollover_risk": rollover_risk,
        "ranges": ranges,
    }
    if "ny" in kz_bounds and asof >= kz_bounds["ny"][0] + PERIOD["M_5"]:
        out["ny_M5_VWAP"] = anchored_m5_vwap(s, kz_bounds["ny"][0], "NY session")
    return out


def summary(s: dict[str, Any], index: BarIndex | None = None) -> dict[str, Any]:
    rows = s["bars"]["M_15"][-15:]
    require(
        len(rows) == 15,
        "M15 volatility requires 15 completed bars",
        code="INSUFFICIENT_HISTORY",
        period="M_15",
    )
    tr = [
        max(
            b["high"] - b["low"],
            abs(b["high"] - a["close"]),
            abs(b["low"] - a["close"]),
        )
        for a, b in pairwise(rows)
    ]
    prior, current, _ = s["session"]
    if index is None:
        index = bar_index(s)
    prior_ext = extremes(s, prior, current, index)
    pdc = prior_session_close(s)
    if prior_ext is not None and pdc is not None:
        prior_ext = {**prior_ext, "close": pdc}
    return {
        "prior": prior_ext,
        "current": extremes(s, current, s["asof"], index),
        "M15_TR14_mean": fmt(Decimal(sum(tr)) / (14 * SCALE), s["digits"]),
    }
