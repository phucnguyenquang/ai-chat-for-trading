"""DST- and holiday-aware trading schedule and intraday XAUUSD killzones."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .constants import PERIOD, SCHEDULE_PRESETS
from .errors import require


def parse_hm(hm: str) -> time:
    parts = hm.split(":")
    require(len(parts) == 2, f"invalid time format: {hm}", code="INVALID_SCHEDULE")
    h, m = int(parts[0]), int(parts[1])
    require(
        0 <= h <= 23 and 0 <= m <= 59 and m % 5 == 0,
        f"unaligned time: {hm}",
        code="INVALID_SCHEDULE",
    )
    return time(h, m)


def to_utc_ms(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def parse_asof(value: Any) -> int:
    if type(value) is int:
        return value
    require(
        isinstance(value, str),
        "asof must be UTC ms integer or ISO-8601 string",
        code="INVALID_ASOF",
    )
    dt = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    require(
        dt.tzinfo is not None,
        "ISO-8601 asof must include timezone offset",
        code="INVALID_ASOF",
    )
    return to_utc_ms(dt)


def compute_ny_killzones(session_open_ms: int, session_end_ms: int) -> dict[str, list[int]] | None:
    """Compute DST-accurate Asia, London, and NY killzone bounds for an NY 18:00 session."""
    ny_tz = ZoneInfo("America/New_York")
    open_local = datetime.fromtimestamp(session_open_ms / 1000, tz=timezone.utc).astimezone(ny_tz)
    # Standard XAUUSD trading day opens at 18:00 America/New_York (or holiday override on same cycle).
    if open_local.hour < 12:
        return None
    trade_date = (open_local + timedelta(days=1)).date()
    t_02 = to_utc_ms(datetime.combine(trade_date, time(2, 0), tzinfo=ny_tz))
    t_08 = to_utc_ms(datetime.combine(trade_date, time(8, 0), tzinfo=ny_tz))
    t_17 = to_utc_ms(datetime.combine(trade_date, time(17, 0), tzinfo=ny_tz))
    close_ms = min(session_end_ms, t_17)
    zones: dict[str, list[int]] = {}
    if session_open_ms < min(t_02, close_ms):
        zones["asia"] = [session_open_ms, min(t_02, close_ms)]
    if t_02 < min(t_08, close_ms):
        zones["london"] = [max(session_open_ms, t_02), min(t_08, close_ms)]
    if t_08 < close_ms:
        zones["ny"] = [max(session_open_ms, t_08), close_ms]
    return zones or None


def classify_killzone(ts_ms: int, session_open_ms: int, session_end_ms: int) -> str | None:
    zones = compute_ny_killzones(session_open_ms, session_end_ms)
    if not zones:
        return None
    for name, (start, end) in zones.items():
        if start <= ts_ms < end:
            return name
    return "rollover"


def build_schedule(req: dict[str, Any]) -> dict[str, Any]:
    if "preset" in req and req["preset"] is not None:
        require(
            req["preset"] in SCHEDULE_PRESETS,
            f"unknown preset: {req['preset']}",
            code="INVALID_SCHEDULE",
        )
        cfg = {**SCHEDULE_PRESETS[req["preset"]], **req}
    else:
        cfg = req
    tz = ZoneInfo(cfg["timezone"])
    default_open = parse_hm(cfg["open_hm"])
    default_close = parse_hm(cfg["close_hm"])
    asof_ms = parse_asof(cfg["asof"])
    comp_count = cfg.get("comparison_count", 20)
    require(
        type(comp_count) is int and 0 <= comp_count <= 20,
        "comparison_count must be between 0 and 20",
        code="INVALID_SCHEDULE",
    )
    holidays: dict[date, dict[str, Any]] = {}
    for item in cfg.get("holidays", []):
        d = date.fromisoformat(item["date"])
        holidays[d] = item

    def trade_interval(trade_date: date) -> tuple[tuple[int, int] | None, bool]:
        if trade_date.weekday() >= 5:
            return None, False
        hol = holidays.get(trade_date, {})
        if hol.get("closed"):
            return None, False
        o_t = parse_hm(hol["open_hm"]) if hol.get("open_hm") else default_open
        c_t = parse_hm(hol["close_hm"]) if hol.get("close_hm") else default_close
        open_date = trade_date - timedelta(days=1) if o_t >= c_t else trade_date
        open_dt = datetime.combine(open_date, o_t, tzinfo=tz)
        close_dt = datetime.combine(trade_date, c_t, tzinfo=tz)
        open_ms, close_ms = to_utc_ms(open_dt), to_utc_ms(close_dt)
        require(
            open_ms < close_ms,
            f"invalid session bounds for {trade_date}",
            code="INVALID_SCHEDULE",
        )
        eligible = not hol.get("exclude_comparison", False)
        return (open_ms, close_ms), eligible

    asof_local = datetime.fromtimestamp(asof_ms / 1000, tz=timezone.utc).astimezone(tz)
    anchor = asof_local.date()
    sessions: list[tuple[date, int, int, bool]] = []
    for offset in range(-65, 11):
        d = anchor + timedelta(days=offset)
        interval, eligible = trade_interval(d)
        if interval is not None:
            sessions.append((d, interval[0], interval[1], eligible))
    current_idx: int | None = None
    for i in range(len(sessions) - 1):
        if sessions[i][1] <= asof_ms < sessions[i + 1][1]:
            current_idx = i
            break
    require(
        current_idx is not None and current_idx >= 1,
        "unable to locate current and prior sessions around asof",
        code="OUTSIDE_SESSION",
    )
    assert current_idx is not None
    prior_open = sessions[current_idx - 1][1]
    current_open = sessions[current_idx][1]
    current_close = sessions[current_idx][2]
    next_open = sessions[current_idx + 1][1]

    comparison: list[list[int]] = []
    for i in range(current_idx - 1, -1, -1):
        if len(comparison) == comp_count:
            break
        _, o_ms, c_ms, eligible = sessions[i]
        if eligible:
            comparison.append([o_ms, c_ms])
    comparison.reverse()
    earliest_open = comparison[0][0] if comparison else prior_open

    # Request extra H1 bars when possible for multi-day swing zone visibility & >=20 EMA closes.
    h1_start = min(prior_open, sessions[max(0, current_idx - 3)][1])
    h1_start = h1_start // PERIOD["H_1"] * PERIOD["H_1"]
    m15_start = min(prior_open, earliest_open) // PERIOD["M_15"] * PERIOD["M_15"]
    if comparison:
        # Walk verified trading intervals so weekends and holidays cost no warm-up bars.
        remaining = 14
        for _, start, end, _ in reversed(sessions):
            if end > earliest_open:
                continue
            step = PERIOD["M_15"]
            aligned_end = end // step * step
            count = min(remaining, (aligned_end - ((start + step - 1) // step * step)) // step)
            if count > 0:
                m15_start = min(m15_start, aligned_end - count * step)
                remaining -= count
            if not remaining:
                break
    m5_start = prior_open
    cover_from = min(h1_start, m15_start, m5_start)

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
    breaks: list[list[int]] = []
    for i in range(len(relevant) - 1):
        gap_start, gap_end = relevant[i][1], relevant[i + 1][0]
        if gap_start < gap_end:
            breaks.append([gap_start, gap_end])
    if relevant and relevant[-1][1] < next_open:
        breaks.append([relevant[-1][1], next_open])

    is_open = not any(a <= asof_ms < b for a, b in breaks)
    out: dict[str, Any] = {
        "timezone": cfg["timezone"],
        "asof": asof_ms,
        "market_open": is_open,
        "current_session_close": current_close,
        "session": [prior_open, current_open, next_open],
        "breaks": breaks,
        "comparison_sessions": comparison,
        "since": {"H_1": h1_start, "M_15": m15_start, "M_5": m5_start},
    }
    if cfg["timezone"] == "America/New_York":
        kz = compute_ny_killzones(current_open, current_close)
        if kz:
            out["killzones"] = kz
            out["rollover_window"] = [
                current_close - 3 * PERIOD["M_5"],
                next_open + 3 * PERIOD["M_5"],
            ]
    return out
