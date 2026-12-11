# Running the XAUUSD candle helper

The Python 3.10+ CLI reads JSON files and emits compact JSON to stdout. Use a private temporary directory per review chain. Pass tool results through the orchestration layer directly to disk and return only stdout to the model. Printing raw tool responses or snapshot JSON into chat defeats the context saving. Keep snapshots available until the conversation no longer needs the baseline.

## Input

Supply the following fields on both commands. The [fixture builder](../tests/test_xauusd.py) constructs requests for both commands.

| Field | Contract |
|---|---|
| instrument, feed, symbol, digits | Canonical instrument XAUUSD, verified broker/connection label, exact mapped symbol and broker decimal precision. |
| asof | Review cutoff in UTC epoch milliseconds. Every input timestamp uses these units. |
| session | Three absolute instants: previous session start, current session start, next session start. Compute boundaries using the selected session timezone and holiday calendar. Align session boundaries to the five-minute UTC grid. The current session includes its start and excludes the next session’s start. |
| breaks | Verified nontrading intervals as half-open pairs covering the requested history, including weekends. An empty list means continuous trading within that window. If the schedule is unknown or bars straddle breaks on the UTC grid, use the manual workflow. |
| since | Per-timeframe **inclusive** start of full baseline history. Keep it fixed throughout a chain. Supply H1 for both sessions, M15 with at least 15 completed bars, and M5 for the active decisions. |
| bars | Object with keys H_1, M_15, M_5. Each contains native remote cTrader trendbars with timestamp (bar open), open, high, low and close as integer prices in units of 1/100000. M_15 and M_5 accept the optional broker tick count in `volume` (a nonnegative integer). Missing or null counts remain unknown. The CLI discards forming bars. |
| comparison_sessions | Optional ordered list of up to 20 nonoverlapping historical session intervals as UTC millisecond pairs [open, end). Supply the previous 20 comparable sessions, with verified local opens converted using the applicable DST and holiday schedule. Keep these intervals fixed on update. |
| rules | Array of explicitly supported setup conditions, or an empty array. Keep rule definitions stable for an update chain. |

A rule has a unique `id`, activation instant `after`, ordered `steps`, and a cancellation/invalidation predicate `invalid`. Each predicate has a `period` and an `all` list of triples such as `["close","<","3654.37"]`. Fields are open, high, low and close. Operators are <, <=, >, >=. Thresholds use **display prices**. Predicates in a step apply to the same completed candle. Successive steps require strictly later closes. Use separate steps if the plan permits touching a level on one bar and confirming on a later one. Only bars opening at or after activation are eligible. Invalidation applies even while pending and takes precedence at a simultaneous close. Each rule tracks one setup attempt. A trigger records technical confirmation, never an entry fill. Manually evaluate discretionary conditions, entry availability, intrabar sequencing, actual spreads and news.

Optionally attach a `plan` with direction (long/short), reference entry, protective stop and targets ordered from nearest to farthest. All plan prices must be positive display prices at broker precision, and targets must be a nonempty JSON array. Output risk and R exclude execution costs. Set the activation to the actual plan decision time. To register a newly authored setup, run check on the verified full snapshot with the updated rules and save a **new** baseline. Do not backdate a rule to infer a live signal.

## Indicator context

Both commands emit the same `context` object at the same cutoff, including on quiet updates. These fields describe completed candles and do not participate in setup predicates.

- **H1 EMA(20).** Seed the EMA with the mean of the first 20 completed hourly closes in the supplied H1 history. Apply a weight of 2/21 on each later close, carrying the EMA across session boundaries. The latest close position and slope use the unrounded EMA. The first seed has no prior slope. Fewer than 20 closes yields an unavailable reason.
- **Session tick-weighted VWAP estimate.** Starting at the current session open, weight each completed M5 typical price (high + low + close)/3 by its broker tick count. Divide by total ticks and round once to broker precision. Output includes the total ticks and the last included candle’s close time. Missing coverage or counts, no completed session bar, or a zero total yields an unavailable reason. A bar with a known zero count has zero weight.
- **M15 relative tick volume.** For the latest completed M15 bar opening in the current session, divide its count by the median count at the same offset from each comparison session open. The entire matching bar must fit inside its session. Supply M15 history from the earliest comparison open (round down to the candle grid) and verified breaks across that history. The result includes close time, tick count, sample count, median and ratio rounded to two decimals. A missing count, fewer than 20 matching bars or a zero median yields an unavailable reason. Zero is a valid observed count.
- **Prior-session M5 time-price profile.** Supply M5 from the previous session open. Count each completed bar once in every whole-dollar band intersected by its low–high range, using bands such as [3650.00, 3651.00). A high exactly on the upper edge touches the next band. The output gives the busiest band (point of control), its touch count, total touches and the contiguous value area containing at least 70% of touches. Start at the busiest band and expand toward the adjacent band with more touches. Ties favor the lower price for both operations. All output upper edges are exclusive. Inputs are bar ranges, so the profile approximates price occupancy and does not measure executed trade size.
- **Replay and older snapshots.** The window re-reads H1 from the fixed history start and all available M15 and M5 bars across both reviewed sessions for extrema and setup replay. M15 also covers the 15 completed bars needed for 14 true ranges and the supplied comparison sessions. An M5 history start after the session boundary still provides complete opening coverage when every omitted interval is a verified closure. Fetch all required pages. This allows historical corrections to change the context. To extend a short baseline or add comparison sessions, run a fresh check. Older snapshots that omitted counts can still be updated.

## Invocation and outputs

~~~sh
python3 scripts/xauusd.py check request.json --save baseline.json
python3 scripts/xauusd.py window baseline.json
python3 scripts/xauusd.py update refresh.json --baseline baseline.json --save next.json
python3 scripts/xauusd.py evidence next.json --period M_5 --from-ms START --to-ms END
~~~

For each refresh, copy the baseline metadata, advance asof, and replace bars with the provider responses requested from the inclusive per-period opens returned by window. Paginate through cutoff if the provider caps bars. Earlier setup-dependent bars are deliberately re-read, including after a reported trigger or invalidation. Use the returned windows even when the cutoff advances by less than one candle. Check, update and window work offline once their respective inputs are available.

Both check and update return indicator readings in `context`. Check also returns confirmed coverage as [first open, last open, count], recent candles as [open time, O, H, L, C], prior/current extrema as [price, timeframe, open time], the simple mean of 14 M15 true ranges, and rule events with close time, timeframe and matching values. Extrema cover completed bars through the cutoff. Add any later provisional high/low separately from a timestamped quote. Evidence selects specific completed bars by open time in [START, END). Use it to substantiate reactions, inspect changes or explore a missing target before publishing a plan.

Update replays rules from activation against refreshed data. It emits added/retracted events, new bar counts, changed extrema and volatility, and timestamps of revised OHLC or M15/M5 tick count. Identical retries yield identical results against the same baseline. Passing the new snapshot forward prevents duplicate reporting. Inspect specific evidence if new bars or a revision could change a previously discussed level. Revisions outside requested windows cannot be detected automatically. If a zone depends on older bars, revalidate that interval separately and rebuild using full refreshed data if it changed.

Writes use a fresh snapshot path. An existing output path, conflicting duplicate, off-grid bar, missing expected bar, changed feed/session/rules, or insufficient history fails the command. Resolve data gaps or use the documented manual/fallback path before publishing. The last verified baseline remains usable.

## Verification

Run the [replay tests and token benchmark](validation.md) from the repository root. They exercise both CLI paths with the same historical candle fixture.
