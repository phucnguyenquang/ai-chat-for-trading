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
| 08:15–08:46 | 9,859 | 426 | 9,859 | 1,510 | 951 |
| 09:51–09:53 | 10,525 | 130 | 10,525 | 1,513 | 255 |

The ~1,510-token `check` output includes context (`H1_EMA20`, session VWAP, relative volume, `M15_TR14_regime`, time-price profile, and `killzones`), session extremes (with `PDC`), coverage, recent bars, rule events/plans, and up to 10 scored structural `zones` with `role` and `state`. On active structural intervals (`08:15–08:46`), `update` automatically includes the updated `zones` table (`951` tokens); on quiet follow-ups (`09:51–09:53`) where `zones` are unchanged, `update` omits `zones` and emits only `255` tokens while `window --fast` cuts 20-session `M15` network fetches by >90%.

## Audit regression coverage

The 36-test suite includes seven audit regressions in [test_audit.py](../tests/test_audit.py). They exercise modeled trigger-close pricing, 64 seeded post-exit candle mutations, partial positions, ambiguous fill-bar targets, prospective calendar changes, per-symbol quote selection and timestamp checks, overlapping ledger writers, stale writes, direction counts for pending and invalidated setups with zero fills, trigger-time H1 attribution, and the first M15 comparison slot from the generated schedule. Full and fast replay parity remains covered by the existing randomized update chains. The two benchmark fixture intervals reproduce the token counts above after sharing candle indexes and session extremes within a review.
