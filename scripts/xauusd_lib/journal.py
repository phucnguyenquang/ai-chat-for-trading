"""Realistic post-trigger setup grading with entry fill verification, Bid/Ask spread, partial TPs, and breakeven stops."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .constants import PERIOD, SCALE
from .pricing import fmt, parse_costs, price, risk
from .rules import events


def _entry_fills_on_bar(
    r: dict[str, Any],
    sign: int,
    ez_low_i: int,
    ez_high_i: int,
    spread_i: int,
    entry_mode: str | None,
) -> bool:
    # Broker trendbars are Bid prices; Long entries execute on Ask (Bid + spread), Short entries on Bid.
    bar_low = int(r["low"]) + (spread_i if sign == 1 else 0)
    bar_high = int(r["high"]) + (spread_i if sign == 1 else 0)
    if entry_mode == "limit":
        return bool((bar_low <= ez_high_i) if sign == 1 else (bar_high >= ez_low_i))
    if entry_mode == "stop":
        return bool((bar_high >= ez_low_i) if sign == 1 else (bar_low <= ez_high_i))
    # Default zone/price touch: tradable range intersects [ez_low_i, ez_high_i].
    return bool(bar_low <= ez_high_i and bar_high >= ez_low_i)


def grade_journal(s: dict[str, Any]) -> dict[str, Any]:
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
            later_invs = [e[1] for e in ev if e[0] == "invalidated" and e[1] > trig_time]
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
            loss_i = sign * (entry_i - stop_i)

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
            total_cost_dec = parse_costs(costs_obj, digits) if costs_obj is not None else Decimal(0)
            loss_dec = sign * (entry_dec - stop_dec)
            net_loss_dec = loss_dec + total_cost_dec

            has_explicit_weights = plan.get("weights") is not None
            weights: list[Decimal]
            if has_explicit_weights:
                weights = [price(w) for w in plan["weights"]]
            else:
                # Single-exit default targets the final TP unless explicit partial weights are supplied.
                weights = [Decimal(0)] * (len(targets_i) - 1) + [Decimal(1)]

            be_after_tp: int | None = plan.get("breakeven_after_tp")

            post_bars = [r for r in m5_bars if r["timestamp"] >= trig_time]
            filled = entry_mode == "trigger_close"
            filled_at: int | None = trig_time if filled else None
            cancelled_unfilled = False

            mfe_i = 0
            mae_i = 0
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

            for r in post_bars:
                bar_close = r["timestamp"] + PERIOD["M_5"]

                if not filled:
                    # If structural invalidation already closed prior to this bar while unfilled, cancel order.
                    if post_inv_time is not None and r["timestamp"] >= post_inv_time:
                        cancelled_unfilled = True
                        outcome = "unfilled_invalidated"
                        break
                    if _entry_fills_on_bar(r, sign, ez_low_i, ez_high_i, spread_i, entry_mode):
                        filled = True
                        filled_at = bar_close
                        outcome = "open"
                    else:
                        if post_inv_time is not None and bar_close >= post_inv_time:
                            cancelled_unfilled = True
                            outcome = "unfilled_invalidated"
                            break
                        continue

                bars_after_fill += 1
                # Exits: Long exits on Bid; Short exits on Ask (Bid + spread).
                exit_high = r["high"] if sign == 1 else (r["high"] + spread_i)
                exit_low = r["low"] if sign == 1 else (r["low"] + spread_i)
                fav = exit_high if sign == 1 else exit_low
                adv = exit_low if sign == 1 else exit_high

                mfe_i = max(mfe_i, sign * (fav - entry_i))
                mae_i = max(mae_i, sign * (entry_i - adv))

                if terminal:
                    continue

                hit_stop = (exit_low <= current_stop_i) if sign == 1 else (exit_high >= current_stop_i)
                new_tps = [
                    idx + 1
                    for idx, t_i in enumerate(targets_i)
                    if idx + 1 > highest_tp
                    and ((exit_high >= t_i) if sign == 1 else (exit_low <= t_i))
                ]

                if hit_stop and new_tps:
                    outcome = "ambiguous_bar"
                    if first_hit_time is None:
                        first_hit_time = bar_close
                    terminal = True
                elif hit_stop:
                    stopped_at = bar_close
                    stop_px_dec = Decimal(current_stop_i) / SCALE
                    stop_gain = sign * (stop_px_dec - entry_dec)
                    realized_gross_gain += remaining_weight * stop_gain
                    remaining_weight = Decimal(0)
                    if breakeven_active and current_stop_i == entry_i:
                        breakeven_stopped = True
                    if highest_tp == 0:
                        outcome = "stop"
                        first_hit_time = bar_close
                    terminal = True
                elif new_tps:
                    for tp_num in new_tps:
                        w = weights[tp_num - 1]
                        if w > 0:
                            tp_gain = sign * (targets_dec[tp_num - 1] - entry_dec)
                            realized_gross_gain += w * tp_gain
                            remaining_weight -= w
                    highest_tp = max(new_tps)
                    outcome = f"tp{highest_tp}"
                    if first_hit_time is None:
                        first_hit_time = bar_close
                    if highest_tp == len(targets_i) or remaining_weight <= Decimal(0):
                        terminal = True
                    elif be_after_tp is not None and highest_tp >= be_after_tp:
                        current_stop_i = entry_i
                        breakeven_active = True

            plan_risk_out = risk(plan, digits)
            entry.update(
                {
                    "direction": plan["direction"],
                    "triggered_at": trig_time,
                    "fill_status": "filled" if filled else "unfilled",
                    "filled_at": filled_at,
                    "execution_basis": "bid_ask_spread" if spread_i > 0 else "bar_ohlc",
                    "bars_evaluated": len(post_bars),
                    "bars_in_trade": bars_after_fill,
                    "outcome": outcome,
                    "first_hit_time": first_hit_time,
                    "mfe": fmt(Decimal(mfe_i) / SCALE, digits),
                    "mfe_R": fmt(Decimal(mfe_i) / Decimal(loss_i), 2),
                    "mae": fmt(Decimal(mae_i) / SCALE, digits),
                    "mae_R": fmt(Decimal(mae_i) / Decimal(loss_i), 2),
                    "plan_risk": plan_risk_out,
                }
            )
            if cancelled_unfilled:
                entry["cancelled_unfilled"] = True
            if stopped_at is not None and highest_tp > 0:
                entry["stopped_at"] = stopped_at
            if breakeven_stopped:
                entry["breakeven_exit"] = True

            # Emit realized R for closed trades when exit split is deterministic:
            # (single-target, explicit partial weights, full stop-out before TP1, or final TP reached).
            unweighted_partial_stop = (
                not has_explicit_weights
                and len(targets_i) > 1
                and highest_tp > 0
                and stopped_at is not None
            )
            if filled and terminal and outcome != "ambiguous_bar" and not unweighted_partial_stop:
                realized_gross_r = realized_gross_gain / loss_dec
                entry["realized_gross_R"] = fmt(realized_gross_r, 2)
                if costs_obj is not None:
                    realized_net_r = (realized_gross_gain - total_cost_dec) / net_loss_dec
                    entry["realized_net_R"] = fmt(realized_net_r, 2)

        results.append(entry)

    return {
        "feed": s["feed"],
        "symbol": s["symbol"],
        "asof": s["asof"],
        "setups": results,
    }
