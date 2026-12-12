"""Realistic post-trigger setup grading with entry fill verification, Bid/Ask spread, partial TPs, and breakeven stops."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

from .constants import PERIOD, SCALE
from .pricing import fmt, parse_costs, price, risk
from .reconcile import validate_snapshot
from .rules import events


def _fill_price(
    r: dict[str, Any],
    sign: int,
    ez_low_i: int,
    ez_high_i: int,
    spread_i: int,
    entry_mode: str | None,
) -> int | None:
    offset = spread_i if sign == 1 else 0
    low, high, opening = (int(r[k]) + offset for k in ("low", "high", "open"))
    if entry_mode == "limit":
        if sign == 1:
            return min(opening, ez_high_i) if low <= ez_high_i else None
        return max(opening, ez_low_i) if high >= ez_low_i else None
    if entry_mode == "stop":
        if sign == 1:
            return max(opening, ez_low_i) if high >= ez_low_i else None
        return min(opening, ez_high_i) if low <= ez_high_i else None
    if low <= ez_high_i and high >= ez_low_i:
        return min(max(opening, ez_low_i), ez_high_i)
    return None


def grade_journal(s: dict[str, Any]) -> dict[str, Any]:
    validate_snapshot(s)
    report = _grade(s)
    for rule, item in zip(s["rules"], report["setups"]):
        item["revision"] = digest(rule)
    for retired in s.get("retired", []):
        rule = retired["rule"]
        cutoff = retired["at"]
        visible = {
            p: [b for b in rows if b["timestamp"] + PERIOD[p] <= cutoff]
            for p, rows in s["bars"].items()
        }
        frozen = {**s, "rules": [rule], "asof": cutoff, "bars": visible}
        item = _grade(frozen)["setups"][0]
        if item.get("fill_status") == "filled":
            item = _grade({**s, "rules": [rule]})["setups"][0]
        elif item["status"] == "pending":
            item["status"] = retired["reason"]
        elif item.get("outcome") == "unfilled":
            item.update(
                outcome="unfilled_invalidated",
                cancelled_unfilled=True,
                cancel_reason=retired["reason"],
            )
        item.update(
            revision=digest(rule), retired_at=cutoff, retirement=retired["reason"]
        )
        report["setups"].append(item)
    return report


def digest(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _cancellation(
    s: dict[str, Any], rule: dict[str, Any], trigger: int, invalid: int | None
) -> tuple[int, str]:
    plan = rule["plan"]
    candidates = [(s["asof"] + 1, "pending")]
    if invalid is not None:
        candidates.append((invalid, "invalidation"))
    if plan.get("entry_deadline") is not None:
        candidates.append((plan["entry_deadline"], "entry_deadline"))
    for source in (s, rule):
        for w in source.get("blackout_windows") or []:
            if w["end"] >= trigger:
                candidates.append((max(trigger, w["start"]), "blackout"))
    if "session" in s:
        _, start, end = s["session"]
        finish = next((a for a, b in s["breaks"] if b == end), end)
        if trigger < start + 900000:
            candidates.append((trigger, "rollover"))
        candidates.append((finish - 900000, "rollover"))
    cap = plan.get("max_spread")
    if cap is not None:
        configured = (plan.get("costs") or {}).get("spread")
        if configured is not None and price(configured) > price(cap):
            candidates.append((trigger, "modeled_spread"))
        for q in s.get("spread_history", []):
            if q["observed"] >= trigger and price(q["spread"]) > price(cap):
                candidates.append((q["observed"], "observed_spread"))
    return min(candidates)


def _grade(s: dict[str, Any]) -> dict[str, Any]:
    digits = s["digits"]
    m5_bars = s["bars"]["M_5"]
    results: list[dict[str, Any]] = []

    for rule in s["rules"]:
        ev = events(s, rule)
        tags = [e[0] for e in ev]
        if "triggered" in tags:
            status = "triggered"
        elif "blocked_by_news" in tags:
            status = "blocked_by_news"
        elif "invalidated" in tags:
            status = "invalidated"
        elif "expired" in tags:
            status = "expired"
        else:
            status = "pending"

        entry: dict[str, Any] = {"id": rule["id"], "status": status, "events": ev}
        post_inv_time: int | None = None
        if "triggered" in tags:
            trig_time = next(e[1] for e in ev if e[0] == "triggered")
            later_invs = [
                e[1] for e in ev if e[0] == "invalidated" and e[1] > trig_time
            ]
            if later_invs:
                post_inv_time = later_invs[0]
                entry["post_trigger_invalidated_at"] = post_inv_time

        if "triggered" in tags and "plan" in rule:
            plan = rule["plan"]
            trig_time = next(e[1] for e in ev if e[0] == "triggered")
            sign = 1 if plan["direction"] == "long" else -1
            entry_dec = price(plan["entry"])
            stop_dec = price(plan["stop"])
            targets_dec = [price(t) for t in plan["targets"]]

            entry_i = int(entry_dec * SCALE)
            stop_i = int(stop_dec * SCALE)
            targets_i = [int(t * SCALE) for t in targets_dec]
            reference_entry = entry_dec

            if plan.get("entry_zone") is not None:
                ez_low_i = int(price(plan["entry_zone"][0]) * SCALE)
                ez_high_i = int(price(plan["entry_zone"][1]) * SCALE)
            else:
                ez_low_i = ez_high_i = entry_i

            entry_mode = plan.get("entry_mode")
            costs_obj = plan.get("costs")
            spread_dec = (
                price(costs_obj["spread"])
                if isinstance(costs_obj, dict) and costs_obj.get("spread") is not None
                else Decimal(0)
            )
            spread_i = int(spread_dec * SCALE)
            # Execution prices already include the modeled spread.
            extra_cost = (
                parse_costs(costs_obj, digits) - spread_dec
                if costs_obj is not None
                else Decimal(0)
            )

            has_explicit_weights = plan.get("weights") is not None
            weights: list[Decimal]
            if has_explicit_weights:
                weights = [price(w) for w in plan["weights"]]
            else:
                # Single-exit default targets the final TP unless explicit partial weights are supplied.
                weights = [Decimal(0)] * (len(targets_i) - 1) + [Decimal(1)]

            be_after_tp: int | None = plan.get("breakeven_after_tp")

            post_bars = [r for r in m5_bars if r["timestamp"] >= trig_time]
            deadline, reason = _cancellation(s, rule, trig_time, post_inv_time)
            filled = entry_mode == "trigger_close" and deadline > trig_time
            entry["spread_evidence"] = (
                "modeled" if (costs_obj or {}).get("spread") is not None else "unknown"
            )
            if filled:
                trigger_period = next(e[2] for e in ev if e[0] == "triggered")
                trigger_bar = next(
                    r
                    for r in s["bars"][trigger_period]
                    if r["timestamp"] + PERIOD[trigger_period] == trig_time
                )
                entry_i = trigger_bar["close"] + (spread_i if sign == 1 else 0)
            exit_time = None
            filled_at: int | None = trig_time if filled else None
            cancelled_unfilled = False

            mfe_i = mfe_max = 0
            mae_i = mae_max = spread_i if filled else 0
            outcome = "open" if filled else "unfilled"
            first_hit_time: int | None = None
            highest_tp = 0
            stopped_at: int | None = None
            breakeven_active = False
            breakeven_stopped = False
            current_stop_i = stop_i
            terminal = False

            realized_gross_gain = Decimal(0)
            remaining_weight = Decimal(1)
            bars_after_fill = 0
            intrabar_entry = False

            if filled and (
                sign * (entry_i - stop_i) <= 0 or sign * (targets_i[0] - entry_i) <= 0
            ):
                filled = False
                filled_at = None
                cancelled_unfilled = True
                outcome = "unfilled_invalidated"
            for r in post_bars:
                if cancelled_unfilled:
                    break
                bar_close = r["timestamp"] + PERIOD["M_5"]

                intrabar_fill = False
                if not filled:
                    if r["timestamp"] >= deadline:
                        cancelled_unfilled = True
                        outcome = "unfilled_invalidated"
                        break
                    fill = _fill_price(
                        r, sign, ez_low_i, ez_high_i, spread_i, entry_mode
                    )
                    if fill is not None:
                        entry_i = fill
                        intrabar_fill = fill != r["open"] + (
                            spread_i if sign == 1 else 0
                        )
                        intrabar_entry = intrabar_fill
                        if intrabar_fill and deadline < bar_close:
                            outcome = "ambiguous_bar"
                            entry["cancel_reason"] = reason
                            entry["fill_uncertain"] = True
                            terminal = True
                            break
                        filled = True
                        filled_at = bar_close if intrabar_fill else r["timestamp"]
                        outcome = "open"
                    else:
                        if bar_close >= deadline:
                            cancelled_unfilled = True
                            outcome = "unfilled_invalidated"
                            break
                        continue

                entry_dec = Decimal(entry_i) / SCALE
                if (
                    sign * (entry_i - stop_i) <= 0
                    or sign * (targets_i[0] - entry_i) <= 0
                ):
                    filled = False
                    filled_at = None
                    outcome = "unfilled_invalidated"
                    cancelled_unfilled = True
                    break
                bars_after_fill += 1
                # Signed distances put longs and shorts on the same gain axis.
                offset = spread_i if sign == -1 else 0
                opening, high, low, close = [
                    sign * (r[k] + offset - entry_i)
                    for k in ("open", "high", "low", "close")
                ]
                best, worst = max(high, low), min(high, low)
                start = -spread_i if intrabar_fill else opening
                stop_level = sign * (current_stop_i - entry_i)
                levels = [sign * (px - entry_i) for px in targets_i]
                first = highest_tp
                reached = sum(v <= best for v in levels)
                at_open = sum(v <= start for v in levels)
                opening_stop = start <= stop_level
                hit_stop = worst <= stop_level
                uncertain = False
                if opening_stop:
                    reached = first
                elif at_open == len(levels):
                    hit_stop = False
                elif intrabar_fill:
                    # Approach-side extremes can predate the fill.
                    uncertain = (
                        opening > start
                        and reached > first
                        and close < levels[reached - 1]
                    ) or (opening < start and hit_stop and close > stop_level)
                immediate = (
                    plan.get("breakeven_timing") == "immediate"
                    and be_after_tp is not None
                    and first < be_after_tp <= reached
                )
                # A gap through one or more targets fixes those executions before later extrema.
                if immediate and be_after_tp is not None and at_open >= be_after_tp:
                    stop_level = 0
                    breakeven_active = True
                    hit_stop = worst <= 0 and at_open < len(levels)
                if hit_stop and reached > max(first, at_open):
                    uncertain = True
                elif (
                    immediate
                    and not breakeven_active
                    and worst <= 0
                    and be_after_tp is not None
                ):
                    if be_after_tp < reached:
                        # Price could reverse after the first target before hitting the next one.
                        uncertain = True
                    elif reached < len(levels):
                        if close <= 0:
                            hit_stop = True
                            stop_level = 0
                            breakeven_active = True
                        else:
                            uncertain = True
                if uncertain:
                    outcome = "ambiguous_bar"
                    first_hit_time = first_hit_time or bar_close
                    terminal = True
                else:
                    for idx in range(first, reached):
                        realized_gross_gain += (
                            weights[idx] * sign * (targets_dec[idx] - entry_dec)
                        )
                        remaining_weight -= weights[idx]
                        highest_tp = idx + 1
                        outcome = f"tp{highest_tp}"
                        first_hit_time = first_hit_time or bar_close
                    if hit_stop:
                        stopped_at = bar_close
                        stop_fill = min(start, stop_level)
                        realized_gross_gain += (
                            remaining_weight * Decimal(stop_fill) / SCALE
                        )
                        remaining_weight = Decimal(0)
                        breakeven_stopped = breakeven_active and stop_fill == 0
                        entry["exit_reason"] = (
                            "breakeven" if breakeven_stopped else "stop"
                        )
                        entry["exit_price"] = fmt(
                            Decimal(entry_i + sign * stop_fill) / SCALE, digits
                        )
                        if not highest_tp:
                            outcome = "stop"
                        first_hit_time = first_hit_time or bar_close
                        terminal = True
                    elif highest_tp == len(levels):
                        entry["exit_reason"] = "target"
                        terminal = True
                    elif be_after_tp is not None and highest_tp >= be_after_tp:
                        current_stop_i = entry_i
                        breakeven_active = True

                    # Track guaranteed and possible excursions separately. A closing
                    # extreme can occur after an exit, an opening one before a fill.
                    certain_high, possible_high = best, best
                    certain_low, possible_low = worst, worst
                    if terminal:
                        if opening_stop or at_open == len(levels):
                            certain_high = possible_high = certain_low = (
                                possible_low
                            ) = start
                        elif hit_stop:
                            certain_low = possible_low = stop_fill
                            certain_high = max(
                                start,
                                levels[highest_tp - 1] if highest_tp > first else start,
                            )
                            if immediate and stop_fill == 0 and at_open < reached:
                                # An earlier dip may have preceded TP1.
                                possible_low = worst
                        else:
                            certain_high = possible_high = levels[-1]
                            certain_low = start
                    elif intrabar_fill:
                        if opening > start:
                            certain_high = max(start, close)
                        else:
                            certain_low = min(start, close)
                    mfe_i, mfe_max = (
                        max(mfe_i, certain_high),
                        max(mfe_max, possible_high),
                    )
                    mae_i, mae_max = (
                        max(mae_i, -certain_low),
                        max(mae_max, -possible_low),
                    )

                if terminal:
                    exit_time = bar_close
                    break

            if not filled and not terminal:
                if not cancelled_unfilled and deadline <= s["asof"]:
                    cancelled_unfilled = True
                    outcome = "unfilled_invalidated"
                if cancelled_unfilled:
                    entry["cancel_reason"] = (
                        reason
                        if deadline <= s["asof"]
                        and (entry_mode != "trigger_close" or deadline <= trig_time)
                        else "outside_plan"
                    )
            if (
                filled
                and filled_at is not None
                and not (bars_after_fill and intrabar_entry)
            ):
                observations = [
                    q
                    for q in s.get("spread_history", [])
                    if q["observed"] <= filled_at
                    and 0 <= filled_at - q["timestamp"] <= 60000
                ]
                if observations:
                    entry["entry_quote"] = observations[-1]
                    if price(observations[-1]["spread"]) == spread_dec:
                        entry["spread_evidence"] = "observed_at_entry"
            entry_dec = Decimal(entry_i) / SCALE if filled else reference_entry
            loss_dec = sign * (entry_dec - stop_dec)
            loss_i = int(loss_dec * SCALE)
            net_loss_dec = loss_dec + extra_cost
            plan_risk_out = risk(plan, digits)
            entry.update(
                {
                    "direction": plan["direction"],
                    "triggered_at": trig_time,
                    "fill_status": "unknown"
                    if entry.get("fill_uncertain")
                    else "filled"
                    if filled
                    else "unfilled",
                    "filled_at": filled_at,
                    "reference_entry": fmt(reference_entry, digits),
                    "execution_price": fmt(entry_dec, digits) if filled else None,
                    "terminal": terminal,
                    "exit_time": exit_time if outcome != "ambiguous_bar" else None,
                    "remaining_weight": str(remaining_weight)
                    if filled and outcome != "ambiguous_bar"
                    else None,
                    "execution_basis": "bid_ask_spread" if spread_i > 0 else "bar_ohlc",
                    "bars_evaluated": len(post_bars),
                    "bars_in_trade": bars_after_fill,
                    "outcome": outcome,
                    "first_hit_time": first_hit_time,
                    "plan_risk": plan_risk_out,
                }
            )
            if cancelled_unfilled:
                entry["cancelled_unfilled"] = True
            if stopped_at is not None and highest_tp > 0:
                entry["stopped_at"] = stopped_at
            if breakeven_stopped:
                entry["breakeven_exit"] = True

            if filled and outcome != "ambiguous_bar":
                for label, minimum, maximum in (
                    ("mfe", mfe_i, mfe_max),
                    ("mae", mae_i, mae_max),
                ):
                    if minimum == maximum:
                        entry[label] = fmt(Decimal(minimum) / SCALE, digits)
                        entry[label + "_R"] = fmt(Decimal(minimum) / loss_i, 2)
                        entry["exact_" + label + "_R"] = str(Decimal(minimum) / loss_i)
                    else:
                        entry[label + "_R_bounds"] = [
                            str(Decimal(v) / loss_i) for v in (minimum, maximum)
                        ]
            if filled and terminal and outcome != "ambiguous_bar":
                realized_gross_r = realized_gross_gain / loss_dec
                entry["exact_gross_R"] = str(realized_gross_r)
                entry["realized_gross_R"] = fmt(realized_gross_r, 2)
                if costs_obj is not None:
                    realized_net_r = (realized_gross_gain - extra_cost) / net_loss_dec
                    entry["exact_net_R"] = str(realized_net_r)
                    entry["realized_net_R"] = fmt(realized_net_r, 2)

        results.append(entry)

    return {
        "feed": s["feed"],
        "symbol": s["symbol"],
        "asof": s["asof"],
        "setups": results,
    }
