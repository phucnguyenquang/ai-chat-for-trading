# Running the XAUUSD candle helper

The Python 3.10+ CLI (`scripts/xauusd.py`, backed by the typed `scripts/xauusd_lib/` package) reads JSON files and emits compact JSON to `stdout` (with structured error JSON on `stderr`). Use a private temporary directory per review chain. Pipe raw MCP payloads through `ingest` directly to disk and return only compact helper `stdout` to the model.

## Input

Supply the following fields on `check` and `update` (or generate them automatically via `ingest`). Run `python3 scripts/xauusd.py schema --target <check|update|snapshot|schedule|ingest|register|size>` to inspect the full JSON Schema.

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

Each active rule has a unique `id`, optional `setup_type` for grouping, activation instant `after`, optional `expires_at`, optional rule-level `blackout_windows`, ordered `steps` (`within_bars` and `allow_same_bar` apply to steps after step 1), and a global `invalid` predicate. Each step may also attach a stage-specific `invalid` predicate.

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
- **`window --fast` / `update --fast`**: Reuses verified 20-session comparison `M15` bars stored in `baseline.json`, re-fetching only `min(prior_session_open, last_15_M15_bars)` (>90% fewer `M15` bars per update) with equivalent results when cached history is unchanged. `update` automatically emits `zone_tolerance` and `zones` whenever zones change relative to `baseline` (0 extra tokens on quiet updates).
- **`zones`**: Uses symmetric complete-linkage clustering (`diameter <= 2 * tolerance`), full `H1` history, timeframe weights, and `PDH`/`PDL`/`PDC`/session boundary anchors (including isolated multi-timeframe opening-bar extremes), emitting `role`, `state`, `score`, `touches`, `periods` and `anchors`.
- **`journal` & `ledger`**: Separates technical `triggered` status from `fill_status` (`filled`, `unfilled`, or `unknown`), applies Bid/Ask `spread` to Ask-side fills/stops/TPs, evaluates partial-TP `weights` and `breakeven_after_tp`, and upserts session results into `reports/journal.jsonl` for expectancy analytics (`ledger --action stats`).
- **Structured errors**: Validation or coverage failures exit non-zero and emit machine-readable JSON on `stderr` (`error_code`, `message`, and `details` such as exact `missing_opens` or `BACKDATED_RULE`).

## Version 2 snapshots

Use `check --save` or `update --save` to produce a canonical snapshot. Snapshots carry `kind: xauusd_snapshot` and `version: 2`. Prices in their bars are always scaled integers. The original `price_format` describes future raw input. Snapshot validation checks ordered, unique and complete candles at the cutoff, prices, sessions and rule history. Raw requests can contain forming bars and are rejected by snapshot commands. Files are staged and synced before publication. Publication fails rather than exposing a partial destination when atomic hard links are unavailable.

### Price identity and history

After independently verifying broker, exact symbol and digits, set `broker_verified` to true and provide the numeric `symbol_id` for ID-only rows. This flag records the caller’s verification. The offline helper cannot authenticate a provider. Bind unlabeled responses only to a verified request. Conflicting names, IDs, feeds and precision fail validation. ISO times require an explicit offset or Z. Reconnects require a full window with `reconnected: true`. Start a new chain for a changed connection identity.

`spread_ok` tests the cap. `quote_ok` additionally requires verified non-provisional broker evidence, an open market and age from 0 through 60,000 ms. Other freshness states are `unknown`, `future`, `closed` and `stale`. A missing quote does not inherit the last price. Saved fresh observations carry both quote timestamp and decision time in `spread_history`. New global blackouts take effect after the registration cutoff. Submit the intended future calendar when replacing windows.

### Zones and execution

Scoring version 2 groups overlapping observations starting with the finest bar. `touches` counts raw observations. `reactions` counts independent bars. Each reaction has weight 1, 2 or 3 for M5, M15 or H1. Add the weight of each additional corroborating timeframe once and three points per distinct anchor. `reaction_size` measures the last reaction from its extreme to its close. `latest_open` dates it. A flip requires opposite sides with an intervening M5 close beyond the zone and a retest close on that side. Warnings use every qualifying zone strictly inside the reference-entry to TP1 path. Zones containing either endpoint are excluded. An empty warnings object on update clears prior warnings.

- A final trigger inside an inclusive blackout is blocked. An unfilled order can be cancelled by structural invalidation, an upcoming blackout, rollover, spread above the cap or `entry_deadline` in UTC milliseconds. Trigger expiry uses `expires_at`. A known opening fill precedes a later boundary. An intrabar fill crossing an uncertain cancellation boundary has unknown fill status. Existing positions continue to receive protective exits.
- Long entry uses Ask. Short exits use Ask. The model uses configured spread throughout, with an explicitly labeled OHLC simulation when spread is absent. A fresh matching observation available at a known fill time can corroborate entry spread. Later quotes cannot verify earlier entries. `observed_at_entry` still leaves exit costs modeled. Limit and stop orders use the eligible zone boundary or opening price. Trigger-close uses the completed candle. Intrabar fills are dated at M5 close resolution.
- Without weights, TP1 through the penultimate TP are milestones. The final TP closes all remaining exposure. Explicit weights must sum to one. Read `terminal`, `exit_reason`, `remaining_weight` and `stopped_at` alongside `outcome`. The default `breakeven_timing` is `next_bar`. With `immediate`, a proven reversal after the specified target closes the remainder at entry. A gap through an active stop uses the adverse opening price. Targets use their planned prices. When OHLC cannot resolve the sequence the journal reports `ambiguous_bar` without realized R.
- Gross R uses modeled execution-to-stop distance. Net R includes additional supplied commission and slippage once. Planning R uses the reference entry and cost budget. Excursions cover the holding interval. Uncertain values use `mfe_R_bounds` or `mae_R_bounds` and are excluded from exact means.

### Legacy import and ledger migration

~~~sh
python3 scripts/xauusd.py import-legacy old-snapshot.json --save imported.json
python3 scripts/xauusd.py ledger --action migrate --ledger reports/journal.jsonl --snapshot imported.json
python3 scripts/xauusd.py ledger --action migrate --ledger reports/journal.jsonl --snapshot imported.json --out reports/journal-v2.jsonl
python3 scripts/xauusd.py ledger --action stats --ledger reports/journal-v2.jsonl
~~~

Preview without `--out`. Repeat `--snapshot` for additional sessions or omit it to retain all original results as legacy. Check changes, exclusions and counts before publishing. Migration rejects duplicate keys, ambiguous matches, older cutoffs and existing destinations. Matched rows retain `legacy_source`. The original stays untouched. Use the same explicit `--ledger` path for subsequent recording and statistics. Roll back by selecting the original file with its matching reader. The CLI default remains `reports/journal.jsonl`.

Each rule definition has a revision digest. Replacement retires earlier definitions and preserves filled positions. Candle corrections regrade the same revision. Prior grades stay in `history`. Older writes are ignored. For conflicting equal-cutoff evidence, verify the previous digest before explicitly linking the correction with `ledger SNAPSHOT --corrects DIGEST`. SQLite serializes ledger writers. Keep all ledger versions private.

### Reading performance

Read each source and model separately. Gross wins require a positive realized result. Trigger rate uses eligible setups, fill rate uses triggers and win rate uses resolved grades. Each expectancy reports its own sample count. Legacy precision is historical. Version 2 aggregates high-precision decimal R before rounding. Empty denominators omit rates. Gross win uncertainty uses a 95% Wilson interval with z = 1.96, a descriptive approximation that assumes independent observations. Profit factor divides gains by absolute losses and is null without losses. Drawdown starts at zero and measures peak-to-trough cumulative realized R. A nonnegative result ends a losing streak. Ordering uses exit time, then setup ID and revision for ties. Missing exit times are excluded from chronological measures. Review sample counts and cancellation, ambiguity and spread evidence breakdowns before comparing results.
