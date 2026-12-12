"""Request validation, fast/full window computation, candle reconciliation, and review packets."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .constants import FIELDS, PERIOD, PRICE_FORMATS, SCALE
from .errors import HelperError, require
from .identity import check_identity, extract_quote
from .indicators import (
    BarIndex,
    bar_index,
    hourly_ema20,
    is_market_open,
    killzone_context,
    relative_volume,
    session_vwap,
    summary,
    time_price_profile,
    trading,
    volatility_regime,
)
from .pricing import fmt, intervening_zones, normalize_bar_price, normalize_quote, risk
from .rules import events, validate_blackouts, validate_predicate
from .zones import detect_zones, display_zones


def validate(req: dict[str, Any]) -> None:
    require(
        type(req["asof"]) is int and all(type(v) is int for v in req["session"]),
        "expected integer UTC cutoffs",
        code="INVALID_ASOF",
    )
    feed, symbol, digits = req["feed"], req["symbol"], req["digits"]
    require(
        feed and symbol and req["instrument"] == "XAUUSD",
        "verify feed and XAUUSD mapping",
        code="INVALID_INSTRUMENT",
    )
    require(
        type(digits) is int and 0 <= digits <= 5,
        "invalid precision",
        code="PRECISION_ERROR",
    )
    require(
        type(req.get("broker_verified", False)) is bool
        and (
            "symbol_id" not in req
            or (type(req["symbol_id"]) is int and req["symbol_id"] > 0)
        ),
        "invalid broker verification metadata",
        code="INVALID_INSTRUMENT",
    )
    price_format = req.get("price_format", "ctrader_int")
    require(
        price_format in PRICE_FORMATS,
        "invalid price_format",
        code="INVALID_PRICE_FORMAT",
    )
    require(
        type(req.get("provisional", False)) is bool,
        "invalid provisional flag",
        code="INVALID_PROVISIONAL",
    )
    if "fast_window" in req and req["fast_window"] is not None:
        require(
            type(req["fast_window"]) is bool,
            "fast_window must be boolean",
            code="INVALID_FAST_WINDOW",
        )
    if (
        "profile_step" in req
        and req["profile_step"] is not None
        and req["profile_step"] != "auto"
    ):
        from .pricing import price as parse_px

        ps = parse_px(req["profile_step"])
        require(
            ps > 0 and ps == parse_px(fmt(ps, digits)),
            "invalid profile_step",
            code="INVALID_PROFILE_STEP",
        )
    prior, current, end = req["session"]
    require(
        prior < current <= req["asof"] < end,
        "outside session: rebuild",
        code="OUTSIDE_SESSION",
    )
    require(
        all(t % PERIOD["M_5"] == 0 for t in req["session"]),
        "unaligned session",
        code="UNALIGNED_SESSION",
    )
    require(
        set(req["since"]) == set(PERIOD), "missing history start", code="MISSING_SINCE"
    )
    for p, start in req["since"].items():
        require(
            start % PERIOD[p] == 0 and start < req["asof"],
            "invalid history start",
            code="INVALID_SINCE",
            period=p,
        )
    for a, b in req["breaks"]:
        require(
            a < b and a % PERIOD["M_5"] == b % PERIOD["M_5"] == 0,
            "invalid break",
            code="INVALID_BREAK",
        )
    history = req.get("comparison_sessions", [])
    require(
        isinstance(history, list) and len(history) <= 20,
        "invalid comparison sessions",
        code="INVALID_COMPARISON_SESSIONS",
    )
    previous_end: int | None = None
    for a, b in history:
        require(
            all(type(t) is int and t % PERIOD["M_5"] == 0 for t in (a, b))
            and a < b <= current
            and (previous_end is None or previous_end <= a),
            "invalid comparison session bounds",
            code="INVALID_COMPARISON_SESSIONS",
        )
        previous_end = b

    if req.get("quote") is not None:
        normalize_quote(
            extract_quote(
                req["quote"],
                req["symbol"],
                req.get("symbol_id"),
                req["feed"],
                req["digits"],
            ),
            digits,
            price_format,
            req["asof"],
            market_open=is_market_open(req),
        )
    if req.get("blackout_windows") is not None:
        validate_blackouts(req["blackout_windows"])

    ids: set[str] = set()
    for rule in req["rules"]:
        require(
            rule["id"] and rule["id"] not in ids,
            "duplicate or empty setup id",
            code="INVALID_RULE_ID",
        )
        require(
            isinstance(rule["id"], str)
            and isinstance(rule.get("setup_type", "unspecified"), str),
            "invalid setup label",
            code="INVALID_RULE_ID",
        )
        ids.add(rule["id"])
        require(
            type(rule["after"]) is int and current <= rule["after"] < end,
            "invalid setup activation",
            code="INVALID_ACTIVATION",
            rule_id=rule["id"],
        )
        if "expires_at" in rule and rule["expires_at"] is not None:
            exp = rule["expires_at"]
            require(
                type(exp) is int
                and exp % PERIOD["M_5"] == 0
                and rule["after"] < exp <= end,
                "invalid setup expiry",
                code="INVALID_EXPIRY",
                rule_id=rule["id"],
            )
        if rule.get("blackout_windows") is not None:
            validate_blackouts(rule["blackout_windows"])
        require(
            rule["steps"],
            "missing trigger steps",
            code="MISSING_STEPS",
            rule_id=rule["id"],
        )
        validate_predicate(rule["invalid"], req, rule["after"])
        for idx, step in enumerate(rule["steps"]):
            validate_predicate(step, req, rule["after"])
            if idx == 0:
                require(
                    step.get("within_bars") is None and not step.get("allow_same_bar"),
                    "within_bars and allow_same_bar apply only after step 1",
                    code="INVALID_PREDICATE",
                    rule_id=rule["id"],
                )
            if "invalid" in step and step["invalid"] is not None:
                validate_predicate(step["invalid"], req, rule["after"])
        if "plan" in rule:
            risk(rule["plan"], digits)
            deadline = rule["plan"].get("entry_deadline")
            if deadline is not None:
                require(
                    type(deadline) is int and rule["after"] < deadline <= end,
                    "invalid entry deadline",
                    code="INVALID_PLAN",
                )


def fetch_from(old: dict[str, Any], fast: bool = False) -> dict[str, int]:
    """Inclusive opens covering every candle used by the published review.

    When fast=True, skips re-fetching historical 20-day comparison_sessions M_15
    bars already verified and cached inside the baseline snapshot (~93% fewer M_15 bars).
    """
    validate_snapshot(old)
    prior = old["session"][0]
    m15 = PERIOD["M_15"]
    m15_start = min(prior, old["bars"]["M_15"][-15]["timestamp"])
    history = old.get("comparison_sessions", [])
    if history and not fast:
        m15_start = old["since"]["M_15"]
    return {
        "H_1": old["since"]["H_1"],
        "M_15": max(old["since"]["M_15"], m15_start // m15 * m15),
        "M_5": max(old["since"]["M_5"], prior),
    }


def reconcile(
    req: dict[str, Any],
    old: dict[str, Any] | None = None,
    fast: bool = False,
) -> tuple[dict[str, Any], dict[str, list[int]]]:
    require(
        "kind" not in req and "version" not in req,
        "expected a raw request",
        code="INVALID_REQUEST",
    )
    validate(req)
    starts = req["since"]
    price_format = req.get("price_format", "ctrader_int")
    use_fast = fast or bool(req.get("fast_window", False))
    if old is not None:
        require(
            not use_fast or not req.get("reconnected"),
            "reconnect requires full refresh",
            code="REBUILD_REQUIRED",
        )
        for field in ("broker_verified", "symbol_id"):
            require(
                req.get(field) == old.get(field),
                f"{field} changed: rebuild",
                code="REBUILD_REQUIRED",
            )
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
            require(
                req[k] == old[k],
                f"{k} changed: rebuild",
                code="REBUILD_REQUIRED",
                field=k,
            )
        require(
            price_format == old.get("price_format", "ctrader_int"),
            "price_format changed: rebuild",
            code="REBUILD_REQUIRED",
            field="price_format",
        )
        require(
            req.get("provisional", False) == old.get("provisional", False),
            "provisional changed: rebuild",
            code="REBUILD_REQUIRED",
            field="provisional",
        )
        require(
            req["asof"] >= old["asof"],
            "older update: rebuild",
            code="REBUILD_REQUIRED",
            field="asof",
        )
        require(
            req.get("comparison_sessions", []) == old.get("comparison_sessions", []),
            "comparison sessions changed: rebuild",
            code="REBUILD_REQUIRED",
            field="comparison_sessions",
        )
        require(
            req.get("blackout_windows", []) == old.get("blackout_windows", []),
            "blackout_windows changed: rebuild",
            code="REBUILD_REQUIRED",
            field="blackout_windows",
        )
        require(
            req.get("profile_step") == old.get("profile_step"),
            "profile_step changed: rebuild",
            code="REBUILD_REQUIRED",
            field="profile_step",
        )
        require(
            req.get("timezone") == old.get("timezone"),
            "timezone changed: rebuild",
            code="REBUILD_REQUIRED",
            field="timezone",
        )
        starts = fetch_from(old, fast=use_fast)
    bars: dict[str, list[dict[str, Any]]] = {}
    changed: dict[str, list[int]] = {}
    for p, step in PERIOD.items():
        incoming: dict[int, dict[str, Any]] = {}
        for r in req["bars"][p]:
            check_identity(
                r,
                req["symbol"],
                req.get("symbol_id"),
                req["feed"],
                req["digits"],
                "INVALID_INSTRUMENT",
            )
            t = r["timestamp"]
            require(
                type(t) is int and t % step == 0,
                "unaligned timestamp",
                code="UNALIGNED_TIMESTAMP",
                period=p,
                timestamp=t,
            )
            if t < starts[p] or t + step > req["asof"]:
                continue
            prices = [
                normalize_bar_price(r[k], req["digits"], price_format) for k in FIELDS
            ]
            o, h, l, c = prices
            require(
                l <= min(o, c) <= max(o, c) <= h,
                "invalid OHLC",
                code="INVALID_OHLC",
                period=p,
                timestamp=t,
            )
            clean: dict[str, Any] = {"timestamp": t, **dict(zip(FIELDS, prices))}
            if p in ("M_15", "M_5") and r.get("volume") is not None:
                volume = r["volume"]
                require(
                    type(volume) is int and volume >= 0,
                    f"invalid {p} tick volume",
                    code="INVALID_VOLUME",
                    period=p,
                    timestamp=t,
                )
                clean["volume"] = volume
            require(
                t not in incoming or incoming[t] == clean,
                "conflicting duplicate",
                code="CONFLICTING_DUPLICATE",
                period=p,
                timestamp=t,
            )
            incoming[t] = clean
        expected = {
            t
            for t in range(starts[p], req["asof"] - step + 1, step)
            if trading(req, t, step)
        }
        if incoming.keys() != expected:
            missing = sorted(expected - incoming.keys())[:20]
            unexpected = sorted(incoming.keys() - expected)[:20]
            raise HelperError(
                f"{p} incomplete or off-session: refetch",
                code="INCOMPLETE_BARS",
                period=p,
                expected_from=starts[p],
                missing_opens=missing,
                unexpected_opens=unexpected,
            )
        cached = {r["timestamp"]: r for r in old["bars"][p]} if old else {}
        changed[p] = [t for t in incoming if t in cached and cached[t] != incoming[t]]
        cached.update(incoming)
        bars[p] = [cached[t] for t in sorted(cached)]
        require(
            bars[p],
            f"no completed {p} bars",
            code="NO_COMPLETED_BARS",
            period=p,
        )
    # Strip transient fast_window flag from saved state so fast and full snapshots remain identical.
    base_state = {
        k: v for k, v in req.items() if k not in ("fast_window", "quote", "reconnected")
    }
    for internal in ("retired", "legacy", "spread_history"):
        base_state.pop(internal, None)
        if old and internal in old:
            base_state[internal] = old[internal]
    return {
        **base_state,
        "bars": bars,
        "kind": "xauusd_snapshot",
        "version": 2,
    }, changed


def validate_snapshot(s: dict[str, Any]) -> None:
    require(
        s.get("kind") == "xauusd_snapshot"
        and s.get("version") == 2
        and "quote" not in s
        and "fast_window" not in s,
        "expected versioned snapshot, use import-legacy for old snapshots",
        code="INVALID_SNAPSHOT",
    )
    validate(s)
    # Canonical snapshot prices are always scaled integers, even on decimal feeds.
    raw = {k: v for k, v in s.items() if k not in ("kind", "version")}
    rebuilt, _ = reconcile({**raw, "price_format": "ctrader_int"})
    require(
        rebuilt["bars"] == s["bars"],
        "snapshot contains unordered, duplicate or out-of-window bars",
        code="INVALID_SNAPSHOT",
    )
    previous = -1
    for q in s.get("spread_history", []):
        require(
            s.get("broker_verified")
            and not s.get("provisional")
            and not s.get("legacy")
            and type(q["observed"]) is int
            and type(q["timestamp"]) is int
            and previous <= q["observed"] <= s["asof"]
            and 0 <= q["observed"] - q["timestamp"] <= 60000
            and is_market_open(s, q["observed"])
            and Decimal(q["spread"]) >= 0,
            "invalid historical spread evidence",
            code="INVALID_QUOTE",
        )
        previous = q["observed"]
    seen = list(s["rules"])
    for archived in s.get("retired", []):
        rule = archived["rule"]
        require(rule not in seen, "duplicate archived revision", code="INVALID_RULE_ID")
        seen.append(rule)
        require(
            type(archived["at"]) is int
            and s["session"][1] <= archived["at"] <= s["asof"]
            and archived["reason"] in ("withdrawn", "superseded"),
            "invalid rule retirement",
        )
        validate({**s, "rules": [rule]})
        require(
            s["since"]["M_5"] <= rule["after"],
            "missing archived M5 history",
            code="INSUFFICIENT_HISTORY",
        )
    for rule in s["rules"]:
        if "plan" in rule:
            require(
                s["since"]["M_5"] <= rule["after"],
                "missing M5 grading history",
                code="INSUFFICIENT_HISTORY",
            )
    summary(s)


def import_legacy(s: dict[str, Any]) -> dict[str, Any]:
    require(
        "kind" not in s and "version" not in s,
        "expected unversioned snapshot",
        code="INVALID_SNAPSHOT",
    )
    state = {**s, "kind": "xauusd_snapshot", "version": 2, "legacy": True}
    validate_snapshot(state)
    return state


def evidence_row(row: dict[str, Any], digits: int) -> list[Any]:
    return [row["timestamp"], *[fmt(Decimal(row[k]) / SCALE, digits) for k in FIELDS]]


def _build_context(
    s: dict[str, Any], tr14_mean: str, index: BarIndex
) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "H1_EMA20": hourly_ema20(s),
        "session_M5_tick_weighted_VWAP_estimate": session_vwap(s),
        "M15_relative_tick_volume": relative_volume(s),
        "M15_TR14_regime": volatility_regime(s, tr14_mean),
        "prior_M5_time_price_profile": time_price_profile(s),
    }
    kz = killzone_context(s, index)
    if kz is not None:
        ctx["killzones"] = kz
    return ctx


def _compute_plan_warnings(
    rules: list[dict[str, Any]],
    zones: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    warnings: dict[str, dict[str, Any]] = {}
    for r in rules:
        if "plan" not in r:
            continue
        blocking = intervening_zones(r["plan"], zones)
        if blocking:
            warnings[r["id"]] = {"intervening_zones": blocking}
    return warnings


def review(
    req: dict[str, Any],
    old: dict[str, Any] | None = None,
    fast: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    price_format = req.get("price_format", "ctrader_int")
    open_now = is_market_open(req)
    quote_summary = (
        normalize_quote(
            extract_quote(
                req["quote"],
                req["symbol"],
                req.get("symbol_id"),
                req["feed"],
                req["digits"],
            ),
            req["digits"],
            price_format,
            req["asof"],
            market_open=open_now,
        )
        if req.get("quote") is not None
        else None
    )
    s, revisions = reconcile(req, old, fast=fast)
    if quote_summary is not None:
        quote_summary["broker_verified"] = bool(
            s.get("broker_verified")
            and not s.get("provisional")
            and not s.get("legacy")
        )
        if quote_summary["broker_verified"] and quote_summary["freshness"] == "fresh":
            history = list(s.get("spread_history", []))
            point = {
                "observed": s["asof"],
                "timestamp": quote_summary["timestamp"],
                "spread": quote_summary["spread"],
            }
            if not history or point != history[-1]:
                history.append(point)
            s["spread_history"] = history
    index = bar_index(s)
    metrics = summary(s, index)
    tick: dict[str, Any] = {"feed": s["feed"], "symbol": s["symbol"], "asof": s["asof"]}
    if s.get("provisional"):
        tick["provisional"] = True
    if not open_now:
        tick["market_open"] = False
    if quote_summary is not None:
        tick["quote"] = quote_summary
    tick["context"] = _build_context(s, metrics["M15_TR14_mean"], index)
    states = {r["id"]: events(s, r) for r in s["rules"]}
    all_zones = detect_zones(s, metrics=metrics, limit=None)
    zone_info = display_zones(all_zones, s["bars"]["M_5"][-1]["close"])
    warnings = _compute_plan_warnings(s["rules"], all_zones["zones"])
    if old is None:
        tick.update(metrics)
        tick["zone_scoring_version"] = 2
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
            r["id"]: risk(r["plan"], s["digits"], quote_summary=quote_summary)
            for r in s["rules"]
            if "plan" in r
        }
        if warnings:
            tick["plan_warnings"] = warnings
    else:
        tick["baseline"] = old["asof"]
        tick["new"] = {
            p: len(rows) - len(old["bars"][p]) for p, rows in s["bars"].items()
        }
        before = summary(old)
        tick.update({k: v for k, v in metrics.items() if before[k] != v})
        previous_zones = detect_zones(old, metrics=before, limit=None)
        old_zones = display_zones(previous_zones, old["bars"]["M_5"][-1]["close"])
        if warnings != _compute_plan_warnings(old["rules"], previous_zones["zones"]):
            tick["plan_warnings"] = warnings
        if zone_info != old_zones:
            tick["zone_tolerance"] = zone_info["tolerance"]
            tick["zones"] = zone_info["zones"]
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
        if quote_summary is not None:
            spread_checks = {
                r["id"]: risk(r["plan"], s["digits"], quote_summary=quote_summary)[
                    "spread_ok"
                ]
                for r in s["rules"]
                if "plan" in r and r["plan"].get("max_spread") is not None
            }
            if spread_checks:
                tick["spread_ok"] = spread_checks
                tick["quote_ok"] = {
                    key: ok
                    and quote_summary["broker_verified"]
                    and quote_summary.get("freshness") == "fresh"
                    for key, ok in spread_checks.items()
                }
    return tick, s


def register_rules(
    snapshot: dict[str, Any],
    reg_payload: list[dict[str, Any]] | dict[str, Any],
    blackouts_override: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Register or append setup rules and blackout windows onto a verified snapshot.

    Enforces anti-backdating in code: newly added or modified rules must activate
    at or after snapshot['asof']. Unmodified rules already in snapshot are preserved.
    """
    validate_snapshot(snapshot)
    if isinstance(reg_payload, list):
        incoming_rules = reg_payload
        append_mode = False
        incoming_blackouts = blackouts_override
    else:
        require(
            isinstance(reg_payload, dict)
            and isinstance(reg_payload.get("rules"), list),
            "register payload must be a rules list or object with 'rules'",
            code="INVALID_REGISTER",
        )
        incoming_rules = list(reg_payload["rules"])
        append_mode = bool(reg_payload.get("append", False))
        incoming_blackouts = (
            blackouts_override
            if blackouts_override is not None
            else reg_payload.get("blackout_windows")
        )

    existing_by_id = {r["id"]: r for r in snapshot.get("rules", [])}
    if append_mode:
        merged_rules = list(snapshot.get("rules", []))
        for r in incoming_rules:
            require(
                r.get("id") not in existing_by_id,
                f"duplicate rule id in append mode: {r.get('id')}",
                code="INVALID_RULE_ID",
            )
            merged_rules.append(r)
    else:
        merged_rules = list(incoming_rules)

    asof = snapshot["asof"]
    for r in merged_rules:
        r_id = r.get("id")
        if r_id in existing_by_id and existing_by_id[r_id] == r:
            continue
        require(
            type(r.get("after")) is int and r["after"] >= asof,
            f"cannot backdate newly registered rule '{r_id}' before snapshot asof ({asof})",
            code="BACKDATED_RULE",
            rule_id=r_id,
            after=r.get("after"),
            asof=asof,
        )

    new_state = {**snapshot, "rules": merged_rules}
    active = {r["id"]: r for r in merged_rules}
    retired = list(snapshot.get("retired", []))
    for name, previous in existing_by_id.items():
        if active.get(name) != previous:
            retired.append(
                {
                    "rule": previous,
                    "at": asof,
                    "reason": "superseded" if name in active else "withdrawn",
                }
            )
    require(
        all(row["rule"] not in merged_rules for row in retired),
        "retired setup cannot be reactivated unchanged",
        code="INVALID_RULE_ID",
    )
    if retired:
        new_state["retired"] = retired
    if incoming_blackouts is not None:
        requested = validate_blackouts(incoming_blackouts)
        existing = snapshot.get("blackout_windows", [])
        # Lookup uses first match, so retain historical ordering for overlapping windows.
        past = [
            w if w in requested else {**w, "end": min(w["end"], asof)}
            for w in existing
            if w in requested or w["start"] <= asof
        ]
        future = [
            {**w, "start": max(w["start"], asof + 1)}
            for w in requested
            if w not in existing and w["end"] > asof
        ]
        new_state["blackout_windows"] = past + future

    validate_snapshot(new_state)

    zone_info = detect_zones(new_state, limit=None)
    states = {r["id"]: events(new_state, r) for r in merged_rules}
    plans_out = {
        r["id"]: risk(r["plan"], new_state["digits"])
        for r in merged_rules
        if "plan" in r
    }
    warnings = _compute_plan_warnings(merged_rules, zone_info["zones"])
    out: dict[str, Any] = {
        "feed": new_state["feed"],
        "symbol": new_state["symbol"],
        "asof": asof,
        "registered_rules": [r["id"] for r in merged_rules],
        "events": states,
        "plans": plans_out,
    }
    if "blackout_windows" in new_state:
        out["blackout_count"] = len(new_state["blackout_windows"])
    if warnings:
        out["plan_warnings"] = warnings
    return out, new_state
