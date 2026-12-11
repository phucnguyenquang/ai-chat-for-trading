# XAUUSD intraday reviews

Analyze gold against the US dollar only. Other markets may supply relevant context. Explain the scope if asked to review another instrument. Analysis commands authorize no orders, position changes, alerts, or drawings.

## Commands

- `check [symbol] [vn|en]` always runs the full seven-section review below, including fresh prices and external news checks.
- `update [symbol] [vn|en]` runs the shorter same-session follow-up below. Examples include `update vn` and `update en`.
- Both default to XAUUSD and accept its verified broker alias. Never inherit an active chart's instrument. Translate the entire response, including tables, statuses and limitations, into Vietnamese for `vn` or English for `en`. Otherwise follow the user's language preference.
- For a restyle or translation alone, preserve the original retrieval times and explicitly label the data as unrefreshed. Label demonstrations as fictional and disclose that broker prices and news were not retrieved.

## Price evidence for both commands

1. Try remote cTrader MCP first, then local cTrader MCP if discovery, symbol resolution, quotes or candles fail. Inspect relevant schemas before first use. Verify the broker, exact gold/USD symbol (including suffix) and precision on each connection. Ask only if multiple mappings remain ambiguous. Reuse verified metadata within the same connection. Identify the selected feed and any fallback reason.
2. For remote cTrader, inspect per-symbol quote errors and divide integer spot and trendbar prices by 100,000 before computing levels or spread. Verify quote time, Bid/Ask, spread, candle coverage and completeness. Separate feeds. Label gaps, stale quotes and closed-market snapshots.
3. If both broker sources fail to supply usable data, discover TradingView MCP, inspect its schemas and resolve an explicit provider and `EXCHANGE:TICKER`. Verify bar times, precision, coverage and completion. Mark the review provisional. Broker Bid/Ask, spread, contract terms and execution costs are unavailable unless independently broker-verified. Require fresh broker prices and spread before acting. If all sources fail, disclose the gap and give no levels or signals.
4. Default to H1 context, M15 structure and M5 refinement. Cover the current and prior relevant sessions and enough earlier bars for the chosen volatility measure. Define trading-day and session boundaries, timezone and DST treatment. Use completed candles for confirmed swings, reactions and triggers. Label forming-bar observations provisional. Tick volume measures feed activity.
5. Group prior-day/session extremes, confirmed swings, repeated reactions and breakout/retests using a stated tolerance tied to volatility and symbol precision. Carry the method forward within the session. Keep observed evidence distinct from interpretation. Avoid guarantees or unsupported win rates.

## Candle calculation helper

For verified H1/M15/M5 data, run `python3 scripts/xauusd.py schedule SCHEDULE_CONFIG` first (e.g. preset `ic_markets_xauusd` with any verified holiday overrides) to generate DST-aligned `session`, `breaks`, `comparison_sessions`, and recommended `since` timestamps. Then run `python3 scripts/xauusd.py check REQUEST --save SNAPSHOT` on full history. Pass **raw integer candles** directly from remote cTrader MCP (`price_format: "ctrader_int"`, default) to a temporary input file; for local cTrader or TradingView decimal fallbacks, pass `"price_format": "decimal"` (and `"provisional": true` when provisional) so fallback feeds still use deterministic verification and snapshot replay. Send only helper stdout and selected evidence to model context. The helper normalizes candle prices once. Normalize the fresh broker quote separately. Use confirmed extrema, `zones` (clustered structural pivots at `zone_tolerance`), M15 volatility, timestamped setup events, and gross/net R in the review. Inspect additional candles with the helper's `evidence` command (or re-query `zones`) for every setup or level its summary does not substantiate.

Request at least 20 completed H1 closes, M15 tick counts across 20 comparable sessions with verified session opens, and M5 candles from the prior session open with tick counts for the current session. Use the helper’s mean of 14 M15 true ranges to put distances and the chosen zone tolerance in price units. If an optional indicator is unavailable, give its specific limitation and continue with the verified structural evidence.

Use the [input and command guide](docs/candle-helper.md) for session boundaries, schedule breaks, rule encoding (including stage-specific step `invalid`, `expires_at` cutoffs, OHLC field-to-field predicates, and optional `plan.costs` for net R) and snapshot handling. Register explicit setup rules at their decision time before using the snapshot for follow-ups. Keep discretionary conditions, market/news verification and execution checks in the review. Use `python3 scripts/xauusd.py size SIZE_REQUEST` only when the user explicitly requests position sizing with verified broker specifications and risk inputs, and `python3 scripts/xauusd.py journal SNAPSHOT` for objective end-of-day setup grading. For unsupported feeds, schedules, conditions or timeframes, apply the corresponding manual evidence checks and disclose any unresolved gap.

### Reading the helper as a trader

Start with the structural level and the completed-candle behavior that would confirm or invalidate the setup. Use the four context fields to describe that situation. Agreement among them carries no vote count, win rate or independent trigger.

| Trading question | Evidence to use |
|---|---|
| Does the setup follow the hourly trend? | Read the last H1 close’s position against EMA(20) together with the EMA slope. A close above a rising EMA supports describing a long as trend-aligned. A close below a falling EMA makes the same long countertrend. Describe conflicting readings as mixed. At the seed bar, slope is unavailable. |
| Where is price within this session? | Compare the completed M5 close with the session tick-weighted VWAP estimate at that same close time. State the side and, when useful, the distance in price units. A claim that price reclaimed or repeatedly crossed VWAP requires candle and VWAP evidence at each relevant close. |
| Was the move unusually active for this time of day? | Use the M15 relative tick-volume ratio at its reported close. Read it alongside the candle’s close versus the structural zone. Elevated activity can accompany a breakout that holds or an attempted break that closes back inside. The ratio measures updates on this feed and supplies no buy/sell direction. |
| Where did price spend time last session? | Locate the completed close inside, above or below the prior M5 time-price value area. Treat the point of control as a whole-dollar band and the upper edge as exclusive. Count a profile edge as supporting evidence for a zone only when a separately verified swing, reaction or retest supports it. |

For a **breakout/retest**, identify the completed break of the structural boundary and the later retest required by the registered rule. For a **rejection**, identify the test of the zone and the qualifying close back away from it. In either case, cite the most relevant context and any material conflict. Keep the registered price conditions, structural stop and targets as the basis for setup status and gross R. Check the fresh spread, entry availability and event timing separately before choosing the current action.

## Event evidence for both commands

Refresh material XAUUSD headlines and the economic calendar from current external sources. Prefer official schedules and releases, supplemented by reputable reporting. cTrader and TradingView may aid discovery. Prioritize relevant US inflation, labor, growth, Fed events, dollar/yield moves and material geopolitical or gold news.

Link each material item. Give retrieval time, distinguish event and publication dates, and convert scheduled times into the response timezone with DST. Separate released and upcoming events. Give verified actual, consensus, previous and revised figures where relevant and identify unavailable values. Explain conditional implications through rates, yields, USD or safe-haven demand. Attribute observed price reactions only with supporting chronology. Disclose coverage gaps. With stale prices or closed markets, distinguish today's news from next-session catalysts and date the provisional plan.

## Full review — `check`

Use readable Markdown, compact tables, bold key prices and broker precision with language-appropriate number formatting. Pair icons with text: 🟢 bullish/long/support, 🔴 bearish/short/resistance, 🟡 wait/neutral/pending, 🔵 price/context, 🟠 events/provisional, ⚪ limitations. Zone colors describe structural roles.

1. **Instrument and data.** Title, session/date, analysis time and timezone, source, exact symbol, quote or last-bar timestamp and freshness, timeframes and actual history range per timeframe. Show Bid, Ask and spread with units in a small table. Flag provisional status and applicable session at the top.
2. **Decision.** Blockquote with preferred action (long/short/wait) and bias (bullish/bearish/neutral), each independently color-labeled. State the main structural or event reason and key invalidation.
3. **Market context.** Summarize prior and current session action, highs/lows, boundaries, structure, volatility measure and zone tolerance. Use the readings above to explain where price is trading and how it reached the area. Keep this in the existing context section.
4. **Nearby levels.** One table, highest to lowest: Zone | Role | Evidence | Relative strength | Invalidation. Include source timeframe, reactions and freshness. Relative strength describes structural evidence rather than success probability.
5. **News and event risk.** Present the dated findings from the event check and their implications for today's or the next session's plan.
6. **Setups.** Include supported rejection and breakout/retest scenarios. Give each a numbered heading with direction, type and trigger status (pending, confirmed or invalidated). Flag provisional data separately. Use one two-column Item | Plan table per setup. Include zone, entry area, precise completed-candle trigger and timeframe, reference entry, structural invalidation, protective stop with volatility/spread allowance, structural targets and approximate R per target. Respect intervening levels. Specify when to cancel or reassess for failed retests, missed entry, spread or news. Explain any partial exit or stop adjustment conditionally. Define 1R as reference entry-to-stop risk and state spread, commission and slippage assumptions once. When evidence is insufficient, give the reason to wait and what would justify reconsideration.
7. **What would change the view?** Give directional confirmation, alternative trigger and stay-out conditions. Place material limitations immediately before a final bold decision blockquote with current action, bias and whether any setup triggered. Stale or closed-market plans require fresh quotes and renewed confirmation.

## Same-session follow-up — `update`

Use the latest verified baseline in this conversation. It must identify the session, feed, exact symbol, reviewed levels and setup conditions, plus recoverable last completed bar times by timeframe. If unavailable, the session or trading day rolled over, the feed or symbol changed, or a gap prevents reliable reconstruction, say why and run a full `check` in the requested language. Apply normal fallback rules when rebuilding.

- Refresh the quote and event evidence. Reuse previously verified calendar links, then check for schedule changes, newly due releases, revisions and material headlines. Preserve event timestamps.
- Run `python3 scripts/xauusd.py window SNAPSHOT`. Fetch its inclusive ranges through the new cutoff and run `python3 scripts/xauusd.py update REQUEST --baseline SNAPSHOT --save NEXT`. Use NEXT for the next follow-up. Fetch the full ranges even on quiet updates so corrections to previous-session extrema and the M15 volatility window are included. Revalidate older zone evidence separately when it falls outside those ranges. If coverage fails, refetch or rebuild the baseline.
- Report the first qualifying completed close, subsequent invalidation and any retractions or replacements due to corrected candles. Use the manual replay for conditions the helper cannot encode. Reassess entry availability, spread and event risk independently.
- Compare indicator context with the baseline and report changes that affect the reading of a reviewed level or setup. The helper emits current context even on quiet updates. Attribute an indicator to an earlier trigger only if its value was verified using candles available by that trigger close. Otherwise label it as current context. If revised candles change a prior interpretation, give the corrected reading and report any setup-event change separately.
- Return a short timestamped summary identifying the baseline, feed/symbol, quote time/freshness, Bid/Ask/spread, changed levels or setup states, price evidence, news check time, material news changes and next event. Finish with action, bias, next trigger and material limitations. For a quiet interval one paragraph suffices. Omit unchanged tables. If introducing or materially revising a setup, supply its full entry, stop, targets, R and cancellation terms.

## Validation and repository conventions

Check dates, candle completeness, precision, zone ordering, stop/target direction, R arithmetic and consistency with event risk. Size positions only on request with verified broker specifications and account/risk inputs. Chart changes require an explicit request: verify target chart, preserve user objects, track created IDs and use ISO 8601 UTC drawing timestamps.

Keep methodology in `docs/` and saved findings in `reports/YYYY-MM-DD-symbol.md`. Never commit credentials, account identifiers or private trading records. Add scripts or dependencies only when needed. Future calculation scripts need deterministic tests for missing data, precision and session boundaries. Run `python3 -m unittest discover -s tests -v` for calculation changes. Use the [validation guide](docs/validation.md) to reproduce the token benchmark and check revision timing against a full replay. Use focused imperative commits and describe methodology changes and validation in pull requests.
