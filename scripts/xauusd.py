"""Candle evidence for XAUUSD reviews. See AGENTS.md for the JSON interface."""

import argparse
import json
import operator
import os
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from itertools import pairwise
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

PERIOD = {"H_1": 3600000, "M_15": 900000, "M_5": 300000}
FIELDS = ("open", "high", "low", "close")
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
SCALE = 100000
COST_KEYS = ("spread", "commission", "slippage")
PRICE_FORMATS = ("ctrader_int", "decimal")

SCHEDULE_PRESETS = {
    "ic_markets_xauusd": {
        "timezone": "America/New_York",
        "open_hm": "18:00",
        "close_hm": "17:00",
    }
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def price(x):
    require(not isinstance(x, bool), "boolean is not a valid price")
    n = Decimal(str(x))
    require(n.is_finite(), "non-finite price")
    return n


def fmt(n, digits):
    return format(n.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def parse_costs(costs, digits):
    require(isinstance(costs, dict), "costs must be an object")
    unknown = set(costs) - set(COST_KEYS)
    require(not unknown, f"unknown cost fields: {', '.join(sorted(unknown))}")
    total = Decimal(0)
    for k in COST_KEYS:
        if k in costs and costs[k] is not None:
            val = price(costs[k])
            require(val >= 0, f"negative {k}")
            require(val == price(fmt(val, digits)), f"{k} exceeds symbol precision")
            total += val
    return total


def normalize_bar_price(value, digits, price_format):
    if price_format == "ctrader_int":
        require(
            type(value) is int and value > 0 and value % (10 ** (5 - digits)) == 0,
            "expected raw cTrader integers at symbol precision",
        )
        return value
    require(
        not isinstance(value, bool) and isinstance(value, (int, float, str)),
        "expected decimal price",
    )
    d = price(value)
    require(d > 0, "bar prices must be positive")
    require(d == price(fmt(d, digits)), "bar price exceeds symbol precision")
    return int(d * SCALE)


def risk(plan, digits):
    entry, stop = map(price, (plan["entry"], plan["stop"]))
    sign = {"long": 1, "short": -1}[plan["direction"]]
    loss = sign * (entry - stop)
    require(
        isinstance(plan["targets"], list) and plan["targets"],
        "targets must be a nonempty list",
    )
    targets = list(map(price, plan["targets"]))
    require(all(v > 0 for v in [entry, stop, *targets]), "plan prices must be positive")
    require(loss > 0, "invalid protective stop")
    gains = [sign * (t - entry) for t in targets]
    require(all(g > 0 for g in gains), "target on wrong side of entry")
    for x in [entry, stop, *targets]:
        require(x == price(fmt(x, digits)), "plan exceeds symbol precision")
    require(
        all(a < b for a, b in pairwise(gains)),
        "targets must progress away from entry",
    )
    out = {"risk": fmt(loss, digits), "gross_R": [fmt(g / loss, 2) for g in gains]}
    if "costs" in plan and plan["costs"] is not None:
        total_cost = parse_costs(plan["costs"], digits)
        net_risk = loss + total_cost
        out.update(
            {
                "cost": fmt(total_cost, digits),
                "net_risk": fmt(net_risk, digits),
                "net_R": [fmt((g - total_cost) / net_risk, 2) for g in gains],
            }
        )
    return out


def validate_predicate(cond, req, after):
    p = cond["period"]
    require(p in PERIOD, "unknown predicate period")
    require(req["since"][p] <= after, "missing setup history")
    require(cond["all"], "empty predicate")
    for field, op, value in cond["all"]:
        require(field in FIELDS and op in OPS, "unknown predicate")
        if isinstance(value, str) and value in FIELDS:
            continue
        require(
            price(value) == price(fmt(price(value), req["digits"])),
            "predicate precision",
        )


def validate(req):
    feed, symbol, digits = req["feed"], req["symbol"], req["digits"]
    require(
        feed and symbol and req["instrument"] == "XAUUSD",
        "verify feed and XAUUSD mapping",
    )
    require(type(digits) is int and 0 <= digits <= 5, "invalid precision")
    require(
        req.get("price_format", "ctrader_int") in PRICE_FORMATS,
        "invalid price_format",
    )
    require(type(req.get("provisional", False)) is bool, "invalid provisional flag")
    prior, current, end = req["session"]
    require(prior < current <= req["asof"] < end, "outside session: rebuild")
    require(all(t % PERIOD["M_5"] == 0 for t in req["session"]), "unaligned session")
    require(set(req["since"]) == set(PERIOD), "missing history start")
    for p, start in req["since"].items():
        require(start % PERIOD[p] == 0 and start < req["asof"], "invalid history start")
    for a, b in req["breaks"]:
        require(a < b and a % PERIOD["M_5"] == b % PERIOD["M_5"] == 0, "invalid break")
    history = req.get("comparison_sessions", [])
    require(
        isinstance(history, list) and len(history) <= 20, "invalid comparison sessions"
    )
    previous_end = None
    for a, b in history:
        require(
            all(type(t) is int and t % PERIOD["M_5"] == 0 for t in (a, b))
            and a < b <= current
            and (previous_end is None or previous_end <= a),
            "invalid comparison session bounds",
        )
        previous_end = b
    ids = set()
    for rule in req["rules"]:
        require(rule["id"] and rule["id"] not in ids, "duplicate or empty setup id")
        ids.add(rule["id"])
        require(current <= rule["after"] < end, "invalid setup activation")
        if "expires_at" in rule and rule["expires_at"] is not None:
            exp = rule["expires_at"]
            require(
                type(exp) is int
                and exp % PERIOD["M_5"] == 0
                and rule["after"] < exp <= end,
                "invalid setup expiry",
            )
        require(rule["steps"], "missing trigger steps")
        validate_predicate(rule["invalid"], req, rule["after"])
        for step in rule["steps"]:
            validate_predicate(step, req, rule["after"])
            if "invalid" in step and step["invalid"] is not None:
                validate_predicate(step["invalid"], req, rule["after"])
        if "plan" in rule:
            risk(rule["plan"], digits)


def trading(req, t, step):
    for a, b in req["breaks"]:
        if a < t + step and t < b:
            require(a <= t and t + step <= b, "partial trading bar: verify manually")
            return False
    return True


def fetch_from(old):
    """Inclusive opens covering every candle used by the published review."""
    prior = old["session"][0]
    m15 = PERIOD["M_15"]
    # Both sessions include every eligible setup. TR also needs the close
    # preceding its 14 ranges, which can fall before the prior session.
    m15_start = min(prior, old["bars"]["M_15"][-15]["timestamp"])
    history = old.get("comparison_sessions", [])
    if history:
        m15_start = min(m15_start, history[0][0])
    return {
        "H_1": old["since"]["H_1"],
        "M_15": max(old["since"]["M_15"], m15_start // m15 * m15),
        "M_5": max(old["since"]["M_5"], prior),
    }


def reconcile(req, old=None):
    validate(req)
    starts = req["since"]
    price_format = req.get("price_format", "ctrader_int")
    if old is not None:
        for k in (
            "instrument",
            "feed",
            "symbol",
            "digits",
            "session",
            "breaks",
            "since",
            "rules",
        ):
            require(req[k] == old[k], f"{k} changed: rebuild")
        require(
            price_format == old.get("price_format", "ctrader_int"),
            "price_format changed: rebuild",
        )
        require(
            req.get("provisional", False) == old.get("provisional", False),
            "provisional changed: rebuild",
        )
        require(req["asof"] >= old["asof"], "older update: rebuild")
        require(
            req.get("comparison_sessions", []) == old.get("comparison_sessions", []),
            "comparison sessions changed: rebuild",
        )
        starts = fetch_from(old)
    bars = {}
    changed = {}
    for p, step in PERIOD.items():
        incoming = {}
        for r in req["bars"][p]:
            t = r["timestamp"]
            require(type(t) is int and t % step == 0, "unaligned timestamp")
            if t < starts[p] or t + step > req["asof"]:
                continue
            prices = [
                normalize_bar_price(r[k], req["digits"], price_format) for k in FIELDS
            ]
            o, h, l, c = prices
            require(l <= min(o, c) <= max(o, c) <= h, "invalid OHLC")
            clean = {"timestamp": t, **dict(zip(FIELDS, prices))}
            if p in ("M_15", "M_5") and r.get("volume") is not None:
                volume = r["volume"]
                require(type(volume) is int and volume >= 0, f"invalid {p} tick volume")
                clean["volume"] = volume
            require(t not in incoming or incoming[t] == clean, "conflicting duplicate")
            incoming[t] = clean
        expected = {
            t
            for t in range(starts[p], req["asof"] - step + 1, step)
            if trading(req, t, step)
        }
        require(incoming.keys() == expected, f"{p} incomplete or off-session: refetch")
        cached = {r["timestamp"]: r for r in old["bars"][p]} if old else {}
        changed[p] = [t for t in incoming if t in cached and cached[t] != incoming[t]]
        cached.update(incoming)
        bars[p] = [cached[t] for t in sorted(cached)]
        require(bars[p], f"no completed {p} bars")
    return {**req, "bars": bars}, changed


def matches(c, p, r):
    if c["period"] != p:
        return False
    for k, op, v in c["all"]:
        rhs = r[v] if isinstance(v, str) and v in FIELDS else price(v) * SCALE
        if not OPS[op](r[k], rhs):
            return False
    return True


def predicate_evidence(cond, row, digits):
    keys = []
    for k, _, v in cond["all"]:
        if k not in keys:
            keys.append(k)
        if isinstance(v, str) and v in FIELDS and v not in keys:
            keys.append(v)
    return {k: fmt(Decimal(row[k]) / SCALE, digits) for k in keys}


def events(s, rule):
    periods = {c["period"] for c in [*rule["steps"], rule["invalid"]]}
    for step in rule["steps"]:
        if step.get("invalid"):
            periods.add(step["invalid"]["period"])
    stream = {}
    for p in periods:
        for r in s["bars"][p]:
            t = r["timestamp"] + PERIOD[p]
            if r["timestamp"] >= rule["after"]:
                stream.setdefault(t, {})[p] = r
    out = []
    expires_at = rule.get("expires_at")
    triggered = False
    terminated = False
    for t, group in sorted(stream.items()):
        if expires_at is not None and not triggered and t > expires_at:
            out.append(["expired", expires_at, None, {}])
            terminated = True
            break
        invalids = [rule["invalid"]]
        if not triggered and rule["steps"][len(out)].get("invalid"):
            invalids.append(rule["steps"][len(out)]["invalid"])
        # A cancellation at a shared close takes precedence over a trigger.
        hit_invalid = None
        for inv in invalids:
            if inv["period"] in group and matches(inv, inv["period"], group[inv["period"]]):
                hit_invalid = inv
                break
        if hit_invalid is not None:
            row = group[hit_invalid["period"]]
            out.append(
                [
                    "invalidated",
                    t,
                    hit_invalid["period"],
                    predicate_evidence(hit_invalid, row, s["digits"]),
                ]
            )
            terminated = True
            break
        if not triggered:
            cond = rule["steps"][len(out)]
            if cond["period"] not in group or not matches(
                cond, cond["period"], group[cond["period"]]
            ):
                continue
            tag = "triggered" if len(out) + 1 == len(rule["steps"]) else "step"
            row = group[cond["period"]]
            out.append(
                [
                    tag,
                    t,
                    cond["period"],
                    predicate_evidence(cond, row, s["digits"]),
                ]
            )
            if tag == "triggered":
                triggered = True
    if (
        not terminated
        and not triggered
        and expires_at is not None
        and s["asof"] >= expires_at
    ):
        out.append(["expired", expires_at, None, {}])
    return out


def extremes(s, start, end):
    # Tile the interval in disjoint complete bars; prefer the finest available.
    index = {p: {r["timestamp"]: r for r in rows} for p, rows in s["bars"].items()}
    found = []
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
    result = {}
    for k, choose in [("high", max), ("low", min)]:
        p, r = choose(found, key=lambda pair: pair[1][k])
        result[k] = [fmt(Decimal(r[k]) / SCALE, s["digits"]), p, r["timestamp"]]
    return result


def relative_volume(s):
    row = s["bars"]["M_15"][-1]
    start = row["timestamp"]
    current = s["session"][1]
    if start < current:
        return {"unavailable": "no completed current-session M15 bar"}
    step = PERIOD["M_15"]
    result = {"close_time": start + step}
    history = s.get("comparison_sessions", [])
    volumes = {r["timestamp"]: r.get("volume") for r in s["bars"]["M_15"]}
    samples = []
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
    return {**result, "median": str(typical), "ratio": fmt(row["volume"] / typical, 2)}


def hourly_ema20(s):
    rows = s["bars"]["H_1"]
    if len(rows) < 20:
        return {"unavailable": "need 20 completed H1 closes"}
    ema = Decimal(sum(r["close"] for r in rows[:20])) / 20
    previous = None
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


def missing_m5_prefix(s, start, end):
    # Reconcile already verified every scheduled bar from since onward.
    step = PERIOD["M_5"]
    return any(
        trading(s, t, step) for t in range(start, min(end, s["since"]["M_5"]), step)
    )


def session_vwap(s):
    start = s["session"][1]
    if missing_m5_prefix(s, start, s["asof"]):
        return {"unavailable": "request M5 from current session start"}
    rows = [r for r in s["bars"]["M_5"] if r["timestamp"] >= start]
    if not rows:
        return {"unavailable": "no completed current-session M5 bar"}
    weighted_sum = total = 0
    for row in rows:
        volume = row.get("volume")
        if volume is None:
            return {
                "unavailable": "missing session M5 tick count",
                "open_time": row["timestamp"],
            }
        weighted_sum += volume * (row["high"] + row["low"] + row["close"])
        total += volume
    if not total:
        return {"unavailable": "zero session M5 tick count"}
    return {
        "value": fmt(Decimal(weighted_sum) / (3 * total * SCALE), s["digits"]),
        "tick_count": total,
        "close_time": rows[-1]["timestamp"] + PERIOD["M_5"],
    }


def time_price_profile(s):
    prior, current, _ = s["session"]
    if missing_m5_prefix(s, prior, current):
        return {"unavailable": "request M5 from prior session start"}
    counts = {}
    bars = 0
    for row in s["bars"]["M_5"]:
        if prior <= row["timestamp"] < current:
            bars += 1
            for band in range(row["low"] // SCALE, row["high"] // SCALE + 1):
                counts[band] = counts.get(band, 0) + 1
    if not counts:
        return {"unavailable": "no prior-session M5 trading bars"}
    poc = max(sorted(counts), key=counts.get)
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

    def edge(band):
        return fmt(Decimal(band), s["digits"])

    return {
        "bars": bars,
        "total_touches": total,
        "poc_touches": counts[poc],
        "poc_band": [edge(poc), edge(poc + 1)],
        "value_area": [edge(low), edge(high + 1)],
    }


def summary(s):
    rows = s["bars"]["M_15"][-15:]
    require(len(rows) == 15, "M15 volatility requires 15 completed bars")
    tr = [
        max(
            b["high"] - b["low"],
            abs(b["high"] - a["close"]),
            abs(b["low"] - a["close"]),
        )
        for a, b in pairwise(rows)
    ]
    prior, current, _ = s["session"]
    return {
        "prior": extremes(s, prior, current),
        "current": extremes(s, current, s["asof"]),
        "M15_TR14_mean": fmt(Decimal(sum(tr)) / (14 * SCALE), s["digits"]),
    }


def detect_zones(s, tr14_mean=None, limit=10):
    if tr14_mean is None:
        tr14_mean = summary(s)["M15_TR14_mean"]
    digits = s["digits"]
    prior = s["session"][0]
    tick = Decimal(1).scaleb(-digits)
    tol_dec = max(
        tick,
        (Decimal(tr14_mean) * Decimal("0.20")).quantize(tick, rounding=ROUND_HALF_UP),
    )
    tol_int = int(tol_dec * SCALE)
    pivots = []
    for p in ("H_1", "M_15", "M_5"):
        rows = [r for r in s["bars"][p] if r["timestamp"] >= prior]
        for i in range(1, len(rows) - 1):
            prev_r, cur_r, next_r = rows[i - 1], rows[i], rows[i + 1]
            if cur_r["high"] >= prev_r["high"] and cur_r["high"] > next_r["high"]:
                pivots.append((cur_r["high"], "high", p, cur_r["timestamp"]))
            if cur_r["low"] <= prev_r["low"] and cur_r["low"] < next_r["low"]:
                pivots.append((cur_r["low"], "low", p, cur_r["timestamp"]))
    pivots.sort(key=lambda item: (-item[0], -item[3]))
    clusters = []
    for px, side, p, ts in pivots:
        best = None
        best_dist = None
        for c in clusters:
            mid = (c["low"] + c["high"]) // 2
            if (
                abs(px - c["anchor"]) <= tol_int
                and max(c["high"], px) - min(c["low"], px) <= 2 * tol_int
            ):
                dist = abs(px - mid)
                if best_dist is None or dist < best_dist:
                    best, best_dist = c, dist
        if best is None:
            clusters.append(
                {
                    "anchor": px,
                    "low": px,
                    "high": px,
                    "sides": {side},
                    "periods": {p},
                    "touches": 1,
                    "latest_open": ts,
                }
            )
        else:
            best["low"] = min(best["low"], px)
            best["high"] = max(best["high"], px)
            best["sides"].add(side)
            best["periods"].add(p)
            best["touches"] += 1
            best["latest_open"] = max(best["latest_open"], ts)
    candidates = [
        c for c in clusters if c["touches"] >= 2 or "H_1" in c["periods"]
    ]
    ref_close = s["bars"]["M_5"][-1]["close"]
    if len(candidates) > limit:
        candidates.sort(
            key=lambda c: (
                abs((c["low"] + c["high"]) // 2 - ref_close),
                -c["touches"],
                0 if "H_1" in c["periods"] else 1 if "M_15" in c["periods"] else 2,
            )
        )
        candidates = candidates[:limit]
    candidates.sort(key=lambda c: (-(c["low"] + c["high"]), -c["touches"]))
    formatted = [
        {
            "zone": [
                fmt(Decimal(c["low"]) / SCALE, digits),
                fmt(Decimal(c["high"]) / SCALE, digits),
            ],
            "sides": sorted(c["sides"]),
            "touches": c["touches"],
            "periods": [p for p in ("H_1", "M_15", "M_5") if p in c["periods"]],
            "latest_open": c["latest_open"],
        }
        for c in candidates
    ]
    return {"tolerance": fmt(tol_dec, digits), "zones": formatted}


def position_size(req):
    digits = req["digits"]
    require(type(digits) is int and 0 <= digits <= 5, "invalid precision")
    entry, stop = map(price, (req["entry"], req["stop"]))
    sign = {"long": 1, "short": -1}[req["direction"]]
    loss = sign * (entry - stop)
    require(entry > 0 and stop > 0, "entry and stop must be positive")
    require(loss > 0, "invalid protective stop")
    for x in (entry, stop):
        require(x == price(fmt(x, digits)), "price exceeds symbol precision")
    contract_size = price(req["contract_size"])
    lot_step = price(req["lot_step"])
    min_lot = price(req["min_lot"])
    max_lot = price(req["max_lot"])
    require(
        contract_size > 0 and lot_step > 0 and min_lot > 0 and max_lot >= min_lot,
        "invalid contract or lot limits",
    )
    has_amount = req.get("risk_amount") is not None
    has_pct = req.get("balance") is not None or req.get("risk_pct") is not None
    require(has_amount != has_pct, "provide either risk_amount or balance + risk_pct")
    balance = None
    if has_amount:
        risk_budget = price(req["risk_amount"])
        require(risk_budget > 0, "risk_amount must be positive")
    else:
        require(
            req.get("balance") is not None and req.get("risk_pct") is not None,
            "provide both balance and risk_pct",
        )
        balance = price(req["balance"])
        risk_pct = price(req["risk_pct"])
        require(balance > 0 and 0 < risk_pct <= 100, "invalid balance or risk_pct")
        risk_budget = balance * risk_pct / Decimal(100)
    total_cost = (
        parse_costs(req["costs"], digits)
        if req.get("costs") is not None
        else Decimal(0)
    )
    risk_per_oz = loss + total_cost
    raw_lots = risk_budget / (risk_per_oz * contract_size)
    steps = (raw_lots / lot_step).to_integral_value(rounding=ROUND_DOWN)
    lots = steps * lot_step
    below_min = lots < min_lot
    capped_max = lots > max_lot
    if below_min:
        lots = Decimal(0)
    elif capped_max:
        lots = max_lot
    lot_digits = max(0, -lot_step.normalize().as_tuple().exponent)
    actual_risk = lots * risk_per_oz * contract_size
    out = {
        "risk_budget": fmt(risk_budget, 2),
        "risk_per_oz": fmt(risk_per_oz, digits),
        "raw_lots": fmt(raw_lots, lot_digits + 2),
        "lots": fmt(lots, lot_digits),
        "actual_risk_amount": fmt(actual_risk, 2),
    }
    if req.get("costs") is not None:
        out["cost"] = fmt(total_cost, digits)
    if balance is not None:
        out["actual_risk_pct"] = fmt(actual_risk * Decimal(100) / balance, 4)
    if below_min:
        out["below_min_lot"] = True
    if capped_max:
        out["capped_max_lot"] = True
    return out


def _parse_hm(hm):
    parts = hm.split(":")
    require(len(parts) == 2, f"invalid time format: {hm}")
    h, m = int(parts[0]), int(parts[1])
    require(0 <= h <= 23 and 0 <= m <= 59 and m % 5 == 0, f"unaligned time: {hm}")
    return time(h, m)


def _to_utc_ms(dt):
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _parse_asof(value):
    if type(value) is int:
        return value
    require(isinstance(value, str), "asof must be UTC ms integer or ISO-8601 string")
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None, "ISO-8601 asof must include timezone offset")
    return _to_utc_ms(dt)


def build_schedule(req):
    if "preset" in req and req["preset"] is not None:
        require(req["preset"] in SCHEDULE_PRESETS, f"unknown preset: {req['preset']}")
        cfg = {**SCHEDULE_PRESETS[req["preset"]], **req}
    else:
        cfg = req
    tz = ZoneInfo(cfg["timezone"])
    default_open = _parse_hm(cfg["open_hm"])
    default_close = _parse_hm(cfg["close_hm"])
    asof_ms = _parse_asof(cfg["asof"])
    comp_count = cfg.get("comparison_count", 20)
    require(
        type(comp_count) is int and 0 <= comp_count <= 20,
        "comparison_count must be between 0 and 20",
    )
    holidays = {}
    for item in cfg.get("holidays", []):
        d = date.fromisoformat(item["date"])
        holidays[d] = item

    def trade_interval(trade_date):
        if trade_date.weekday() >= 5:  # Saturday / Sunday have no trade date
            return None, False
        hol = holidays.get(trade_date, {})
        if hol.get("closed"):
            return None, False
        o_t = _parse_hm(hol["open_hm"]) if hol.get("open_hm") else default_open
        c_t = _parse_hm(hol["close_hm"]) if hol.get("close_hm") else default_close
        open_date = trade_date - timedelta(days=1) if o_t >= c_t else trade_date
        open_dt = datetime.combine(open_date, o_t, tzinfo=tz)
        close_dt = datetime.combine(trade_date, c_t, tzinfo=tz)
        open_ms, close_ms = _to_utc_ms(open_dt), _to_utc_ms(close_dt)
        require(open_ms < close_ms, f"invalid session bounds for {trade_date}")
        eligible = not hol.get("exclude_comparison", False)
        return (open_ms, close_ms), eligible

    asof_local = datetime.fromtimestamp(asof_ms / 1000, tz=timezone.utc).astimezone(tz)
    anchor = asof_local.date()
    # Build a generous window of trade dates around anchor (up to 65 calendar days back, 10 forward).
    sessions = []
    for offset in range(-65, 11):
        d = anchor + timedelta(days=offset)
        interval, eligible = trade_interval(d)
        if interval is not None:
            sessions.append((d, interval[0], interval[1], eligible))
    current_idx = None
    for i in range(len(sessions) - 1):
        if sessions[i][1] <= asof_ms < sessions[i + 1][1]:
            current_idx = i
            break
    require(
        current_idx is not None and current_idx >= 1,
        "unable to locate current and prior sessions around asof",
    )
    prior_open = sessions[current_idx - 1][1]
    current_open = sessions[current_idx][1]
    next_open = sessions[current_idx + 1][1]
    comparison = []
    for i in range(current_idx - 1, -1, -1):
        if len(comparison) == comp_count:
            break
        _, o_ms, c_ms, eligible = sessions[i]
        if eligible:
            comparison.append([o_ms, c_ms])
    comparison.reverse()
    earliest_open = comparison[0][0] if comparison else prior_open
    # Ensure H1 has at least 20 completed bars before asof (use prior_open or earlier session).
    h1_start = min(prior_open, sessions[max(0, current_idx - 2)][1])
    h1_start = h1_start // PERIOD["H_1"] * PERIOD["H_1"]
    m15_start = min(prior_open, earliest_open) // PERIOD["M_15"] * PERIOD["M_15"]
    m5_start = prior_open
    cover_from = min(h1_start, m15_start, m5_start)
    # Build all nontrading breaks spanning [cover_from, next_open).
    relevant_indices = [
        i
        for i, (_, o_ms, c_ms, _) in enumerate(sessions)
        if c_ms > cover_from and o_ms < next_open
    ]
    if relevant_indices and relevant_indices[0] > 0:
        first_i = relevant_indices[0]
        if sessions[first_i][1] > cover_from:
            relevant_indices.insert(0, first_i - 1)
    relevant = [(sessions[i][1], sessions[i][2]) for i in relevant_indices]
    breaks = []
    for i in range(len(relevant) - 1):
        gap_start, gap_end = relevant[i][1], relevant[i + 1][0]
        if gap_start < gap_end:
            breaks.append([gap_start, gap_end])
    if relevant and relevant[-1][1] < next_open:
        breaks.append([relevant[-1][1], next_open])
    return {
        "timezone": cfg["timezone"],
        "asof": asof_ms,
        "session": [prior_open, current_open, next_open],
        "breaks": breaks,
        "comparison_sessions": comparison,
        "since": {"H_1": h1_start, "M_15": m15_start, "M_5": m5_start},
    }


def grade_journal(s):
    digits = s["digits"]
    m5_bars = s["bars"]["M_5"]
    results = []
    for rule in s["rules"]:
        ev = events(s, rule)
        tags = [e[0] for e in ev]
        if "invalidated" in tags:
            status = "invalidated"
        elif "triggered" in tags:
            status = "triggered"
        elif "expired" in tags:
            status = "expired"
        else:
            status = "pending"
        entry = {"id": rule["id"], "status": status, "events": ev}
        if "triggered" in tags and "plan" in rule:
            plan = rule["plan"]
            trig_time = next(e[1] for e in ev if e[0] == "triggered")
            sign = 1 if plan["direction"] == "long" else -1
            entry_i = int(price(plan["entry"]) * SCALE)
            stop_i = int(price(plan["stop"]) * SCALE)
            targets_i = [int(price(t) * SCALE) for t in plan["targets"]]
            loss_i = sign * (entry_i - stop_i)
            post_bars = [r for r in m5_bars if r["timestamp"] >= trig_time]
            mfe_i = 0
            mae_i = 0
            outcome = "open"
            first_hit_time = None
            highest_tp = 0
            stopped_at = None
            terminal = False
            for r in post_bars:
                fav = r["high"] if sign == 1 else r["low"]
                adv = r["low"] if sign == 1 else r["high"]
                mfe_i = max(mfe_i, sign * (fav - entry_i))
                mae_i = max(mae_i, sign * (entry_i - adv))
                if terminal:
                    continue
                bar_close = r["timestamp"] + PERIOD["M_5"]
                hit_stop = (r["low"] <= stop_i) if sign == 1 else (r["high"] >= stop_i)
                new_tps = [
                    idx + 1
                    for idx, t_i in enumerate(targets_i)
                    if idx + 1 > highest_tp
                    and ((r["high"] >= t_i) if sign == 1 else (r["low"] <= t_i))
                ]
                if hit_stop and new_tps:
                    outcome = "ambiguous_bar"
                    if first_hit_time is None:
                        first_hit_time = bar_close
                    terminal = True
                elif hit_stop:
                    stopped_at = bar_close
                    if highest_tp == 0:
                        outcome = "stop"
                        first_hit_time = bar_close
                    terminal = True
                elif new_tps:
                    highest_tp = max(new_tps)
                    outcome = f"tp{highest_tp}"
                    if first_hit_time is None:
                        first_hit_time = bar_close
                    if highest_tp == len(targets_i):
                        terminal = True
            entry.update(
                {
                    "direction": plan["direction"],
                    "triggered_at": trig_time,
                    "bars_evaluated": len(post_bars),
                    "outcome": outcome,
                    "first_hit_time": first_hit_time,
                    "mfe": fmt(Decimal(mfe_i) / SCALE, digits),
                    "mfe_R": fmt(Decimal(mfe_i) / Decimal(loss_i), 2),
                    "mae": fmt(Decimal(mae_i) / SCALE, digits),
                    "mae_R": fmt(Decimal(mae_i) / Decimal(loss_i), 2),
                    "plan_risk": risk(plan, digits),
                }
            )
            if stopped_at is not None and highest_tp > 0:
                entry["stopped_at"] = stopped_at
        results.append(entry)
    return {
        "feed": s["feed"],
        "symbol": s["symbol"],
        "asof": s["asof"],
        "setups": results,
    }


def evidence_row(row, digits):
    return [row["timestamp"], *[fmt(Decimal(row[k]) / SCALE, digits) for k in FIELDS]]


def review(req, old=None):
    s, revisions = reconcile(req, old)
    metrics = summary(s)
    tick = {"feed": s["feed"], "symbol": s["symbol"], "asof": s["asof"]}
    if s.get("provisional"):
        tick["provisional"] = True
    tick["context"] = {
        "H1_EMA20": hourly_ema20(s),
        "session_M5_tick_weighted_VWAP_estimate": session_vwap(s),
        "M15_relative_tick_volume": relative_volume(s),
        "prior_M5_time_price_profile": time_price_profile(s),
    }
    states = {r["id"]: events(s, r) for r in s["rules"]}
    if old is None:
        tick.update(metrics)
        zone_info = detect_zones(s, metrics["M15_TR14_mean"])
        tick["zone_tolerance"] = zone_info["tolerance"]
        tick["zones"] = zone_info["zones"]
        tick["coverage"] = {
            p: [v[0]["timestamp"], v[-1]["timestamp"], len(v)]
            for p, v in s["bars"].items()
        }
        tick["recent"] = {}
        for p, count in [("H_1", 3), ("M_15", 6), ("M_5", 6)]:
            tick["recent"][p] = [
                evidence_row(r, s["digits"]) for r in s["bars"][p][-count:]
            ]
        tick["events"] = states
        tick["plans"] = {
            r["id"]: risk(r["plan"], s["digits"]) for r in s["rules"] if "plan" in r
        }
    else:
        tick["baseline"] = old["asof"]
        tick["new"] = {
            p: len(rows) - len(old["bars"][p]) for p, rows in s["bars"].items()
        }
        before = summary(old)
        tick.update({k: v for k, v in metrics.items() if before[k] != v})
        for rule in s["rules"]:
            key = rule["id"]
            earlier = events(old, rule)
            later = states[key]
            if earlier != later:
                tick.setdefault("events", {})[key] = {
                    "retract": [e for e in earlier if e not in later],
                    "add": [e for e in later if e not in earlier],
                }
        if any(revisions.values()):
            tick["revised_opens"] = {p: v for p, v in revisions.items() if v}
    return tick, s


def publish(path, obj):
    # Immutable snapshots: concurrent runs cannot overwrite a verified baseline.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        try:
            json.dump(obj, f, allow_nan=False)
            f.flush()
            os.link(f.name, path)
        finally:
            os.unlink(f.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=[
            "check",
            "update",
            "window",
            "evidence",
            "zones",
            "schedule",
            "size",
            "journal",
        ],
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--period", choices=PERIOD)
    parser.add_argument("--from-ms", type=int)
    parser.add_argument("--to-ms", type=int)
    args = parser.parse_args()
    req = json.loads(args.input.read_text())
    if args.mode == "evidence":
        require(not args.baseline and not args.save, "evidence uses a saved snapshot")
        require(
            args.period
            and args.from_ms is not None
            and args.to_ms is not None
            and args.from_ms < args.to_ms,
            "specify period and half-open UTC millisecond range",
        )
        out = [
            evidence_row(row, req["digits"])
            for row in req["bars"][args.period]
            if args.from_ms <= row["timestamp"] < args.to_ms
        ]
    elif args.mode == "window":
        require(
            not args.baseline and not args.save, "window takes only a baseline snapshot"
        )
        out = fetch_from(req)
    elif args.mode == "zones":
        require(not args.baseline and not args.save, "zones takes only a saved snapshot")
        out = detect_zones(req)
    elif args.mode == "schedule":
        require(not args.baseline and not args.save, "schedule takes only a config file")
        out = build_schedule(req)
    elif args.mode == "size":
        require(not args.baseline and not args.save, "size takes only a sizing request")
        out = position_size(req)
    elif args.mode == "journal":
        require(
            not args.baseline and not args.save, "journal takes only a saved snapshot"
        )
        out = grade_journal(req)
    else:
        require(
            bool(args.baseline) == (args.mode == "update"),
            "update requires --baseline only",
        )
        old = json.loads(args.baseline.read_text()) if args.baseline else None
        out, state = review(req, old)
        if args.save:
            publish(args.save, state)
    print(json.dumps(out, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        ArithmeticError,
        OSError,
    ) as exc:
        sys.exit(f"Candle review unavailable: {exc}")
