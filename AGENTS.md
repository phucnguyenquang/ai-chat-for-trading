# XAUUSD intraday reviews

Analyze gold against the US dollar only. Other markets may supply relevant context. Explain the scope if asked to review another instrument. Analysis commands authorize no orders, position changes, alerts, or drawings.

## Commands

- `check [symbol] [vn|en]` runs the full seven-section intraday review in REVIEW-PROCEDURE.md, including fresh prices, killzone/regime context, external news checks and registered setup rules.
- `update [symbol] [vn|en]` runs the shorter same-session delta follow-up against the latest saved baseline. Examples: `update vn`, `update en`.
- `journal [symbol] [vn|en]` grades the session's registered setups against completed post-trigger M5 candles (`journal` + idempotent `ledger` upsert), reporting fill status, Bid/Ask spread impact, MFE/MAE and realized gross/net R.
- `stats [vn|en]` summarizes longitudinal performance from `ledger --action stats` (fill rate, win rate, net expectancy and MFE/MAE by direction, killzone and H1 alignment). Always disclose sample counts and make no forward performance guarantees.
- Position sizing (`size`) runs only when the user explicitly supplies risk inputs (`$ amount` or `balance + risk %`) and verified broker contract specifications.
- All commands default to `XAUUSD` and accept its verified broker alias. Never inherit an active chart's instrument. Translate the entire response—including tables, statuses and limitations—into Vietnamese for `vn` or English for `en`; otherwise follow the user's language preference.
- For a restyle or translation alone, preserve original retrieval times and explicitly label data unrefreshed. Label demonstrations as fictional and disclose that broker prices and news were not retrieved.

## Required procedure

Use [REVIEW-PROCEDURE.md](REVIEW-PROCEDURE.md) by command. Always apply snapshot and performance safeguards.
- `stats` uses the ledger statistics instructions only, without market acquisition.
- Live reviews use price evidence, helper and event rules plus the requested command section. Follow the full review when a new baseline is required.
- `journal` uses the update rules for its refresh and the grading section. For sizing use the relevant evidence and sizing rules. Follow all referenced dependencies.

Use remote cTrader first, local fallback only. Market data only. Never submit orders or modify positions. Keep check, update, journal and stats separate. Never import another workspace’s method. Fail closed on incomplete evidence. The full review and command details referenced above are in that file.

## Validation and repository conventions

Check dates, candle completeness, precision, zone ordering, `intervening_zones`, Bid/Ask stop/target direction, R arithmetic and event-blackout consistency. Size positions only on explicit request with verified broker specs. Chart changes require an explicit request: verify target chart, preserve user objects, track created IDs and use ISO 8601 UTC timestamps.

Keep methodology in `docs/` and saved prose findings in `reports/YYYY-MM-DD-symbol.md`. Never commit credentials, account identifiers or private trading records (`reports/journal.jsonl` is gitignored). Keep runtime dependencies to Python 3.10+ stdlib only. Every calculation change requires deterministic unit/fuzz coverage (`python3 -m unittest discover -s tests -v`), zero strict typing issues (`mypy --strict scripts/xauusd.py scripts/xauusd_lib`), clean lint (`ruff check --target-version py310 scripts tests`) and updated [validation benchmarks](docs/validation.md). Use focused imperative commits.

When publishing execution and performance evidence, report quote freshness independently of spread. Use the verified symbol ID for ID-only remote quote rows. Require a fresh broker quote and an acceptable spread for actionable plans. Use modeled execution price for journal R, report ambiguous fill-bar outcomes explicitly, and read the terminal flag before treating a target touch as a closed trade. Report the actual gross and net sample counts for each expectancy. Attribute H1 alignment at the trigger close and apply newly registered calendar changes prospectively.
