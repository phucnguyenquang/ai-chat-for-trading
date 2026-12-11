# Running the XAUUSD candle helper

The Python 3.10+ CLI (`scripts/xauusd.py`, backed by the typed `scripts/xauusd_lib/` package) reads JSON files and emits compact JSON to `stdout` (with structured error JSON on `stderr`). Use a private temporary directory per review chain. Pipe raw MCP payloads through `ingest` directly to disk and return only compact helper `stdout` to the model.

## Input

Supply the following fields on `check` and `update` (or generate them automatically via `ingest`). Run `python3 scripts/xauusd.py schema --target <check|schedule|ingest|register|size>` to inspect the full JSON Schema.

| Field | Contract |
|---|---|
| `instrument`, `feed`, `symbol`, `digits` | Canonical instrument `XAUUSD`, verified broker/connection label, exact mapped symbol and broker decimal precision (`0–5`). |
| `price_format`, `provisional` | Optional. `price_format` defaults to `"ctrader_int"` (`1/100000` integers); pass `"decimal"` for decimal fallback feeds. `provisional` defaults to `false`. Keep both fixed across an update chain. |
| `asof` | Review cutoff in UTC epoch milliseconds. When `asof` falls inside `breaks`, output flags `market_open: false` and `killzones.active: "closed"`. |
| `session` | Three M5-aligned UTC ms instants: `[prior_session_start, current_session_start, next_session_start]`. |
| `breaks` | Verified nontrading intervals `[start_ms, end_ms)` covering the requested history, including weekends. |
| `since` | Per-timeframe **inclusive** start of full baseline history (`H_1`, `M_15`, `M_5`). Keep fixed throughout a chain. |
| `bars` | Object with keys `H_1`, `M_15`, `M_5`. Each contains OHLC trendbars with `timestamp` (bar open) and `open`, `high`, `low`, `close` (plus optional nonnegative integer `volume` on `M_15`/`M_5`). Forming bars are discarded. |
| `comparison_sessions` | Optional ordered list of up to 20 nonoverlapping historical session intervals `[open_ms, close_ms)` for relative volume and volatility regime. |
| `quote` | Optional fresh quote `{"bid": ..., "ask": ..., "timestamp": ...}` normalized alongside the review, flagging `QUOTE_ERROR` on broker errors, `stale: true` when `age_ms > 60000` during open market hours, and `spread_ok` against `plan.max_spread`. |
| `blackout_windows` | Optional list of macro blackout windows `[{"start": ms, "end": ms, "label": "US CPI"}]`. Final trigger closes inside an active window emit `blocked_by_news`. |
| `profile_step` | Optional prior-session profile band step: defaults to `"1.00"` (`$1` bands); pass `"auto"` to scale (`$0.50` / `$1.00` / `$2.00` / `$5.00`, floored to 1 tick) to prior-session range, or pass an explicit positive price step. Keep fixed across an update chain. |
| `rules` | Array of explicitly registered setup rules. Use `register` to attach or append new rules (`after >= snapshot.asof`) onto a saved snapshot. |

### Rules and Plans

Each rule has a unique `id`, activation instant `after`, optional `expires_at`, optional rule-level `blackout_windows`, ordered `steps` (`within_bars` and `allow_same_bar` apply to steps after step 1), and a global `invalid` predicate. Each step may also attach a stage-specific `invalid` predicate.

Predicates specify `period` (`H_1`, `M_15`, `M_5`) and `all` and/or `any` lists of `[field, op, value]` triples (`op` in `<`, `<=`, `>`, `>=`, `==`). Supported fields:
- Raw OHLC: `open`, `high`, `low`, `close`
- Previous completed bar of the same timeframe: `prev_open`, `prev_high`, `prev_low`, `prev_close`
- Candle anatomy (in price units): `body`, `range`, `upper_wick`, `lower_wick`
- Candle ratios in `[0, 1]`: `upper_wick_ratio`, `lower_wick_ratio`, `body_ratio`

Optional `plan` fields:
- Required: `direction` (`"long"` / `"short"`), `entry`, `stop`, `targets` (ordered nearest to farthest).
- Optional execution & risk fields: `entry_zone` (`[low, high]`), `entry_mode` (`"limit"`, `"stop"`, `"trigger_close"`), `costs` (`spread`, `commission`, `slippage`), `weights` (positive target weights summing to `1`), `breakeven_after_tp` (1-based TP index after which protective stop moves to `entry`), and `max_spread`.
- `check` and `register` emit top-level `plan_warnings` (`intervening_zones`) whenever a detected structural zone lies strictly between `entry` and `targets[0]`.

## Indicator context

Both `check` and `update` emit `context` at the cutoff:
- **`H1_EMA20`**: 20-SMA seeded EMA(20) with `value`, `close_position` and `slope`.
- **`session_M5_tick_weighted_VWAP_estimate`**: Session `M5` typical-price VWAP weighted by broker tick counts.
- **`M15_relative_tick_volume`**: Latest current-session `M15` tick count vs. 20-session slot median.
- **`M15_TR14_regime`**: Current 14-bar `M15` True Range mean vs. 20-session slot `TR14` median (`compressed` `< 0.75`, `normal` `0.75–1.35`, `expanded` `> 1.35`).
- **`prior_M5_time_price_profile`**: Prior-session `M5` range-occupancy POC band and 70% Value Area.
- **`killzones`**: For `America/New_York` `18:00` gold sessions, reports `market_open`, `active` (`asia`, `london`, `ny`, `rollover`, `closed`), `rollover_risk`, completed killzone `ranges`, and `ny_M5_VWAP` once NY opens.

## CLI subcommands

~~~sh
python3 scripts/xauusd.py schedule schedule_config.json
python3 scripts/xauusd.py ingest ingest_config.json --out request.json [--fast]
python3 scripts/xauusd.py check request.json --save draft.json
python3 scripts/xauusd.py register draft.json --rules rules.json [--blackouts blackouts.json] --save baseline.json
python3 scripts/xauusd.py window baseline.json [--fast]
python3 scripts/xauusd.py update refresh.json --baseline baseline.json --save next.json [--fast]
python3 scripts/xauusd.py evidence next.json --period M_5 --from-ms START --to-ms END
python3 scripts/xauusd.py zones next.json [--limit 10]
python3 scripts/xauusd.py size size_request.json
python3 scripts/xauusd.py journal next.json
python3 scripts/xauusd.py ledger next.json [--ledger reports/journal.jsonl]
python3 scripts/xauusd.py ledger --action stats [--ledger reports/journal.jsonl]
python3 scripts/xauusd.py schema [--target check]
~~~

- **`ingest`**: Normalizes raw cTrader OpenAPI delta trendbars (`low` + `deltaOpen`/`deltaHigh`/`deltaClose` + `utcTimestampInMinutes`), integer/decimal OHLC dicts, or `[ts,O,H,L,C,V?]` arrays across paginated files + raw spot quotes directly into `request.json` without printing raw candles to `stdout`.
- **`register`**: Attaches or appends (`{"append": true, "rules": [...]}`) setup rules and `blackout_windows` onto a verified snapshot (`draft.json` after Pass-1 `check`, or `next.json` mid-session after `update`), enforcing anti-backdating (`rule.after >= snapshot.asof` for newly added/modified rules) and checking `plan_warnings.intervening_zones`.
- **`window --fast` / `update --fast`**: Reuses verified 20-session comparison `M15` bars stored in `baseline.json`, re-fetching only `min(prior_session_open, last_15_M15_bars)` (>90% fewer `M15` bars per update) while producing the exact same snapshot state as a full refresh. `update` automatically emits `zone_tolerance` and `zones` whenever zones change relative to `baseline` (0 extra tokens on quiet updates).
- **`zones`**: Uses symmetric complete-linkage clustering (`diameter <= 2 * tolerance`), full `H1` history, timeframe weights, and `PDH`/`PDL`/`PDC`/session boundary anchors (including isolated multi-timeframe opening-bar extremes), emitting `role`, `state`, `score`, `touches`, `periods` and `anchors`.
- **`journal` & `ledger`**: Separates technical `triggered` status from `fill_status` (`filled` vs. `unfilled` / `unfilled_invalidated`), applies Bid/Ask `spread` to Ask-side fills/stops/TPs, evaluates partial-TP `weights` and `breakeven_after_tp`, and upserts session results into `reports/journal.jsonl` for expectancy analytics (`ledger --action stats`).
- **Structured errors**: Validation or coverage failures exit non-zero and emit machine-readable JSON on `stderr` (`error_code`, `message`, and `details` such as exact `missing_opens` or `BACKDATED_RULE`).

## Execution and replay conventions

- Supply the verified numeric `symbol_id` to ingest remote `prices` rows identified only by ID. Named rows match the exact configured broker symbol. Duplicate or missing matches and per-symbol errors produce `QUOTE_ERROR`.
- Quote `freshness` is `fresh`, `stale`, `unknown` (no timestamp), `future`, or `closed`. `spread_ok` compares the observed spread with the cap. With a quote and a configured cap, `quote_ok` also requires a fresh timestamp during open hours.
- Schedule requests include 14 completed M15 warm-up bars before the oldest comparison open. Full refreshes revalidate these bars. Fast refreshes reuse the baseline comparison history.
- Registration preserves global blackout coverage through the decision cutoff. New or amended coverage takes effect after that cutoff. Include the desired future windows when replacing the calendar.
- The journal stores `reference_entry` and `execution_price`. Trigger-close fills use the completed trigger close, adjusted to Ask for longs. Limit and stop fills use the first eligible zone boundary or a qualifying opening price. Executions outside the stop-to-first-target interval invalidate the modeled entry.
- Realized R uses the modeled entry-to-stop distance. Execution prices incorporate the configured spread. Realized net R also includes known commission and slippage. The planning calculation continues to use the reference entry and the supplied cost budget.
- A target touch can leave part of a trade open. Inspect `terminal`, `remaining_weight`, and `exit_time`. An unresolved fill/exit ordering produces `ambiguous_bar` and no realized R. Intrabar times are recorded at bar-close resolution. Excursions use full evaluated M5 ranges through the terminal bar and can include a fill or exit bar extreme outside the actual holding interval. A newly activated breakeven stop applies from the next M5 bar.
- Ledger writers serialize JSONL updates using a sibling SQLite lock file. Older cutoffs cannot replace newer grades for the same key. H1 alignment uses hourly bars completed by trigger time (activation time for untriggered setups). Each statistics bucket reports sample counts for gross R, net R and excursions. Existing ledger rows retain their historical values until their source snapshots are regraded at an equal or later cutoff.

Direction breakdowns include every ledger setup with a planned direction, including pending and invalidated setups. Regrade older rows from their saved snapshots to restore missing direction fields. A bucket with zero triggers or fills omits rates and expectancy whose denominators are zero.
