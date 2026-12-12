# Replay validation, fuzzing, static typing and token usage

From the repository root, run the standard-library unit & property-based fuzz tests with Python 3.10+, strict static type checking with `mypy`, and the token benchmark with `tiktoken`:

~~~sh
python3 -m unittest discover -s tests -v
uv run --isolated --no-project --with mypy mypy --strict scripts/xauusd.py scripts/xauusd_lib
uv run --isolated --no-project --with ruff ruff check --target-version py310 scripts tests
uv run --isolated --no-project --with tiktoken tests/benchmark_tokens.py
~~~

## Revision replay and domain suite

The [unit test suite](../tests/test_xauusd.py) uses [frozen IC Markets XAUUSD candles](../tests/fixtures/xauusd-20261211.json) from 8–11 December 2026 (Vietnam UTC+7) alongside controlled synthetic scenarios:

| Case | Verified outcome |
|---|---|
| Review before 08:20 | Forming M5 candle cannot trigger the rule. |
| Single follow-up from 08:15 to 08:46 | Reports 08:20 trigger and subsequent 08:45 structural invalidation. |
| Revise 08:20 close after 09:51 | Retracts original trigger and reports 08:30 as first qualifying close. |
| Also revise 08:45 close | Retracts invalidation; repeating refresh against new snapshot emits no duplicate event. |
| Symmetric zones & boundary anchors | Clusters pivots up to full `2 * tolerance` span symmetrically, scores by timeframe weight, and seeds `PDH`/`PDL`/`PDC` and session extremes. |
| Killzones, regime & fast window | Computes Asia/London/NY ranges, `M15_TR14_regime` vs. 20 sessions, `"auto"` profile step, and verifies `window --fast` (>90% fewer M15 bars) matches full replay state byte-for-byte. |
| Rich predicates & macro blackouts | Verifies `upper_wick_ratio`, `body_ratio`, `prev_*`, `any`, `within_bars` + `allow_same_bar`, `quote`/`max_spread`, and `blocked_by_news`. |
| Realistic Bid/Ask journal & ledger | Verifies `triggered` vs. pre-trigger `invalidated`, missed-entry `unfilled` / `unfilled_invalidated`, Ask-adjusted short stops & long limits, partial-TP `weights` + `breakeven_after_tp`, cTrader delta `ingest`, structured `stderr` JSON errors, and idempotent `ledger` expectancy stats. |
| Two-pass `register`, closed-market & plan warnings | Verifies `register` anti-backdating (`BACKDATED_RULE`), mid-session `"append": true`, `plan_warnings.intervening_zones`, closed-market `market_open: false` & `killzones.active: "closed"`, isolated opening-bar boundary anchors, conditional `zones` emission on active vs. quiet `update`, `[ts,O,H,L,C,V]` array ingestion, and `stale` / `QUOTE_ERROR` quote checks. |

The [property-based fuzz suite](../tests/test_fuzz_replay.py) runs 25 seeded randomized multi-step update chains mixing `--fast` and full windows, shuffled pagination overlaps, and retroactive candle edits, asserting `update_state == full_check_state` and `grade_journal` parity at every cutoff.

## Candle payload benchmark

The [benchmark](../tests/benchmark_tokens.py) counts tokens with `o200k_base` over compact candle JSON and actual helper `stdout`, excluding the trailing newline:

| Interval | Full candles | One-bar overlap | Candles revalidated locally | Full review output | Update output |
|---|---:|---:|---:|---:|---:|
| 08:15–08:46 | 9,859 | 426 | 9,859 | 1,638 | 1,078 |
| 09:51–09:53 | 10,525 | 130 | 10,525 | 1,640 | 255 |

The version 2 review adds distinct reaction counts, reaction sizes and the scoring version. Compared with baseline `3a00780`, review output increased by 128 and 127 tokens respectively. The active update added 127 tokens. The quiet update stayed at 255. This fixture does not contain 20 comparison sessions. The separate synthetic window test verifies the greater-than-90% M15 reduction.

## Audit regression coverage

All 51 tests passed locally on Python 3.10.22, 3.11.18, 3.12.16, 3.13.18 and 3.15.3. The 3.10–3.13 versions match the CI matrix. Compilation, strict mypy across 17 source files and Ruff passed. Tests use synthetic cases and frozen input. They cannot verify live broker execution or establish future expectancy.

- [Original regressions](../tests/test_audit.py) cover 64 seeded post-exit mutations, partial positions, fill uncertainty, prospective calendars, quote freshness, concurrent ledger writers, stale grades, direction counts, trigger-time H1 attribution and comparison warm-up.
- [Version 2 regressions](../tests/test_remediation.py) cover cutoff leakage, legacy import, failed publication, identity conflicts, timezone offsets, quote age boundaries, provisional feeds, reconnects, immutable history, equal-cutoff corrections and migration without overwrite.
- Execution tests compare 100 seeded long and short paths with nonzero spread and commission. The same reversal yields +0.25R with immediate breakeven and +0.75R with next-bar activation. A gap through the stop can lose more than 1R. A target exit at +1R excludes a later move to +20R. Uncertain holding intervals produce bounds.
- The frozen 09:51 case has 28 qualifying zones. Registration warns about a barrier outside the displayed ten. An isolated extreme on three timeframes counts as one reaction.
- The analytics fixture checks sub-centesimal R, zero-loss profit factor, Wilson bounds, tied exit times, a two-loss streak, 2R drawdown, missing net results and reversed row order.

For release, run the commands above on a clean checkout, repeat the suite on the supported Python matrix and preview any migration against a disposable copy. Retain source records and review the [migration procedure](candle-helper.md#legacy-import-and-ledger-migration) before selecting a new ledger.
