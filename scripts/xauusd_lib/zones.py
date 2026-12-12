"""Symmetric complete-linkage pivot clustering with HTF weighting and structural anchors."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any

from .constants import PERIOD, PERIOD_WEIGHTS, SCALE
from .indicators import summary
from .pricing import fmt


def detect_zones(
    s: dict[str, Any],
    tr14_mean: str | None = None,
    limit: int | None = 10,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if metrics is None:
        metrics = summary(s)
    if tr14_mean is None:
        tr14_mean = str(metrics["M15_TR14_mean"])
    digits = s["digits"]
    prior = s["session"][0]
    tick = Decimal(1).scaleb(-digits)
    tol_dec = max(
        tick,
        (Decimal(tr14_mean) * Decimal("0.20")).quantize(tick, rounding=ROUND_HALF_UP),
    )
    tol_int = int(tol_dec * SCALE)

    # Collect 3-bar pivots. Scan full H_1 history for multi-day swings; M_15 and M_5 from prior session.
    pivot_map: dict[tuple[int, str, str, int], set[str]] = {}
    for p in ("H_1", "M_15", "M_5"):
        rows = (
            s["bars"][p]
            if p == "H_1"
            else [r for r in s["bars"][p] if r["timestamp"] >= prior]
        )
        for i in range(1, len(rows) - 1):
            prev_r, cur_r, next_r = rows[i - 1], rows[i], rows[i + 1]
            if cur_r["high"] >= prev_r["high"] and cur_r["high"] > next_r["high"]:
                pivot_map.setdefault(
                    (cur_r["high"], "high", p, cur_r["timestamp"]), set()
                )
            if cur_r["low"] <= prev_r["low"] and cur_r["low"] < next_r["low"]:
                pivot_map.setdefault(
                    (cur_r["low"], "low", p, cur_r["timestamp"]), set()
                )

    # Seed verified boundary anchors (PDH, PDL, PDC, session_high, session_low).
    anchor_points: list[tuple[int, str, str, int, str]] = []
    prior_ext = metrics["prior"]
    if prior_ext is not None:
        for side_key, tag in (("high", "pdh"), ("low", "pdl")):
            px_str, p_name, ts = prior_ext[side_key]
            anchor_points.append(
                (int(Decimal(px_str) * SCALE), side_key, p_name, ts, tag)
            )
    pdc = prior_ext.get("close") if prior_ext else None
    if pdc is not None:
        px_str, p_name, ts = pdc
        anchor_points.append((int(Decimal(px_str) * SCALE), "close", p_name, ts, "pdc"))
    cur_ext = metrics["current"]
    if cur_ext is not None:
        for side_key, tag in (("high", "session_high"), ("low", "session_low")):
            px_str, p_name, ts = cur_ext[side_key]
            anchor_points.append(
                (int(Decimal(px_str) * SCALE), side_key, p_name, ts, tag)
            )

    standalone_anchors: list[tuple[int, str, str, int, str]] = []
    for px_i, side, p_name, ts, tag in anchor_points:
        key = (px_i, side, p_name, ts)
        if key in pivot_map:
            pivot_map[key].add(tag)
        else:
            standalone_anchors.append((px_i, side, p_name, ts, tag))

    pivots: list[tuple[int, str, str, int, set[str]]] = [
        (px, side, p, ts, tags) for (px, side, p, ts), tags in pivot_map.items()
    ]
    # Deterministic order: price descending, timeframe weight descending, timestamp descending.
    pivots.sort(key=lambda item: (-item[0], -PERIOD_WEIGHTS[item[2]], -item[3]))

    clusters: list[dict[str, Any]] = []
    for px, side, p, ts, tags in pivots:
        best: dict[str, Any] | None = None
        best_dist: int | None = None
        for c in clusters:
            new_low = min(c["low"], px)
            new_high = max(c["high"], px)
            # Symmetric complete-linkage diameter constraint: span <= 2 * tolerance
            # guarantees every member lies within <= 1 * tolerance of cluster midpoint.
            if new_high - new_low <= 2 * tol_int:
                mid = (c["low"] + c["high"]) // 2
                dist = abs(px - mid)
                if best_dist is None or dist < best_dist:
                    best, best_dist = c, dist
        if best is None:
            clusters.append(
                {
                    "low": px,
                    "high": px,
                    "sides": {side},
                    "periods": {p},
                    "observations": [(ts, p, side)],
                    "touches": 1,
                    "score": PERIOD_WEIGHTS[p] + 3 * len(tags),
                    "anchors": set(tags),
                    "first_open": ts,
                    "latest_open": ts,
                }
            )
        else:
            best["low"] = min(best["low"], px)
            best["high"] = max(best["high"], px)
            best["sides"].add(side)
            best["observations"].append((ts, p, side))
            best["periods"].add(p)
            best["touches"] += 1
            best["score"] += PERIOD_WEIGHTS[p] + 3 * len(tags)
            best["anchors"].update(tags)
            best["first_open"] = min(best["first_open"], ts)
            best["latest_open"] = max(best["latest_open"], ts)

    # Enrich matching clusters with standalone boundary anchors (e.g. opening-bar extremes or PDC),
    # or promote isolated PDH/PDL/session extremes into standalone zones using verified multi-TF touches.
    for px_i, side, p_name, ts, tag in standalone_anchors:
        best = None
        best_dist = None
        for c in clusters:
            new_low = min(c["low"], px_i)
            new_high = max(c["high"], px_i)
            if new_high - new_low <= 2 * tol_int:
                mid = (c["low"] + c["high"]) // 2
                dist = abs(px_i - mid)
                if best_dist is None or dist < best_dist:
                    best, best_dist = c, dist
        if best is not None:
            best["low"] = min(best["low"], px_i)
            best["high"] = max(best["high"], px_i)
            if side in ("high", "low"):
                best["sides"].add(side)
                best["touches"] += 1
                best["observations"].append((ts, p_name, side))
                best["periods"].add(p_name)
                best["latest_open"] = max(best["latest_open"], ts)
            best["anchors"].add(tag)
            best["score"] += 3
        elif side in ("high", "low"):
            observations: list[tuple[int,str,str]] = []
            touched_periods: set[str] = set()
            latest_ts = ts
            first_ts = ts
            for tf in ("H_1", "M_15", "M_5"):
                min_ts = 0 if tf == "H_1" else prior
                matching = [
                    r["timestamp"]
                    for r in s["bars"][tf]
                    if r["timestamp"] >= min_ts and r[side] == px_i
                ]
                if matching:
                    observations.extend((t, tf, side) for t in matching)
                    touched_periods.add(tf)
                    first_ts = min(first_ts, min(matching))
                    latest_ts = max(latest_ts, max(matching))
            if len(touched_periods) >= 2 or "H_1" in touched_periods:
                clusters.append(
                    {
                        "low": px_i,
                        "high": px_i,
                        "sides": {side},
                        "observations": observations,
                        "periods": touched_periods,
                        "touches": len(touched_periods),
                        "score": sum(PERIOD_WEIGHTS[tf] for tf in touched_periods) + 3,
                        "anchors": {tag},
                        "first_open": first_ts,
                        "latest_open": latest_ts,
                    }
                )

    candidates = [c for c in clusters if c["touches"] >= 2 or "H_1" in c["periods"]]
    ref_close = s["bars"]["M_5"][-1]["close"]
    index = {p: {r["timestamp"]: r for r in rows} for p, rows in s["bars"].items()}
    for c in candidates:
        # Count the finest independent bars first. A coarse bar cannot bridge two retests.
        reactions: list[tuple[int, str, str]] = []
        for ts, tf, side in sorted(
            c["observations"], key=lambda v: (PERIOD[v[1]], v[0], v[2])
        ):
            if not any(ts <= u < ts + PERIOD[tf] for u, _, _ in reactions):
                reactions.append((ts, tf, side))
        reactions.sort()
        c["reactions"] = len(reactions)
        c["score"] = (
            sum(PERIOD_WEIGHTS[tf] for _, tf, _ in reactions)
            + sum(PERIOD_WEIGHTS[tf] for tf in c["periods"] - {v[1] for v in reactions})
            + 3 * len(c["anchors"])
        )
        c["flipped"] = False
        for (a, ta, sa), (b, tb, sb) in pairwise(reactions):
            if sa == sb:
                continue

            def beyond(
                close: int, side: str = sb, lo: int = c["low"], hi: int = c["high"]
            ) -> bool:
                return close > hi if side == "low" else close < lo

            if beyond(index[tb][b]["close"]) and any(
                a + PERIOD[ta] <= bar["timestamp"] < b and beyond(bar["close"])
                for bar in s["bars"]["M_5"]
            ):
                c["flipped"] = True
        latest, tf, side = reactions[-1]
        r = index[tf][latest]
        c["latest_open"] = latest
        c["reaction_size"] = fmt(Decimal(abs(r[side] - r["close"])) / SCALE, digits)
    candidates.sort(key=lambda c: (-(c["low"] + c["high"]), -c["score"], -c["touches"]))

    formatted: list[dict[str, Any]] = []
    for c in candidates:
        if ref_close < c["low"]:
            role = "resistance"
        elif ref_close > c["high"]:
            role = "support"
        else:
            role = "in_zone"

        if c["low"] <= ref_close <= c["high"]:
            state = "testing"
        elif c["flipped"]:
            state = "flipped"
        elif c["reactions"] >= 2:
            state = "multi_test"
        else:
            state = "fresh"

        item: dict[str, Any] = {
            "zone": [
                fmt(Decimal(c["low"]) / SCALE, digits),
                fmt(Decimal(c["high"]) / SCALE, digits),
            ],
            "role": role,
            "state": state,
            "sides": sorted(c["sides"]),
            "touches": c["touches"],
            "reactions": c["reactions"],
            "reaction_size": c["reaction_size"],
            "score": c["score"],
            "periods": [p for p in ("H_1", "M_15", "M_5") if p in c["periods"]],
            "latest_open": c["latest_open"],
        }
        if c["anchors"]:
            item["anchors"] = sorted(c["anchors"])
        formatted.append(item)
    result = {"tolerance": fmt(tol_dec, digits), "zones": formatted}
    return display_zones(result, ref_close, limit) if limit is not None else result


def display_zones(
    result: dict[str, Any], ref_close: int, limit: int = 10
) -> dict[str, Any]:
    zones = result["zones"]
    if len(zones) <= limit:
        return result

    def rank(z: dict[str, Any]) -> tuple[int, int, int, int]:
        lo, hi = [int(Decimal(px) * SCALE) for px in z["zone"]]
        return (
            abs((lo + hi) // 2 - ref_close),
            -z["score"],
            -z["reactions"],
            -max(PERIOD_WEIGHTS[p] for p in z["periods"]),
        )

    selected = set(sorted(range(len(zones)), key=lambda i: rank(zones[i]))[:limit])
    return {**result, "zones": [z for i, z in enumerate(zones) if i in selected]}
