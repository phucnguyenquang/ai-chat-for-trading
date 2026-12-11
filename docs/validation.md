# Replay validation and token usage

From the repository root, run the standard-library tests with Python 3.10+. The second command uses uv to install the tokenizer in an isolated environment.

~~~sh
python3 -m unittest discover -s tests -v
uv run --isolated --no-project --with tiktoken tests/benchmark_tokens.py
~~~

## Revision replay

The [test suite](../tests/test_xauusd.py) uses [frozen IC Markets XAUUSD candles](../tests/fixtures/xauusd-20261211.json) from 8–11 December 2026. Times below are for 11 December in Vietnam (UTC+7). The fixture rule and price corrections are test inputs.

| Case | Expected outcome |
|---|---|
| Review before 08:20 | The forming M5 candle cannot trigger the rule. |
| Single follow-up from 08:15 to 08:46 | Report the 08:20 trigger and subsequent 08:45 invalidation. |
| Revise the 08:20 close after 09:51 | Retract the original trigger and report 08:30 as the first qualifying close. |
| Also revise the 08:45 close | Retract the invalidation. Repeating the refresh against the new snapshot emits no duplicate event. |

With the synthetic 07:30 candle correction, the 14-range M15 mean changes from 12.31 to 13.31. A separate correction produces a prior-session high of 4,000.00 and low of 3,500.00. In both cases the incremental results must match a fresh full check at the same cutoff. Coverage tests distinguish an opening closure from an omitted trading bar for both M5 indicators. Plan tests reject nonpositive prices and malformed target lists.

The suite compares the reconciled snapshot and rule history with a full replay of the same corrected candles. It also checks missing history, precision, session rollover, simultaneous cancellation, gross and net R arithmetic, decimal/provisional feed normalization, stage-specific invalidation, time expiry, field-to-field predicates, swing-zone clustering, DST/holiday schedule generation, position sizing, end-of-day journal grading (including ambiguous intrabar hits) and the CLI snapshot chain.

## Candle payload benchmark

The [benchmark](../tests/benchmark_tokens.py) counts tokens with `o200k_base` over compact candle JSON and actual helper stdout, excluding the trailing newline. Both commands use the same underlying history and cutoff.

| Interval | Full candles | One-bar overlap | Candles revalidated locally | Full review output | Update output |
|---|---:|---:|---:|---:|---:|
| 08:15–08:46 | 9,859 | 426 | 9,859 | 1,243 | 253 |
| 09:51–09:53 | 10,525 | 130 | 10,525 | 1,259 | 178 |

For these fixture intervals the refresh covers the entire saved history because it contributes to the EMA, volatility or session extrema. The full review output includes up to 10 pre-clustered structural `zones` alongside context, coverage and recent bars; only the 178-token update needs to reach model context on quiet follow-ups. Evidence requested for additional levels adds to that amount. This fixture lacks the 20 comparison sessions and full prior-session M5 coverage, so these numbers include the unavailable context statuses. A populated profile and its historical fetch windows have different costs. These measurements cover the candle-processing step. End-to-end usage also includes instructions, quotes, news, tool messages and the final review.
