# XAUUSD intraday reviews

Use this project in Codex to review spot gold against the US dollar. A full review connects current broker prices and completed candles with support, resistance, conditional setups and the economic calendar. All trading decisions remain with the user.

## Chat commands

| Request | Result |
|---|---|
| `check vn` or `check en` | Full intraday review in Vietnamese or English with current prices, levels, event risk, setup conditions and invalidation. |
| `update vn` or `update en` | Same-session follow-up with a fresh quote, changed levels or setup states, and the next relevant trigger or event. |
| `check` or `update` | Uses the current language preference. Both default to XAUUSD. |

Start with `check`, then use `update` in the same conversation. If a baseline is unavailable, the feed changes, or the next trading session begins, Codex rebuilds the full review. Prices come from remote cTrader first, local cTrader second, and a labeled provisional TradingView feed if neither broker connection supplies usable data.

## What the candle helper adds

The review uses H1 EMA(20) for trend direction, an M5 tick-weighted VWAP estimate for price location within the session, M15 relative tick volume for activity against 20 comparable sessions, a prior-session M5 time-price profile for frequently visited price bands, and automated pivot-zone clustering (`zones`) scaled to M15 volatility. Setup confirmation supports multi-step rules with stage-specific invalidation, time expiry (`expires_at`), OHLC field-to-field predicates, and optional execution-cost net-R accounting.

The CLI also includes a DST- and holiday-aware `schedule` builder, multi-feed normalization (`ctrader_int` and `decimal` with `provisional` tagging), an opt-in `size` calculator, and a `journal` mode for objective end-of-day setup grading. On a same-session update, the helper rechecks candles used for session highs and lows, the 14-range M15 volatility measure, indicators and setup events. A broker correction can revise an earlier level or retract a trigger. The review reports material changes and checks the current quote and event risk separately.

## Running the project

For a live review, open this directory in Codex with the relevant price connectors and external news access. Python 3.10+ runs the local candle helper. The helper reads prepared market data and can also run entirely offline against the included historical fixture.

- [Review workflow and output requirements](AGENTS.md)
- [Candle helper inputs, commands and snapshot handling](docs/candle-helper.md)
- [Replay tests, measured token usage and reproduction commands](docs/validation.md)
