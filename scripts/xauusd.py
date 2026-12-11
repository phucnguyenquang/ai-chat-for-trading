"""Candle evidence for XAUUSD reviews. See AGENTS.md for the JSON interface."""

import argparse
import json
import operator
import os
import sys
import tempfile
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from pathlib import Path
from statistics import median

PERIOD = {"H_1": 3600000, "M_15": 900000, "M_5": 300000}
FIELDS = ("open", "high", "low", "close")
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
SCALE = 100000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def price(x):
    n = Decimal(str(x))
    require(n.is_finite(), "non-finite price")
    return n


def fmt(n, digits):
    return format(n.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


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
    return {"risk": fmt(loss, digits), "gross_R": [fmt(g / loss, 2) for g in gains]}


def validate(req):
    feed, symbol, digits = req["feed"], req["symbol"], req["digits"]
    require(
        feed and symbol and req["instrument"] == "XAUUSD",
        "verify feed and XAUUSD mapping",
    )
    require(type(digits) is int and 0 <= digits <= 5, "invalid precision")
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
        require(rule["steps"], "missing trigger steps")
        for cond in [*rule["steps"], rule["invalid"]]:
            p = cond["period"]
            require(req["since"][p] <= rule["after"], "missing setup history")
            require(cond["all"], "empty predicate")
            for field, op, value in cond["all"]:
                require(field in FIELDS and op in OPS, "unknown predicate")
                require(
                    price(value) == price(fmt(price(value), digits)),
                    "predicate precision",
                )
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
            prices = [r[k] for k in FIELDS]
            require(
                all(
                    type(v) is int and v > 0 and v % (10 ** (5 - req["digits"])) == 0
                    for v in prices
                ),
                "expected raw cTrader integers at symbol precision",
            )
            o, h, l, c = prices
            require(l <= min(o, c) <= max(o, c) <= h, "invalid OHLC")
            clean = {k: r[k] for k in ("timestamp", *FIELDS)}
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
    return c["period"] == p and all(
        OPS[op](r[k], price(v) * SCALE) for k, op, v in c["all"]
    )


def events(s, rule):
    stream = {}
    for p in {c["period"] for c in [*rule["steps"], rule["invalid"]]}:
        for r in s["bars"][p]:
            t = r["timestamp"] + PERIOD[p]
            if r["timestamp"] >= rule["after"]:
                stream.setdefault(t, {})[p] = r
    out = []
    for t, group in sorted(stream.items()):
        invalid = rule["invalid"]
        # A cancellation at a shared close takes precedence over a trigger.
        if invalid["period"] in group and matches(
            invalid, invalid["period"], group[invalid["period"]]
        ):
            cond, tag = invalid, "invalidated"
        elif len(out) < len(rule["steps"]):
            cond = rule["steps"][len(out)]
            if cond["period"] not in group or not matches(
                cond, cond["period"], group[cond["period"]]
            ):
                continue
            tag = "triggered" if len(out) + 1 == len(rule["steps"]) else "step"
        else:
            continue
        row = group[cond["period"]]
        out.append(
            [
                tag,
                t,
                cond["period"],
                {
                    k: fmt(Decimal(row[k]) / SCALE, s["digits"])
                    for k, _, _ in cond["all"]
                },
            ]
        )
        if tag == "invalidated":
            break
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


def evidence_row(row, digits):
    return [row["timestamp"], *[fmt(Decimal(row[k]) / SCALE, digits) for k in FIELDS]]


def review(req, old=None):
    s, revisions = reconcile(req, old)
    metrics = summary(s)
    tick = {"feed": s["feed"], "symbol": s["symbol"], "asof": s["asof"]}
    tick["context"] = {
        "H1_EMA20": hourly_ema20(s),
        "session_M5_tick_weighted_VWAP_estimate": session_vwap(s),
        "M15_relative_tick_volume": relative_volume(s),
        "prior_M5_time_price_profile": time_price_profile(s),
    }
    states = {r["id"]: events(s, r) for r in s["rules"]}
    if old is None:
        tick.update(metrics)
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
    parser.add_argument("mode", choices=["check", "update", "window", "evidence"])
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
