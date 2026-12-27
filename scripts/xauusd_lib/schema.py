"""Typed JSON Schemas for all XAUUSD CLI commands."""

from __future__ import annotations

from typing import Any

from .constants import (
    ALL_PREDICATE_FIELDS,
    ENTRY_MODES,
    OPS,
    PERIOD,
    PRICE_FORMATS,
    SCHEDULE_PRESETS,
)
from .errors import require

PREDICATE_TRIPLE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 3,
    "maxItems": 3,
    "prefixItems": [
        {"type": "string", "enum": sorted(ALL_PREDICATE_FIELDS)},
        {"type": "string", "enum": sorted(OPS)},
        {"type": ["string", "number"]},
    ],
}

PREDICATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["period"],
    "properties": {
        "period": {"type": "string", "enum": list(PERIOD)},
        "all": {"type": "array", "minItems": 1, "items": PREDICATE_TRIPLE_SCHEMA},
        "any": {"type": "array", "minItems": 1, "items": PREDICATE_TRIPLE_SCHEMA},
        "within_bars": {"type": "integer", "minimum": 1},
        "allow_same_bar": {"type": "boolean"},
    },
    "anyOf": [{"required": ["all"]}, {"required": ["any"]}],
}

SCHEMAS: dict[str, dict[str, Any]] = {
    "check": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "XAUUSD Check / Update Request",
        "type": "object",
        "required": [
            "instrument",
            "feed",
            "symbol",
            "digits",
            "asof",
            "session",
            "breaks",
            "since",
            "bars",
            "rules",
        ],
        "properties": {
            "instrument": {"const": "XAUUSD"},
            "feed": {"type": "string", "minLength": 1},
            "symbol": {"type": "string", "minLength": 1},
            "digits": {"type": "integer", "minimum": 0, "maximum": 5},
            "price_format": {"type": "string", "enum": list(PRICE_FORMATS)},
            "provisional": {"type": "boolean"},
            "fast_window": {"type": "boolean"},
            "timezone": {"type": "string"},
            "profile_step": {"type": ["string", "number"]},
            "asof": {"type": "integer"},
            "session": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {"type": "integer"},
            },
            "breaks": {
                "type": "array",
                "items": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 2,
                    "items": {"type": "integer"},
                },
            },
            "comparison_sessions": {
                "type": "array",
                "maxItems": 20,
                "items": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 2,
                    "items": {"type": "integer"},
                },
            },
            "quote": {
                "type": "object",
                "required": ["bid", "ask"],
                "properties": {
                    "bid": {"type": ["integer", "number", "string"]},
                    "ask": {"type": ["integer", "number", "string"]},
                    "timestamp": {"type": "integer"},
                    "price_format": {"type": "string", "enum": list(PRICE_FORMATS)},
                },
            },
            "blackout_windows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["start", "end"],
                    "properties": {
                        "start": {"type": "integer"},
                        "end": {"type": "integer"},
                        "label": {"type": "string"},
                    },
                },
            },
            "since": {
                "type": "object",
                "required": list(PERIOD),
                "properties": {p: {"type": "integer"} for p in PERIOD},
            },
            "bars": {
                "type": "object",
                "required": list(PERIOD),
                "properties": {p: {"type": "array"} for p in PERIOD},
            },
            "rules": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["id", "after", "steps", "invalid"],
                    "properties": {
                        "setup_type": {"type": "string"},
                        "id": {"type": "string", "minLength": 1},
                        "after": {"type": "integer"},
                        "expires_at": {"type": ["integer", "null"]},
                        "blackout_windows": {"type": "array"},
                        "steps": {
                            "type": "array",
                            "minItems": 1,
                            "items": PREDICATE_SCHEMA,
                        },
                        "invalid": PREDICATE_SCHEMA,
                        "plan": {
                            "type": "object",
                            "required": ["direction", "entry", "stop", "targets"],
                            "properties": {
                                "direction": {"enum": ["long", "short"]},
                                "entry": {"type": ["string", "number"]},
                                "entry_zone": {
                                    "type": "array",
                                    "minItems": 2,
                                    "maxItems": 2,
                                },
                                "entry_deadline": {"type": "integer"},
                                "entry_mode": {"enum": list(ENTRY_MODES)},
                                "stop": {"type": ["string", "number"]},
                                "targets": {"type": "array", "minItems": 1},
                                "weights": {"type": "array", "minItems": 1},
                                "breakeven_timing": {"enum": ["next_bar", "immediate"]},
                                "breakeven_after_tp": {"type": "integer", "minimum": 1},
                                "max_spread": {"type": ["string", "number"]},
                                "costs": {"type": "object"},
                            },
                        },
                    },
                },
            },
        },
    },
    "schedule": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "XAUUSD Schedule Config",
        "type": "object",
        "required": ["asof"],
        "properties": {
            "asof": {"type": ["integer", "string"]},
            "preset": {"type": "string", "enum": sorted(SCHEDULE_PRESETS)},
            "timezone": {"type": "string"},
            "open_hm": {"type": "string"},
            "close_hm": {"type": "string"},
            "comparison_count": {"type": "integer", "minimum": 0, "maximum": 20},
            "holidays": {"type": "array"},
        },
    },
    "size": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "XAUUSD Position Size Request",
        "type": "object",
        "required": [
            "digits",
            "direction",
            "entry",
            "stop",
            "contract_size",
            "lot_step",
            "min_lot",
            "max_lot",
        ],
    },
    "ingest": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "XAUUSD Raw Feed Ingest Config",
        "type": "object",
        "required": ["asof", "bars_files"],
        "properties": {
            "feed": {"type": "string"},
            "symbol": {"type": "string"},
            "digits": {"type": "integer", "minimum": 0, "maximum": 5},
            "price_format": {"type": "string", "enum": list(PRICE_FORMATS)},
            "provisional": {"type": "boolean"},
            "fast_window": {"type": "boolean"},
            "asof": {"type": ["integer", "string"]},
            "baseline_file": {"type": "string"},
            "schedule_config": {"type": "object"},
            "schedule_file": {"type": "string"},
            "bars_files": {
                "type": "object",
                "required": list(PERIOD),
                "properties": {p: {"type": ["string", "array"]} for p in PERIOD},
            },
            "symbol_id": {"type": "integer"},
            "quote_file": {"type": "string"},
            "quote": {"type": "object"},
            "rules": {"type": "array"},
            "rules_file": {"type": "string"},
            "blackout_windows": {"type": "array"},
        },
    },
    "register": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "XAUUSD Register Rules Payload",
        "oneOf": [
            {"type": "array"},
            {
                "type": "object",
                "required": ["rules"],
                "properties": {
                    "append": {"type": "boolean"},
                    "rules": {"type": "array"},
                    "blackout_windows": {"type": "array"},
                },
            },
        ],
    },
}


for mode in ("check", "ingest"):
    SCHEMAS[mode]["properties"].update(
        reconnected={"type": "boolean"},
        symbol_id={"type": "integer", "minimum": 1},
        broker_verified={"type": "boolean"},
    )

rule_schema = SCHEMAS["check"]["properties"]["rules"]
SCHEMAS["register"]["oneOf"][0] = rule_schema
SCHEMAS["register"]["oneOf"][1]["properties"]["rules"] = rule_schema
SCHEMAS["ingest"]["properties"]["rules"] = rule_schema
SCHEMAS["update"] = SCHEMAS["check"]
SCHEMAS["snapshot"] = {
    **SCHEMAS["check"],
    "title": "Canonical XAUUSD snapshot",
    "required": [*SCHEMAS["check"]["required"], "kind", "version"],
    "properties": {
        **SCHEMAS["check"]["properties"],
        "kind": {"const": "xauusd_snapshot"},
        "version": {"const": 2},
        "legacy": {"type": "boolean"},
        "retired": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["rule", "at", "reason"],
                "properties": {
                    "rule": rule_schema["items"],
                    "at": {"type": "integer"},
                    "reason": {"enum": ["withdrawn", "superseded"]},
                },
            },
        },
        "spread_history": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["timestamp", "observed", "spread"],
            },
        },
        "quote": False,
        "fast_window": False,
    },
}


def get_schema(mode: str | None = None) -> dict[str, Any]:
    if mode is None:
        return SCHEMAS
    require(mode in SCHEMAS, f"unknown schema mode: {mode}", code="INVALID_SCHEMA_MODE")
    return SCHEMAS[mode]
