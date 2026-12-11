"""Expressive multi-step price-action predicate engine with news blackouts."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .constants import (
    ALL_PREDICATE_FIELDS,
    FIELDS,
    OPS,
    PERIOD,
    PREV_FIELDS,
    RATIO_FIELDS,
    SCALE,
)
from .errors import require
from .pricing import fmt, price


def validate_blackouts(windows: Any) -> list[dict[str, Any]]:
    require(isinstance(windows, list), "blackout_windows must be a list", code="INVALID_BLACKOUT")
    cleaned: list[dict[str, Any]] = []
    for item in windows:
        require(
            isinstance(item, dict)
            and type(item.get("start")) is int
            and type(item.get("end")) is int
            and item["start"] <= item["end"],
            "invalid blackout window bounds",
            code="INVALID_BLACKOUT",
        )
        entry: dict[str, Any] = {"start": item["start"], "end": item["end"]}
        if item.get("label"):
            require(isinstance(item["label"], str), "blackout label must be string", code="INVALID_BLACKOUT")
            entry["label"] = item["label"]
        cleaned.append(entry)
    return cleaned


def _validate_triple(triple: Any, digits: int) -> None:
    require(
        isinstance(triple, (list, tuple)) and len(triple) == 3,
        "predicate triple must have 3 elements",
        code="INVALID_PREDICATE",
    )
    field, op, value = triple
    require(
        field in ALL_PREDICATE_FIELDS and op in OPS,
        "unknown predicate",
        code="INVALID_PREDICATE",
    )
    if field in RATIO_FIELDS:
        if isinstance(value, str) and value in RATIO_FIELDS:
            return
        require(not isinstance(value, str) or value not in ALL_PREDICATE_FIELDS, "cannot compare ratio field to price field", code="INVALID_PREDICATE")
        r_val = price(value)
        require(
            Decimal(0) <= r_val <= Decimal(1),
            "ratio predicate value must be in [0, 1]",
            code="INVALID_PREDICATE",
        )
        return

    if isinstance(value, str) and value in ALL_PREDICATE_FIELDS:
        require(
            value not in RATIO_FIELDS,
            "cannot compare price field to ratio field",
            code="INVALID_PREDICATE",
        )
        return

    d_val = price(value)
    if field in FIELDS or field in PREV_FIELDS:
        require(d_val > 0, "OHLC predicate threshold must be positive", code="INVALID_PREDICATE")
    else:
        require(d_val >= 0, "candle range/body/wick threshold must be nonnegative", code="INVALID_PREDICATE")
    require(
        d_val == price(fmt(d_val, digits)),
        "predicate precision",
        code="PRECISION_ERROR",
    )


def validate_predicate(cond: dict[str, Any], req: dict[str, Any], after: int) -> None:
    require(isinstance(cond, dict), "predicate must be an object", code="INVALID_PREDICATE")
    p = cond.get("period")
    require(p in PERIOD, "unknown predicate period", code="INVALID_PREDICATE")
    assert isinstance(p, str)
    require(req["since"][p] <= after, "missing setup history", code="INSUFFICIENT_HISTORY")
    has_all = "all" in cond and cond["all"] is not None
    has_any = "any" in cond and cond["any"] is not None
    require(has_all or has_any, "empty predicate", code="INVALID_PREDICATE")
    if has_all:
        require(isinstance(cond["all"], list) and len(cond["all"]) > 0, "empty predicate", code="INVALID_PREDICATE")
        for triple in cond["all"]:
            _validate_triple(triple, req["digits"])
    if has_any:
        require(isinstance(cond["any"], list) and len(cond["any"]) > 0, "empty any predicate", code="INVALID_PREDICATE")
        for triple in cond["any"]:
            _validate_triple(triple, req["digits"])
    if "within_bars" in cond and cond["within_bars"] is not None:
        wb = cond["within_bars"]
        require(type(wb) is int and wb >= 1, "within_bars must be a positive integer", code="INVALID_PREDICATE")
    if "allow_same_bar" in cond and cond["allow_same_bar"] is not None:
        require(type(cond["allow_same_bar"]) is bool, "allow_same_bar must be boolean", code="INVALID_PREDICATE")


def _field_value(
    field: str,
    row: dict[str, Any],
    prev_row: dict[str, Any] | None,
) -> int | Decimal | None:
    if field in FIELDS:
        return int(row[field])
    if field in PREV_FIELDS:
        if prev_row is None:
            return None
        base_key = field.removeprefix("prev_")
        return int(prev_row[base_key])
    o, h, l, c = int(row["open"]), int(row["high"]), int(row["low"]), int(row["close"])
    rng = h - l
    body = abs(c - o)
    upper = h - max(o, c)
    lower = min(o, c) - l
    if field == "body":
        return body
    if field == "range":
        return rng
    if field == "upper_wick":
        return upper
    if field == "lower_wick":
        return lower
    if rng == 0:
        return Decimal(0)
    if field == "upper_wick_ratio":
        return Decimal(upper) / Decimal(rng)
    if field == "lower_wick_ratio":
        return Decimal(lower) / Decimal(rng)
    if field == "body_ratio":
        return Decimal(body) / Decimal(rng)
    raise ValueError(f"unknown field: {field}")


def _eval_triple(
    triple: list[Any],
    row: dict[str, Any],
    prev_row: dict[str, Any] | None,
) -> bool:
    k, op, v = triple
    lhs = _field_value(k, row, prev_row)
    if lhs is None:
        return False
    if isinstance(v, str) and v in ALL_PREDICATE_FIELDS:
        rhs = _field_value(v, row, prev_row)
        if rhs is None:
            return False
        return bool(OPS[op](lhs, rhs))
    if k in RATIO_FIELDS:
        return bool(OPS[op](lhs, price(v)))
    return bool(OPS[op](Decimal(int(lhs)), price(v) * SCALE))


def matches(
    c: dict[str, Any],
    p: str,
    r: dict[str, Any],
    prev_r: dict[str, Any] | None = None,
) -> bool:
    if c["period"] != p:
        return False
    if c.get("all") and not all(_eval_triple(t, r, prev_r) for t in c["all"]):
        return False
    return not c.get("any") or any(_eval_triple(t, r, prev_r) for t in c["any"])


def predicate_evidence(
    cond: dict[str, Any],
    row: dict[str, Any],
    digits: int,
    prev_row: dict[str, Any] | None = None,
) -> dict[str, str]:
    keys: list[str] = []
    triples = [*(cond.get("all") or []), *(cond.get("any") or [])]
    for k, _, v in triples:
        if k not in keys:
            keys.append(k)
        if isinstance(v, str) and v in ALL_PREDICATE_FIELDS and v not in keys:
            keys.append(v)
    out: dict[str, str] = {}
    for k in keys:
        val = _field_value(k, row, prev_row)
        if val is None:
            continue
        if k in RATIO_FIELDS:
            out[k] = fmt(Decimal(val), 4)
        else:
            out[k] = fmt(Decimal(int(val)) / SCALE, digits)
    return out


def _active_blackout(ts: int, windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    for w in windows:
        if w["start"] <= ts <= w["end"]:
            return w
    return None


def events(s: dict[str, Any], rule: dict[str, Any]) -> list[list[Any]]:
    periods = {c["period"] for c in [*rule["steps"], rule["invalid"]]}
    for step in rule["steps"]:
        if step.get("invalid"):
            periods.add(step["invalid"]["period"])

    stream: dict[int, dict[str, tuple[dict[str, Any], dict[str, Any] | None]]] = {}
    for p in periods:
        rows = s["bars"][p]
        for idx, r in enumerate(rows):
            t = r["timestamp"] + PERIOD[p]
            if r["timestamp"] >= rule["after"]:
                prev_r = rows[idx - 1] if idx > 0 else None
                stream.setdefault(t, {})[p] = (r, prev_r)

    blackouts = [
        *(s.get("blackout_windows") or []),
        *(rule.get("blackout_windows") or []),
    ]
    out: list[list[Any]] = []
    expires_at = rule.get("expires_at")
    triggered = False
    terminated = False
    step_idx = 0
    last_step_close: int | None = None

    def count_elapsed_bars(period_name: str, since_close: int, up_to_close: int) -> int:
        return sum(
            1
            for r in s["bars"][period_name]
            if since_close < r["timestamp"] + PERIOD[period_name] <= up_to_close
        )

    for t, group in sorted(stream.items()):
        if expires_at is not None and not triggered and t > expires_at:
            out.append(["expired", expires_at, None, {}])
            terminated = True
            break

        if not triggered and step_idx > 0 and last_step_close is not None:
            cur_cond = rule["steps"][step_idx]
            wb = cur_cond.get("within_bars")
            if wb is not None:
                elapsed = count_elapsed_bars(cur_cond["period"], last_step_close, t)
                # If already past within_bars before evaluating or at a later bar past wb
                if elapsed > wb:
                    out.append(
                        [
                            "expired",
                            t,
                            cur_cond["period"],
                            {"within_bars": str(wb)},
                        ]
                    )
                    terminated = True
                    break

        invalids = [rule["invalid"]]
        if not triggered and rule["steps"][step_idx].get("invalid"):
            invalids.append(rule["steps"][step_idx]["invalid"])

        hit_invalid: dict[str, Any] | None = None
        for inv in invalids:
            inv_p = inv["period"]
            if inv_p in group:
                r_inv, prev_inv = group[inv_p]
                if matches(inv, inv_p, r_inv, prev_inv):
                    hit_invalid = inv
                    break
        if hit_invalid is not None:
            inv_p = hit_invalid["period"]
            row, prev_row = group[inv_p]
            out.append(
                [
                    "invalidated",
                    t,
                    inv_p,
                    predicate_evidence(hit_invalid, row, s["digits"], prev_row),
                ]
            )
            terminated = True
            break

        while not triggered and step_idx < len(rule["steps"]):
            cond = rule["steps"][step_idx]
            if step_idx > 0 and last_step_close == t and not cond.get("allow_same_bar", False):
                break
            if step_idx > 0 and last_step_close is not None and cond.get("within_bars") is not None:
                elapsed = count_elapsed_bars(cond["period"], last_step_close, t)
                if elapsed > cond["within_bars"]:
                    out.append(
                        [
                            "expired",
                            t,
                            cond["period"],
                            {"within_bars": str(cond["within_bars"])},
                        ]
                    )
                    terminated = True
                    break
            c_p = cond["period"]
            if c_p not in group:
                break
            row, prev_row = group[c_p]
            if not matches(cond, c_p, row, prev_row):
                if (
                    step_idx > 0
                    and last_step_close is not None
                    and cond.get("within_bars") is not None
                    and count_elapsed_bars(c_p, last_step_close, t) >= cond["within_bars"]
                ):
                    out.append(
                        [
                            "expired",
                            t,
                            c_p,
                            {"within_bars": str(cond["within_bars"])},
                        ]
                    )
                    terminated = True
                break

            is_final = step_idx + 1 == len(rule["steps"])
            ev_data = predicate_evidence(cond, row, s["digits"], prev_row)
            if is_final and blackouts:
                hit_bo = _active_blackout(t, blackouts)
                if hit_bo is not None:
                    bo_ev = {**ev_data, "blackout": hit_bo.get("label", "active")}
                    out.append(["blocked_by_news", t, c_p, bo_ev])
                    terminated = True
                    break

            tag = "triggered" if is_final else "step"
            out.append([tag, t, c_p, ev_data])
            step_idx += 1
            last_step_close = t
            if tag == "triggered":
                triggered = True
                break
            # If the next step has a stage-specific invalidation that already holds on this bar
            # when allow_same_bar is true, check it before allowing same-bar progression.
            next_cond = rule["steps"][step_idx]
            if not next_cond.get("allow_same_bar", False):
                break
            next_inv = next_cond.get("invalid")
            if next_inv and next_inv["period"] in group:
                r_ni, prev_ni = group[next_inv["period"]]
                if matches(next_inv, next_inv["period"], r_ni, prev_ni):
                    out.append(
                        [
                            "invalidated",
                            t,
                            next_inv["period"],
                            predicate_evidence(next_inv, r_ni, s["digits"], prev_ni),
                        ]
                    )
                    terminated = True
                    break
        if terminated:
            break

    if (
        not terminated
        and not triggered
        and expires_at is not None
        and s["asof"] >= expires_at
    ):
        out.append(["expired", expires_at, None, {}])
    return out
