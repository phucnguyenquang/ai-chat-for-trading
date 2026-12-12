"""Exact Decimal/integer price normalization, cost parsing, and risk math."""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any

from .constants import COST_KEYS, ENTRY_MODES, SCALE
from .errors import require


def price(x: Any) -> Decimal:
    require(
        not isinstance(x, bool), "boolean is not a valid price", code="INVALID_PRICE"
    )
    try:
        n = Decimal(str(x))
    except Exception as exc:
        raise ValueError(f"invalid decimal price: {x}") from exc
    require(n.is_finite(), "non-finite price", code="INVALID_PRICE")
    return n


def fmt(n: Decimal, digits: int) -> str:
    return format(n.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def parse_costs(costs: Any, digits: int) -> Decimal:
    require(isinstance(costs, dict), "costs must be an object", code="INVALID_COSTS")
    unknown = set(costs) - set(COST_KEYS)
    require(
        not unknown,
        f"unknown cost fields: {', '.join(sorted(unknown))}",
        code="INVALID_COSTS",
    )
    total = Decimal(0)
    for k in COST_KEYS:
        if k in costs and costs[k] is not None:
            val = price(costs[k])
            require(val >= 0, f"negative {k}", code="INVALID_COSTS")
            require(
                val == price(fmt(val, digits)),
                f"{k} exceeds symbol precision",
                code="PRECISION_ERROR",
            )
            total += val
    return total


def normalize_bar_price(value: Any, digits: int, price_format: str) -> int:
    if price_format == "ctrader_int":
        require(
            type(value) is int and value > 0 and value % (10 ** (5 - digits)) == 0,
            "expected raw cTrader integers at symbol precision",
            code="PRECISION_ERROR",
        )
        return int(value)
    require(
        not isinstance(value, bool) and isinstance(value, (int, float, str)),
        "expected decimal price",
        code="INVALID_PRICE",
    )
    d = price(value)
    require(d > 0, "bar prices must be positive", code="INVALID_PRICE")
    require(
        d == price(fmt(d, digits)),
        "bar price exceeds symbol precision",
        code="PRECISION_ERROR",
    )
    return int(d * SCALE)


def normalize_quote(
    quote: Any,
    digits: int,
    price_format: str,
    asof: int,
    *,
    market_open: bool = True,
    stale_after_ms: int = 60_000,
) -> dict[str, Any]:
    require(isinstance(quote, dict), "quote must be an object", code="INVALID_QUOTE")
    if quote.get("errorCode") or quote.get("error"):
        err_msg = (
            quote.get("error") or quote.get("description") or quote.get("errorCode")
        )
        require(False, f"broker quote error: {err_msg}", code="QUOTE_ERROR")
    require(
        "bid" in quote and "ask" in quote,
        "quote requires both bid and ask",
        code="QUOTE_ERROR",
    )
    q_fmt = quote.get("price_format", price_format)
    require(
        q_fmt in ("ctrader_int", "decimal"),
        "invalid quote price_format",
        code="INVALID_QUOTE",
    )
    bid_i = normalize_bar_price(quote["bid"], digits, q_fmt)
    ask_i = normalize_bar_price(quote["ask"], digits, q_fmt)
    require(ask_i >= bid_i, "ask must be >= bid", code="INVALID_QUOTE")
    bid_d = Decimal(bid_i) / SCALE
    ask_d = Decimal(ask_i) / SCALE
    spread_d = ask_d - bid_d
    out: dict[str, Any] = {
        "bid": fmt(bid_d, digits),
        "ask": fmt(ask_d, digits),
        "spread": fmt(spread_d, digits),
    }
    out["freshness"] = "unknown"
    if "timestamp" in quote and quote["timestamp"] is not None:
        ts = quote["timestamp"]
        require(
            type(ts) is int and ts > 0, "invalid quote timestamp", code="INVALID_QUOTE"
        )
        age = asof - ts
        out["timestamp"] = ts
        out["age_ms"] = age
        out["freshness"] = (
            "future"
            if age < 0
            else "closed"
            if not market_open
            else "stale"
            if age > stale_after_ms
            else "fresh"
        )
        if market_open and age > stale_after_ms:
            out["stale"] = True
    return out


def risk(
    plan: dict[str, Any], digits: int, quote_summary: dict[str, Any] | None = None
) -> dict[str, Any]:
    entry, stop = map(price, (plan["entry"], plan["stop"]))
    require(
        plan["direction"] in ("long", "short"),
        "invalid plan direction",
        code="INVALID_PLAN",
    )
    sign = {"long": 1, "short": -1}[plan["direction"]]
    loss = sign * (entry - stop)
    require(
        isinstance(plan["targets"], list) and plan["targets"],
        "targets must be a nonempty list",
        code="INVALID_PLAN",
    )
    targets = list(map(price, plan["targets"]))
    require(
        all(v > 0 for v in [entry, stop, *targets]),
        "plan prices must be positive",
        code="INVALID_PLAN",
    )
    require(loss > 0, "invalid protective stop", code="INVALID_PLAN")
    gains = [sign * (t - entry) for t in targets]
    require(
        all(g > 0 for g in gains), "target on wrong side of entry", code="INVALID_PLAN"
    )
    for x in [entry, stop, *targets]:
        require(
            x == price(fmt(x, digits)),
            "plan exceeds symbol precision",
            code="PRECISION_ERROR",
        )
    require(
        all(a < b for a, b in pairwise(gains)),
        "targets must progress away from entry",
        code="INVALID_PLAN",
    )

    if "entry_zone" in plan and plan["entry_zone"] is not None:
        ez = plan["entry_zone"]
        require(
            isinstance(ez, list) and len(ez) == 2,
            "entry_zone must be [low, high]",
            code="INVALID_PLAN",
        )
        ez_low, ez_high = price(ez[0]), price(ez[1])
        require(
            0 < ez_low <= ez_high,
            "invalid entry_zone bounds",
            code="INVALID_PLAN",
        )
        for x in (ez_low, ez_high):
            require(
                x == price(fmt(x, digits)),
                "entry_zone exceeds symbol precision",
                code="PRECISION_ERROR",
            )
        if sign == 1:
            require(
                ez_low > stop and ez_high < targets[0],
                "entry_zone conflicts with stop/target",
                code="INVALID_PLAN",
            )
        else:
            require(
                ez_high < stop and ez_low > targets[0],
                "entry_zone conflicts with stop/target",
                code="INVALID_PLAN",
            )

    if "entry_mode" in plan and plan["entry_mode"] is not None:
        require(
            plan["entry_mode"] in ENTRY_MODES, "invalid entry_mode", code="INVALID_PLAN"
        )

    require(
        plan.get("breakeven_timing", "next_bar") in ("next_bar", "immediate"),
        "unsupported breakeven timing",
        code="INVALID_PLAN",
    )
    weights: list[Decimal] | None = None
    if "weights" in plan and plan["weights"] is not None:
        raw_w = plan["weights"]
        require(
            isinstance(raw_w, list) and len(raw_w) == len(targets),
            "weights must match targets length",
            code="INVALID_PLAN",
        )
        weights = [price(w) for w in raw_w]
        require(
            all(w > 0 for w in weights) and sum(weights) == Decimal(1),
            "weights must be positive and sum to 1",
            code="INVALID_PLAN",
        )

    if "breakeven_after_tp" in plan and plan["breakeven_after_tp"] is not None:
        be_tp = plan["breakeven_after_tp"]
        require(
            type(be_tp) is int and 1 <= be_tp <= len(targets),
            "breakeven_after_tp must be a valid 1-based target index",
            code="INVALID_PLAN",
        )

    gross_rs = [g / loss for g in gains]
    out: dict[str, Any] = {
        "risk": fmt(loss, digits),
        "gross_R": [fmt(r, 2) for r in gross_rs],
    }
    if weights is not None:
        w_gross = sum((w * r for w, r in zip(weights, gross_rs)), Decimal(0))
        out["weighted_gross_R"] = fmt(w_gross, 2)

    if "costs" in plan and plan["costs"] is not None:
        total_cost = parse_costs(plan["costs"], digits)
        net_risk = loss + total_cost
        net_rs = [(g - total_cost) / net_risk for g in gains]
        out.update(
            {
                "cost": fmt(total_cost, digits),
                "net_risk": fmt(net_risk, digits),
                "net_R": [fmt(r, 2) for r in net_rs],
            }
        )
        if weights is not None:
            w_net = sum((w * r for w, r in zip(weights, net_rs)), Decimal(0))
            out["weighted_net_R"] = fmt(w_net, 2)

    if "max_spread" in plan and plan["max_spread"] is not None:
        max_sp = price(plan["max_spread"])
        require(
            max_sp >= 0 and max_sp == price(fmt(max_sp, digits)),
            "invalid max_spread",
            code="INVALID_PLAN",
        )
        out["max_spread"] = fmt(max_sp, digits)
        if quote_summary is not None:
            out["spread_ok"] = price(quote_summary["spread"]) <= max_sp
            out["quote_ok"] = (
                out["spread_ok"]
                and quote_summary.get("broker_verified", False)
                and quote_summary.get("freshness") == "fresh"
            )

    return out


def intervening_zones(
    plan: dict[str, Any],
    zones: list[dict[str, Any]],
) -> list[list[str]]:
    """Return structural zones lying strictly between reference entry and TP1."""
    entry_d = price(plan["entry"])
    tp1_d = price(plan["targets"][0])
    lo, hi = (entry_d, tp1_d) if entry_d < tp1_d else (tp1_d, entry_d)
    blocking: list[list[str]] = []
    for z in zones:
        z_lo, z_hi = price(z["zone"][0]), price(z["zone"][1])
        # Strictly inside (entry, tp1): zone does not contain entry and does not contain tp1,
        # yet overlaps the open travel path between entry and tp1.
        if z_lo > lo and z_hi < hi:
            blocking.append(list(z["zone"]))
    return blocking


def position_size(req: dict[str, Any]) -> dict[str, Any]:
    digits = req["digits"]
    require(
        type(digits) is int and 0 <= digits <= 5,
        "invalid precision",
        code="PRECISION_ERROR",
    )
    require(
        req["direction"] in ("long", "short"), "invalid direction", code="INVALID_SIZE"
    )
    entry, stop = map(price, (req["entry"], req["stop"]))
    sign = {"long": 1, "short": -1}[req["direction"]]
    loss = sign * (entry - stop)
    require(
        entry > 0 and stop > 0, "entry and stop must be positive", code="INVALID_PRICE"
    )
    require(loss > 0, "invalid protective stop", code="INVALID_SIZE")
    for x in (entry, stop):
        require(
            x == price(fmt(x, digits)),
            "price exceeds symbol precision",
            code="PRECISION_ERROR",
        )
    contract_size = price(req["contract_size"])
    lot_step = price(req["lot_step"])
    min_lot = price(req["min_lot"])
    max_lot = price(req["max_lot"])
    require(
        contract_size > 0 and lot_step > 0 and min_lot > 0 and max_lot >= min_lot,
        "invalid contract or lot limits",
        code="INVALID_SIZE",
    )
    has_amount = req.get("risk_amount") is not None
    has_pct = req.get("balance") is not None or req.get("risk_pct") is not None
    require(
        has_amount != has_pct,
        "provide either risk_amount or balance + risk_pct",
        code="INVALID_SIZE",
    )
    balance: Decimal | None = None
    if has_amount:
        risk_budget = price(req["risk_amount"])
        require(risk_budget > 0, "risk_amount must be positive", code="INVALID_SIZE")
    else:
        require(
            req.get("balance") is not None and req.get("risk_pct") is not None,
            "provide both balance and risk_pct",
            code="INVALID_SIZE",
        )
        balance = price(req["balance"])
        risk_pct = price(req["risk_pct"])
        require(
            balance > 0 and 0 < risk_pct <= 100,
            "invalid balance or risk_pct",
            code="INVALID_SIZE",
        )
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
    exp = lot_step.normalize().as_tuple().exponent
    assert isinstance(exp, int)
    lot_digits = max(0, -exp)
    actual_risk = lots * risk_per_oz * contract_size
    out: dict[str, Any] = {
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
