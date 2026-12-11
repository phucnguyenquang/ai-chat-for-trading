# XAUUSD intraday reviews

Use this project in Codex (or any MCP-capable coding agent) to review spot gold against the US dollar. A full review connects current broker prices and completed candles with support, resistance, killzone structure, conditional setups and the economic calendar. All trading decisions remain with the user.

## Chat commands

| Request | Result |
|---|---|
| `check vn` or `check en` | Full intraday review in Vietnamese or English with current prices, levels, event risk, setup conditions and invalidation. |
| `update vn` or `update en` | Same-session follow-up with a fresh quote, changed levels or setup states, and the next relevant trigger or event. |
| `check` or `update` | Uses the current language preference. Both default to XAUUSD. |

Start with `check`, then use `update` in the same conversation. If a baseline is unavailable, the feed changes, or the next trading session begins, rebuild the full review. Prices come from remote cTrader first, local cTrader second, and a labeled provisional TradingView feed if neither broker connection supplies usable data.

## What the candle helper adds

The typed Python engine (`scripts/xauusd.py` backed by `scripts/xauusd_lib/`) provides:

- **Context & Intraday Microstructure**: `H1 EMA(20)` trend & slope, session `M5` tick-weighted VWAP plus **NY-anchored `M5` VWAP**, **Asia / London / NY killzone ranges** & rollover spread-risk flags, `M15` relative tick volume and **20-session time-of-day `M15_TR14_regime`** (`compressed` / `normal` / `expanded`), and a prior-session `M5` time-price profile (with `$1.00` default or `"auto"` volatility-scaled buckets).
- **Symmetric HTF-Weighted Zones**: Complete-linkage pivot clustering (`zones`) scaled to `M15` volatility across full `H1` + two-session `M15`/`M5`, seeded with `PDH`/`PDL`/`PDC` and current-session extremes, scored by timeframe weight and classified by `role` (`resistance`/`support`/`in_zone`) and `state` (`fresh`/`multi_test`/`flipped`/`testing`).
- **Expressive Price-Action Rules & Macro Gates**: Conjunction/disjunction (`all`/`any`), multi-bar retest windows (`within_bars` + `allow_same_bar`), candle-anatomy & previous-bar predicates (`upper_wick_ratio`, `lower_wick_ratio`, `body_ratio`, `prev_high`, `prev_low`, etc.), stage-specific invalidation, `expires_at`, live `quote` / `max_spread` checks, and `blackout_windows` (`blocked_by_news`).
- **Fast Windowing, Direct Feed Ingest & Realistic Journal/Ledger**: `ingest` transforms raw cTrader delta/OHLC dumps and spot quotes directly to disk without leaking raw candles to LLM context; `window --fast` cuts `M15` update fetches by >90%; `journal` verifies actual entry fills (`filled` vs. `unfilled`), Bid/Ask spread on SL/TP, partial-TP `weights` and `breakeven_after_tp`; `ledger` persists graded sessions to `reports/journal.jsonl` and computes longitudinal expectancy.

## Running the project

For a live review, open this directory with the relevant price connectors and external news access. Python 3.10+ (stdlib only) runs the local candle helper and offline test suite.

- [Review workflow and output requirements](AGENTS.md)
- [Candle helper inputs, commands and snapshot handling](docs/candle-helper.md)
- [Replay tests, property-based fuzzing, token usage and reproduction commands](docs/validation.md)
