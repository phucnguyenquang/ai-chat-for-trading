# Running the XAUUSD candle helper

The Python 3.10+ CLI reads JSON files and emits compact JSON to stdout. Use a private temporary directory per review chain. Pass tool results through the orchestration layer directly to disk and return only stdout to the model. Printing raw tool responses or snapshot JSON into chat defeats the context saving. Keep snapshots available until the conversation no longer needs the baseline.

## Input

Supply the following fields on both commands. The [fixture builder](../tests/test_xauusd.py) constructs requests for both commands.

| Field | Contract |
|---|---|
| instrument, feed, symbol, digits | Canonical instrument XAUUSD, verified broker/connection label, exact mapped symbol and broker decimal precision. |
| price_format, provisional | Optional. `price_format` defaults to `"ctrader_int"` (raw integers in units of 1/100000); pass `"decimal"` for decimal feeds such as local cTrader or TradingView fallbacks. `provisional` defaults to `false`; set `true` for non-broker fallback feeds. Keep both fixed across an update chain. |
| asof | Review cutoff in UTC epoch milliseconds. Every input timestamp uses these units. |
| session | Three absolute instants: previous session start, current session start, next session start. Compute boundaries using the `schedule` subcommand (or the selected session timezone and holiday calendar). Align session boundaries to the five-minute UTC grid. The current session includes its start and excludes the next session’s start. |
| breaks | Verified nontrading intervals as half-open pairs covering the requested history, including weekends. An empty list means continuous trading within that window. If the schedule is unknown or bars straddle breaks on the UTC grid, use the manual workflow. |
| since | Per-timeframe **inclusive** start of full baseline history. Keep it fixed throughout a chain. Supply H1 for both sessions, M15 with at least 15 completed bars, and M5 for the active decisions. |
| bars | Object with keys H_1, M_15, M_5. Each contains OHLC trendbars with `timestamp` (bar open) and `open`, `high`, `low`, `close` formatted according to `price_format`. M_15 and M_5 accept the optional broker tick count in `volume` (a nonnegative integer). Missing or null counts remain unknown. The CLI discards forming bars and stores canonical integers in snapshots. |
| comparison_sessions | Optional ordered list of up to 20 nonoverlapping historical session intervals as UTC millisecond pairs [open, end). Supply the previous 20 comparable sessions, with verified local opens converted using the applicable DST and holiday schedule. Keep these intervals fixed on update. |
| rules | Array of explicitly supported setup conditions, or an empty array. Keep rule definitions stable for an update chain. |

A rule has a unique `id`, activation instant `after`, optional expiry `expires_at` (M5-aligned UTC ms with `after < expires_at <= next_session_start`), ordered `steps`, and a global cancellation/invalidation predicate `invalid`. Each step may also attach an optional stage-specific `invalid` predicate that applies while that step is pending (for example, cancelling a failed retest after a breakout step completes). Each predicate has a `period` and an `all` list of triples such as `["close","<","3654.37"]` or OHLC field-to-field comparisons such as `["close","<","open"]`. Fields are open, high, low and close. Operators are <, <=, >, >=. Numeric thresholds use **display prices**. Predicates in a step apply to the same completed candle. Successive steps require strictly later closes. Use separate steps if the plan permits touching a level on one bar and confirming on a later one. Only bars opening at or after activation are eligible. Invalidation applies even while pending and takes precedence at a simultaneous close. Pending setups that do not trigger by `expires_at` emit an `expired` event once `asof >= expires_at`; already-triggered setups do not expire. Each rule tracks one setup attempt. A trigger records technical confirmation, never an entry fill. Manually evaluate discretionary conditions, entry availability, intrabar sequencing, actual spreads and news.

Optionally attach a `plan` with direction (long/short), reference entry, protective stop and targets ordered from nearest to farthest, plus an optional `costs` object (`spread`, `commission`, `slippage`, each nonnegative per oz at symbol precision). All plan prices must be positive display prices at broker precision, and targets must be a nonempty JSON array. When `costs` is omitted, output gives `risk` and `gross_R` (excluding execution costs); when `costs` is provided, output also includes `cost`, `net_risk` and `net_R`. Set the activation to the actual plan decision time. To register a newly authored setup, run check on the verified full snapshot with the updated rules and save a **new** baseline. Do not backdate a rule to infer a live signal.

## Indicator context

Both commands emit the same `context` object at the same cutoff, including on quiet updates. These fields describe completed candles and do not participate in setup predicates.

- **H1 EMA(20).** Seed the EMA with the mean of the first 20 completed hourly closes in the supplied H1 history. Apply a weight of 2/21 on each later close, carrying the EMA across session boundaries. The latest close position and slope use the unrounded EMA. The first seed has no prior slope. Fewer than 20 closes yields an unavailable reason.
- **Session tick-weighted VWAP estimate.** Starting at the current session open, weight each completed M5 typical price (high + low + close)/3 by its broker tick count. Divide by total ticks and round once to broker precision. Output includes the total ticks and the last included candle’s close time. Missing coverage or counts, no completed session bar, or a zero total yields an unavailable reason. A bar with a known zero count has zero weight.
- **M15 relative tick volume.** For the latest completed M15 bar opening in the current session, divide its count by the median count at the same offset from each comparison session open. The entire matching bar must fit inside its session. Supply M15 history from the earliest comparison open (round down to the candle grid) and verified breaks across that history. The result includes close time, tick count, sample count, median and ratio rounded to two decimals. A missing count, fewer than 20 matching bars or a zero median yields an unavailable reason. Zero is a valid observed count.
- **Prior-session M5 time-price profile.** Supply M5 from the previous session open. Count each completed bar once in every whole-dollar band intersected by its low–high range, using bands such as [3650.00, 3651.00). A high exactly on the upper edge touches the next band. The output gives the busiest band (point of control), its touch count, total touches and the contiguous value area containing at least 70% of touches. Start at the busiest band and expand toward the adjacent band with more touches. Ties favor the lower price for both operations. All output upper edges are exclusive. Inputs are bar ranges, so the profile approximates price occupancy and does not measure executed trade size.
- **Replay and older snapshots.** The window re-reads H1 from the fixed history start and all available M15 and M5 bars across both reviewed sessions for extrema and setup replay. M15 also covers the 15 completed bars needed for 14 true ranges and the supplied comparison sessions. An M5 history start after the session boundary still provides complete opening coverage when every omitted interval is a verified closure. Fetch all required pages. This allows historical corrections to change the context. To extend a short baseline or add comparison sessions, run a fresh check. Older snapshots that omitted counts can still be updated.

## Invocation and outputs

~~~sh
python3 scripts/xauusd.py schedule schedule_config.json
python3 scripts/xauusd.py check request.json --save baseline.json
python3 scripts/xauusd.py window baseline.json
python3 scripts/xauusd.py update refresh.json --baseline baseline.json --save next.json
python3 scripts/xauusd.py evidence next.json --period M_5 --from-ms START --to-ms END
python3 scripts/xauusd.py zones next.json
python3 scripts/xauusd.py size size_request.json
python3 scripts/xauusd.py journal next.json
~~~

- **`schedule`**: Takes a JSON config with `asof` (UTC ms or timezone-aware ISO-8601 string), `preset` (built-in `"ic_markets_xauusd"` using `America/New_York` 18:00–17:00 daily rollover and weekend closure) or explicit `timezone`/`open_hm`/`close_hm`, optional `comparison_count` (0–20, default 20), and optional `holidays` (`[{"date":"YYYY-MM-DD","closed":true}]` or `{"date":"YYYY-MM-DD","close_hm":"13:00","exclude_comparison":true}`). Emits DST-aware `session`, `breaks`, `comparison_sessions` and recommended `since`.
- **`zones`**: Operates on a saved snapshot and returns candidate 3-bar pivot clusters across `H_1`, `M_15` and `M_5` grouped within `tolerance` (`20%` of `M15_TR14_mean`, floored to 1 tick), sorted highest to lowest. Also included directly in `check` stdout as `zone_tolerance` and `zones`.
- **`size`**: Opt-in position sizing helper (use only when explicitly requested by the user with verified contract specs). Takes `digits`, `direction`, `entry`, `stop`, `contract_size`, `lot_step`, `min_lot`, `max_lot`, either `risk_amount` or `balance` + `risk_pct`, and optional `costs`. Floors to `lot_step` and reports `lots`, `actual_risk_amount`, `actual_risk_pct` and `below_min_lot`/`capped_max_lot` flags when triggered.
- **`journal`**: Operates on a saved snapshot and grades each registered rule/plan against completed post-trigger `M_5` bars, emitting `status`, `outcome` (`tp1`, `tp2`, ..., `stop`, `open`, or `ambiguous_bar` when stop and target are both touched inside the same M5 bar), `first_hit_time`, `mfe`/`mfe_R` and `mae`/`mae_R`.

For each refresh, copy the baseline metadata, advance asof, and replace bars with the provider responses requested from the inclusive per-period opens returned by window. Paginate through cutoff if the provider caps bars. Earlier setup-dependent bars are deliberately re-read, including after a reported trigger or invalidation. Use the returned windows even when the cutoff advances by less than one candle. Check, update and window work offline once their respective inputs are available.

Both check and update return indicator readings in `context`. Check also returns confirmed coverage as [first open, last open, count], recent candles as [open time, O, H, L, C], prior/current extrema as [price, timeframe, open time], the simple mean of 14 M15 true ranges, and rule events with close time, timeframe and matching values. Extrema cover completed bars through the cutoff. Add any later provisional high/low separately from a timestamped quote. Evidence selects specific completed bars by open time in [START, END). Use it to substantiate reactions, inspect changes or explore a missing target before publishing a plan.

Update replays rules from activation against refreshed data. It emits added/retracted events, new bar counts, changed extrema and volatility, and timestamps of revised OHLC or M15/M5 tick count. Identical retries yield identical results against the same baseline. Passing the new snapshot forward prevents duplicate reporting. Inspect specific evidence if new bars or a revision could change a previously discussed level. Revisions outside requested windows cannot be detected automatically. If a zone depends on older bars, revalidate that interval separately and rebuild using full refreshed data if it changed.

Writes use a fresh snapshot path. An existing output path, conflicting duplicate, off-grid bar, missing expected bar, changed feed/session/rules, or insufficient history fails the command. Resolve data gaps or use the documented manual/fallback path before publishing. The last verified baseline remains usable.

## Verification

Run the [replay tests and token benchmark](validation.md) from the repository root. They exercise both CLI paths with the same historical candle fixture.
