"""Direct feed ingestion adapter for raw cTrader MCP and decimal fallback dumps."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .constants import FIELDS, PERIOD, PRICE_FORMATS
from .errors import require
from .identity import check_identity
from .identity import extract_quote as _extract_quote_dict
from .pricing import normalize_quote
from .reconcile import fetch_from
from .schedule import build_schedule, parse_asof


def _resolve_path(path_str: str, base_dir: Path) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (base_dir / p)


def _extract_bar_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("trendbar", "trendbars", "bars", "candles", "data", "result"):
            val = payload.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for inner_k in ("trendbar", "trendbars", "bars", "candles"):
                    inner_list = val.get(inner_k)
                    if isinstance(inner_list, list):
                        return list(inner_list)
    raise ValueError("unrecognized raw candle payload shape")


def _parse_bar_timestamp(raw: dict[str, Any]) -> int:
    if "timestamp" in raw and raw["timestamp"] is not None:
        ts = raw["timestamp"]
        if type(ts) is int:
            # Auto-promote epoch seconds if < 10^11
            return ts * 1000 if ts < 100_000_000_000 else ts
        if isinstance(ts, str):
            return parse_asof(ts)
    if "utcTimestampInMinutes" in raw and raw["utcTimestampInMinutes"] is not None:
        mins = raw["utcTimestampInMinutes"]
        require(
            type(mins) is int,
            "utcTimestampInMinutes must be integer",
            code="INVALID_BAR_TIME",
        )
        return int(mins) * 60_000
    if "time" in raw and raw["time"] is not None:
        t_val = raw["time"]
        if type(t_val) is int:
            return t_val * 1000 if t_val < 100_000_000_000 else t_val
        if isinstance(t_val, str):
            return parse_asof(t_val)
    raise ValueError("bar missing timestamp / utcTimestampInMinutes / time")


def _normalize_raw_bar(raw: Any, price_format: str) -> dict[str, Any]:
    if isinstance(raw, (list, tuple)):
        require(
            len(raw) in (5, 6),
            "array bar must be [timestamp, open, high, low, close] or include volume",
            code="INVALID_OHLC",
        )
        ts = _parse_bar_timestamp({"timestamp": raw[0]})
        arr_bar: dict[str, Any] = {
            "timestamp": ts,
            "open": raw[1],
            "high": raw[2],
            "low": raw[3],
            "close": raw[4],
        }
        if len(raw) == 6 and raw[5] is not None:
            arr_bar["volume"] = int(raw[5])
        return arr_bar

    require(
        isinstance(raw, dict),
        "raw bar must be an object or OHLCV array",
        code="INVALID_OHLC",
    )
    ts = _parse_bar_timestamp(raw)
    # Handle cTrader OpenAPI relative delta trendbars (low + deltaOpen/deltaHigh/deltaClose).
    if (
        price_format == "ctrader_int"
        and "low" in raw
        and any(k in raw for k in ("deltaOpen", "deltaHigh", "deltaClose"))
        and not all(k in raw for k in ("open", "high", "close"))
    ):
        low_i = int(raw["low"])
        open_i = low_i + int(raw.get("deltaOpen", 0))
        high_i = low_i + int(raw.get("deltaHigh", 0))
        close_i = low_i + int(raw.get("deltaClose", 0))
        bar: dict[str, Any] = {
            "timestamp": ts,
            "open": open_i,
            "high": high_i,
            "low": low_i,
            "close": close_i,
        }
    else:
        require(
            all(k in raw for k in FIELDS),
            "raw bar missing OHLC fields",
            code="INVALID_OHLC",
        )
        bar = {"timestamp": ts, **{k: raw[k] for k in FIELDS}}

    vol = raw.get("volume")
    if vol is None and "ticks" in raw:
        vol = raw.get("ticks")
    if vol is not None:
        bar["volume"] = int(vol)
    return bar


def ingest_feed(
    cfg: dict[str, Any], base_dir: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a normalized check/update request JSON directly from raw feed dump files."""
    asof_ms = parse_asof(cfg["asof"])
    fast = bool(cfg.get("fast_window", False))
    require(
        not fast or not cfg.get("reconnected"),
        "reconnect requires full refresh",
        code="REBUILD_REQUIRED",
    )
    baseline: dict[str, Any] | None = None
    if cfg.get("baseline_file"):
        base_path = _resolve_path(cfg["baseline_file"], base_dir)
        baseline = json.loads(base_path.read_text(encoding="utf-8"))

    if baseline is not None:
        feed = cfg.get("feed", baseline["feed"])
        symbol = cfg.get("symbol", baseline["symbol"])
        digits = cfg.get("digits", baseline["digits"])
        price_format = cfg.get(
            "price_format", baseline.get("price_format", "ctrader_int")
        )
        provisional = cfg.get("provisional", baseline.get("provisional", False))
        session = baseline["session"]
        breaks = baseline["breaks"]
        since = baseline["since"]
        comparison_sessions = baseline.get("comparison_sessions", [])
        rules = baseline["rules"]
        blackout_windows = baseline.get("blackout_windows")
        profile_step = cfg.get("profile_step", baseline.get("profile_step"))
        timezone_name = cfg.get("timezone", baseline.get("timezone"))
        starts = fetch_from(baseline, fast=fast)
        mode = "update"
    else:
        feed = cfg["feed"]
        symbol = cfg["symbol"]
        digits = cfg["digits"]
        price_format = cfg.get("price_format", "ctrader_int")
        provisional = bool(cfg.get("provisional", False))
        require(
            price_format in PRICE_FORMATS,
            "invalid price_format",
            code="INVALID_PRICE_FORMAT",
        )

        if cfg.get("schedule_file"):
            sched_cfg = json.loads(
                _resolve_path(cfg["schedule_file"], base_dir).read_text(
                    encoding="utf-8"
                )
            )
        elif cfg.get("schedule_config"):
            sched_cfg = dict(cfg["schedule_config"])
        else:
            sched_cfg = {"preset": "ic_markets_xauusd"}
        sched_cfg["asof"] = asof_ms
        sched = build_schedule(sched_cfg)
        session = sched["session"]
        breaks = sched["breaks"]
        since = cfg.get("since", sched["since"])
        comparison_sessions = cfg.get(
            "comparison_sessions", sched["comparison_sessions"]
        )
        if cfg.get("rules_file"):
            rules = json.loads(
                _resolve_path(cfg["rules_file"], base_dir).read_text(encoding="utf-8")
            )
        else:
            rules = cfg.get("rules", [])
        blackout_windows = cfg.get("blackout_windows")
        profile_step = cfg.get("profile_step")
        timezone_name = cfg.get("timezone")
        starts = since
        mode = "check"

    identity = {
        k: cfg.get(k, (baseline or {}).get(k)) for k in ("symbol_id", "broker_verified")
    }
    if baseline is not None:
        for k, value in {
            **identity,
            "feed": feed,
            "symbol": symbol,
            "digits": digits,
        }.items():
            require(
                value == baseline.get(k),
                f"{k} changed: rebuild",
                code="REBUILD_REQUIRED",
            )
    bars_files = cfg["bars_files"]
    require(
        isinstance(bars_files, dict) and set(bars_files) == set(PERIOD),
        "bars_files must supply H_1, M_15 and M_5 paths",
        code="INVALID_INGEST",
    )

    merged_bars: dict[str, list[dict[str, Any]]] = {}
    for p, step in PERIOD.items():
        paths_spec = bars_files[p]
        file_list = [paths_spec] if isinstance(paths_spec, str) else list(paths_spec)
        require(file_list, f"empty file list for {p}", code="INVALID_INGEST")
        by_ts: dict[int, dict[str, Any]] = {}
        for f_str in file_list:
            raw_payload = json.loads(
                _resolve_path(f_str, base_dir).read_text(encoding="utf-8")
            )
            if isinstance(raw_payload, dict):
                for obj in (
                    raw_payload,
                    raw_payload.get("result"),
                    raw_payload.get("data"),
                ):
                    if isinstance(obj, dict):
                        check_identity(
                            obj,
                            symbol,
                            identity["symbol_id"],
                            feed,
                            digits,
                            "INVALID_INSTRUMENT",
                        )
            for raw_item in _extract_bar_list(raw_payload):
                if isinstance(raw_item, dict):
                    check_identity(
                        raw_item,
                        symbol,
                        identity["symbol_id"],
                        feed,
                        digits,
                        "INVALID_INSTRUMENT",
                    )
                norm = _normalize_raw_bar(raw_item, price_format)
                t = norm["timestamp"]
                if t < starts[p] or t + step > asof_ms:
                    continue
                if t in by_ts:
                    require(
                        by_ts[t] == norm,
                        f"conflicting duplicate bar in {p} at {t}",
                        code="CONFLICTING_DUPLICATE",
                        period=p,
                        timestamp=t,
                    )
                by_ts[t] = norm
        merged_bars[p] = [by_ts[t] for t in sorted(by_ts)]

    req_out: dict[str, Any] = {
        "instrument": "XAUUSD",
        "feed": feed,
        "symbol": symbol,
        "digits": digits,
        "price_format": price_format,
        "provisional": provisional,
        "asof": asof_ms,
        "session": session,
        "breaks": breaks,
        "since": since,
        "comparison_sessions": comparison_sessions,
        "rules": rules,
        "bars": merged_bars,
    }
    req_out.update({k: v for k, v in identity.items() if v is not None})
    if cfg.get("reconnected"):
        req_out["reconnected"] = True
    if fast and baseline is not None:
        req_out["fast_window"] = True
    if blackout_windows is not None:
        req_out["blackout_windows"] = blackout_windows
    if profile_step is not None:
        req_out["profile_step"] = profile_step
    if timezone_name is not None:
        req_out["timezone"] = timezone_name

    quote_summary: dict[str, Any] | None = None
    raw_quote = cfg.get("quote")
    if raw_quote is None and cfg.get("quote_file"):
        raw_quote = json.loads(
            _resolve_path(cfg["quote_file"], base_dir).read_text(encoding="utf-8")
        )
    open_now = not any(a <= asof_ms < b for a, b in breaks)
    if raw_quote is not None:
        raw_quote = _extract_quote_dict(
            raw_quote, symbol, identity["symbol_id"], feed, digits
        )
        req_out["quote"] = raw_quote
        quote_summary = normalize_quote(
            raw_quote, digits, price_format, asof_ms, market_open=open_now
        )

    meta: dict[str, Any] = {
        "status": "ok",
        "target_mode": mode,
        "feed": feed,
        "symbol": symbol,
        "asof": asof_ms,
        "market_open": open_now,
        "fast_window": bool(fast and baseline is not None),
        "bar_counts": {p: len(rows) for p, rows in merged_bars.items()},
    }
    if quote_summary is not None:
        meta["quote"] = quote_summary
    return req_out, meta
