# XAUUSD intraday reviews

Use this project in Codex (or any MCP-capable coding agent) to review spot gold against the US dollar. A full review connects current broker prices and completed candles with support, resistance, killzone structure, conditional setups and the economic calendar. All trading decisions remain with the user.

## Chat commands

| Request | Result |
|---|---|
| `check [vn\|en]` | Full seven-section intraday review in Vietnamese or English with fresh prices, killzone/regime context, levels, event blackouts and registered setups. |
| `update [vn\|en]` | Same-session delta follow-up with a fresh quote (`spread_ok`), changed zones or setup states, and the next trigger or macro event. |
| `journal [vn\|en]` | Objective post-trigger `M5` setup grading (entry fill check, Bid/Ask spread SL/TP, partial TPs/breakeven, MFE/MAE, realized gross/net `R`) recorded idempotently to `reports/journal.jsonl`. |
| `stats [vn\|en]` | Longitudinal performance summary from `reports/journal.jsonl` (trigger/fill/win rates and net expectancy by direction, killzone and `H1` alignment). |
| `size <risk> [vn\|en]` | Opt-in lot-step position sizing when explicit risk (`$ amount` or `balance + %`) and verified broker contract specs are provided. |

Start with `check`, then use `update` in the same conversation and `journal` at session review. If a baseline is unavailable, the feed changes, or the next trading session begins, rebuild with `check`. Prices come from remote cTrader first, local cTrader second, and a labeled provisional TradingView feed if neither broker connection supplies usable data.

## What the candle helper adds

The typed Python engine ([scripts/xauusd.py](scripts/xauusd.py) backed by `scripts/xauusd_lib/`) provides:

- **Context, Killzones & Closed-Market Detection**: `H1 EMA(20)` trend & slope, session `M5` tick-weighted VWAP plus **NY-anchored `M5` VWAP**, **Asia / London / NY killzone ranges**, `rollover_risk` & `market_open` flags, `M15` relative tick volume, **20-session time-of-day `M15_TR14_regime`** (`compressed` / `normal` / `expanded`), prior-session close (`PDC`), and a prior-session `M5` time-price profile (`$1.00` default or `"auto"` volatility-scaled buckets).
- **Symmetric HTF-Weighted Zones & Plan Warnings**: Complete-linkage pivot clustering (`zones`) scaled to `M15` volatility across full `H1` + two-session `M15`/`M5`, promoting isolated or clustered `PDH`/`PDL`/`PDC` and current-session extremes, scored by timeframe weight (`role`, `state`, `score`, `anchors`), plus automatic `plan_warnings.intervening_zones` when an opposing zone blocks `TP1`.
- **Two-Pass Rule Registration, Expressive Predicates & Macro Gates**: `register` attaches setup rules and `blackout_windows` to a verified snapshot with code-enforced anti-backdating (`after >= asof`); rules support `all`/`any`, `within_bars` + `allow_same_bar`, candle anatomy (`upper_wick_ratio`, `lower_wick_ratio`, `body_ratio`, `body`, `range`), `prev_*` fields, stage-specific invalidation, `expires_at`, live `quote` staleness/`max_spread` checks, and `blocked_by_news` events.
- **Fast Windowing, Direct Feed Ingest & Bid/Ask Journal/Ledger**: `ingest` normalizes cTrader delta trendbars, integer/decimal OHLC dicts, `[ts,O,H,L,C,V]` arrays, and spot quotes (catching per-symbol `QUOTE_ERROR`) directly to disk without leaking raw candles to LLM context; `window --fast` cuts `M15` update fetches by >90%; `journal` and `ledger` model fills from completed candles, Bid/Ask spread exits, partial-TP `weights`, `breakeven_after_tp`, and longitudinal expectancy.

Journal results distinguish planned entry from modeled execution. Statistics count a win only when the trade has a known realized result. Each expectancy includes its sample count. A fresh, symbol-matched quote within the plan spread limit is required for an actionable broker review.

## Version 2 upgrade

Use a fresh `check` to start a new chain. Set `broker_verified: true` only after verifying the connection, symbol and precision. Pass the broker's numeric `symbol_id` for ID-only data. Without verified metadata a quote cannot pass the actionability gate.

The engine now validates completed-candle snapshots at each replay boundary. Registration checks every qualifying zone before limiting the displayed list. The journal separates technical signals from modeled fills, reports uncertain excursions as bounds and preserves changed setup definitions. Immediate breakeven is opt-in. Existing rules use the next M5 candle.

The [upgrade and replay guide](docs/candle-helper.md#version-2-snapshots) covers old snapshots, immutable revisions, migration previews, rollback and statistics. Legacy records remain readable. Avoid pooling estimates across feeds, model versions or evidence classes. All grades are simulations, including cases with a recorded entry spread.

## Running the project

Open this directory with the relevant price connectors and external news access. Python 3.10+ (stdlib only) runs the local candle helper and offline test suite.

- [Review workflow and output requirements](AGENTS.md)
- [Candle helper inputs, commands and snapshot handling](docs/candle-helper.md)
- [Replay tests, property-based fuzzing, static typing, token usage and reproduction commands](docs/validation.md)
