"""Core constants for XAUUSD intraday candle analysis."""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import Any

PERIOD: dict[str, int] = {"H_1": 3_600_000, "M_15": 900_000, "M_5": 300_000}
FIELDS: tuple[str, ...] = ("open", "high", "low", "close")
VIRTUAL_FIELDS: tuple[str, ...] = (
    "body",
    "range",
    "upper_wick",
    "lower_wick",
    "upper_wick_ratio",
    "lower_wick_ratio",
    "body_ratio",
    "prev_open",
    "prev_high",
    "prev_low",
    "prev_close",
)
ALL_PREDICATE_FIELDS: frozenset[str] = frozenset((*FIELDS, *VIRTUAL_FIELDS))
RATIO_FIELDS: frozenset[str] = frozenset(
    ("upper_wick_ratio", "lower_wick_ratio", "body_ratio")
)
PREV_FIELDS: frozenset[str] = frozenset(
    ("prev_open", "prev_high", "prev_low", "prev_close")
)

OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
}

SCALE: int = 100_000
COST_KEYS: tuple[str, ...] = ("spread", "commission", "slippage")
PRICE_FORMATS: tuple[str, ...] = ("ctrader_int", "decimal")
ENTRY_MODES: tuple[str, ...] = ("limit", "stop", "trigger_close")

SCHEDULE_PRESETS: dict[str, dict[str, str]] = {
    "ic_markets_xauusd": {
        "timezone": "America/New_York",
        "open_hm": "18:00",
        "close_hm": "17:00",
    }
}

PERIOD_WEIGHTS: dict[str, int] = {"H_1": 3, "M_15": 2, "M_5": 1}
