"""CLI command dispatcher with structured JSON error output."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .constants import PERIOD
from .errors import HelperError, require
from .ingest import ingest_feed
from .io_utils import publish, write_atomic
from .journal import grade_journal
from .ledger import (
    DEFAULT_LEDGER,
    migrate_ledger,
    record_snapshot_to_ledger,
    summarize_ledger,
)
from .pricing import position_size
from .reconcile import (
    evidence_row,
    fetch_from,
    import_legacy,
    register_rules,
    review,
    validate_snapshot,
)
from .schedule import build_schedule
from .schema import get_schema
from .zones import detect_zones


def _load_input(path: Path | None, mode: str) -> dict[str, Any]:
    require(
        path is not None,
        f"{mode} requires an input JSON path",
        code="MISSING_INPUT",
        mode=mode,
    )
    assert path is not None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    require(
        isinstance(loaded, dict),
        "input JSON root must be an object",
        code="INVALID_JSON_ROOT",
    )
    return dict(loaded)


def run_cli(argv: list[str] | None = None) -> dict[str, Any] | list[Any]:
    parser = argparse.ArgumentParser(
        description="Candle evidence for XAUUSD reviews. See AGENTS.md for the JSON interface."
    )
    parser.add_argument(
        "mode",
        choices=[
            "import-legacy",
            "check",
            "update",
            "window",
            "evidence",
            "zones",
            "schedule",
            "size",
            "journal",
            "ingest",
            "register",
            "ledger",
            "schema",
        ],
    )
    parser.add_argument("input", nargs="?", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--rules", type=Path)
    parser.add_argument("--blackouts", type=Path)
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--period", choices=PERIOD)
    parser.add_argument("--from-ms", type=int)
    parser.add_argument("--to-ms", type=int)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument(
        "--action", choices=["record", "stats", "migrate"], default=None
    )
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--snapshot", type=Path, action="append", default=[])
    parser.add_argument("--corrects")
    parser.add_argument("--target", type=str, default=None)
    args = parser.parse_args(argv)

    if args.mode == "schema":
        require(
            args.input is None and not args.baseline and not args.save,
            "schema takes only optional --target",
            code="INVALID_CLI_ARGS",
        )
        return get_schema(args.target)

    if args.mode == "ledger":
        require(
            not args.baseline and not args.save,
            "ledger does not use --baseline or --save",
            code="INVALID_CLI_ARGS",
        )
        action = args.action or ("record" if args.input is not None else "stats")
        if action == "migrate":
            require(
                args.input is None,
                "use --snapshot for migration",
                code="INVALID_CLI_ARGS",
            )
            return migrate_ledger(args.ledger, args.snapshot, args.out)
        require(
            not args.snapshot and args.out is None,
            "migration arguments require --action migrate",
            code="INVALID_CLI_ARGS",
        )
        if action == "record":
            snap = _load_input(args.input, "ledger record")
            return record_snapshot_to_ledger(snap, args.ledger, corrects=args.corrects)
        require(
            args.input is None,
            "ledger stats does not take a snapshot positional input",
            code="INVALID_CLI_ARGS",
        )
        return summarize_ledger(args.ledger)

    req = _load_input(args.input, args.mode)

    if args.mode == "import-legacy":
        require(
            args.save is not None,
            "import-legacy requires --save",
            code="INVALID_CLI_ARGS",
        )
        assert args.save is not None
        publish(args.save, import_legacy(req))
        return {"legacy": True, "saved": str(args.save)}
    if args.mode in ("zones", "evidence"):
        validate_snapshot(req)
    if args.mode == "register":
        require(
            args.rules is not None and args.save is not None and not args.baseline,
            "register requires SNAPSHOT, --rules and --save",
            code="INVALID_CLI_ARGS",
        )
        assert args.rules is not None and args.save is not None
        reg_payload = json.loads(args.rules.read_text(encoding="utf-8"))
        bo_override = (
            json.loads(args.blackouts.read_text(encoding="utf-8"))
            if args.blackouts is not None
            else None
        )
        out, new_state = register_rules(req, reg_payload, bo_override)
        publish(args.save, new_state)
        return out

    if args.mode == "ingest":
        require(
            args.out is not None and not args.baseline and not args.save,
            "ingest requires --out and does not use --baseline or --save",
            code="INVALID_CLI_ARGS",
        )
        assert args.out is not None and args.input is not None
        if args.fast:
            req = {**req, "fast_window": True}
        normalized_req, meta = ingest_feed(req, args.input.resolve().parent)
        write_atomic(args.out, normalized_req)
        return {**meta, "out": str(args.out)}

    if args.mode == "evidence":
        require(
            not args.baseline and not args.save,
            "evidence uses a saved snapshot",
            code="INVALID_CLI_ARGS",
        )
        require(
            args.period
            and args.from_ms is not None
            and args.to_ms is not None
            and args.from_ms < args.to_ms,
            "specify period and half-open UTC millisecond range",
            code="INVALID_CLI_ARGS",
        )
        return [
            evidence_row(row, req["digits"])
            for row in req["bars"][args.period]
            if args.from_ms <= row["timestamp"] < args.to_ms
        ]

    if args.mode == "window":
        require(
            not args.baseline and not args.save,
            "window takes only a baseline snapshot",
            code="INVALID_CLI_ARGS",
        )
        return fetch_from(req, fast=args.fast)

    if args.mode == "zones":
        require(
            not args.baseline and not args.save,
            "zones takes only a saved snapshot",
            code="INVALID_CLI_ARGS",
        )
        require(args.limit >= 1, "--limit must be >= 1", code="INVALID_CLI_ARGS")
        return detect_zones(req, limit=args.limit)

    if args.mode == "schedule":
        require(
            not args.baseline and not args.save,
            "schedule takes only a config file",
            code="INVALID_CLI_ARGS",
        )
        return build_schedule(req)

    if args.mode == "size":
        require(
            not args.baseline and not args.save,
            "size takes only a sizing request",
            code="INVALID_CLI_ARGS",
        )
        return position_size(req)

    if args.mode == "journal":
        require(
            not args.baseline and not args.save,
            "journal takes only a saved snapshot",
            code="INVALID_CLI_ARGS",
        )
        return grade_journal(req)

    require(
        bool(args.baseline) == (args.mode == "update"),
        "update requires --baseline only",
        code="INVALID_CLI_ARGS",
    )
    old = (
        json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
    )
    out, state = review(req, old, fast=args.fast)
    if args.save:
        publish(args.save, state)
    return out


def main(argv: list[str] | None = None) -> None:
    try:
        out = run_cli(argv)
        print(json.dumps(out, separators=(",", ":"), allow_nan=False))
    except HelperError as exc:
        sys.stderr.write(
            json.dumps(exc.to_dict(), separators=(",", ":"), allow_nan=False) + "\n"
        )
        sys.exit(1)
    except (
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        ArithmeticError,
        OSError,
    ) as exc:
        err_payload = {
            "error": "Candle review unavailable",
            "error_code": type(exc).__name__.upper(),
            "message": str(exc),
        }
        sys.stderr.write(
            json.dumps(err_payload, separators=(",", ":"), allow_nan=False) + "\n"
        )
        sys.exit(1)
