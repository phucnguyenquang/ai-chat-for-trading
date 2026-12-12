# XAUUSD audit remediation plan

Baseline `3a00780` · 12 December 2026 · Implemented and reviewed · [Validation results](validation.md)

The implementation protects price evidence and recorded results, then improves structural interpretation and analytics. The work is split into focused commits. Keep Python 3.10+ and standard-library runtime dependencies. No orders, live account changes or automatic rewrites of private records.

## 1. Freeze the evidence and validate snapshots · P0 · H1, M7

- [x] Capture the audit reproductions as deterministic tests using the existing fixture, synthetic OHLC and temporary ledgers. Derive a legacy snapshot from the frozen fixture and check expected legacy results. Add failing cases alongside each fix.
- [x] In `reconcile.py`, `schema.py` and `cli.py`, distinguish raw requests from normalized snapshots with a version and document kind. Check canonical integer prices even when the original feed was decimal. Validate session bounds, sorted unique opens, expected trading intervals, OHLC, precision, rule history and close times through the cutoff. Reject malformed input before any ledger write. Apply the validator to every snapshot reader, including update baselines and public grading functions.
- [x] Provide explicit legacy import after full validation. A file without sufficient provenance stays labeled legacy. Do not silently reinterpret an old raw request as a verified snapshot.
- [x] In `io_utils.py`, exercise the no-hardlink fallback. Stage and sync complete files, clean up failed writes and fail explicitly where atomic no-replace publication is unavailable.

**Acceptance** — The 08:15 raw fixture cannot record its 08:20 trigger. Its verified snapshot remains pending. A completed 08:20 replay triggers once. Failed validation leaves the ledger byte-identical. Exercise failed sync, unsupported hard links and duplicate destinations.

## 2. Verify feed identity and timestamps · P0 · H4, M4

- [x] Centralize quote identity checks across `ingest.py`, `pricing.py` and `reconcile.py`. Preserve verified feed, broker symbol, precision, optional numeric ID and provisional status through refreshes. Check all supplied identifiers for conflicts, including nested quotes and candle metadata. Require the verified ID for ID-only rows. Reject ambiguous matches and per-symbol errors. Bind unlabeled data only to an independently verified request context.
- [x] Keep freshness, spread and actionability separate. A provisional, stale, future, unknown-time, closed-market or mismatched quote cannot authorize a broker plan. Never reuse a previous quote as current. Require explicit offsets on ISO bar times and normalize to UTC milliseconds consistently across supported Python versions.

**Acceptance** — Test direct, nested and list payloads, suffixes, absent and conflicting IDs, broker reconnects, provisional feeds and 60,000/60,001 ms boundaries. Identical input produces identical timestamps under UTC and Vietnam host timezones. Include DST transitions and holiday overrides.

## 3. Preserve setup and grading history · P0 · H5, M5, M6

- [x] Introduce separate identifiers for a setup revision, its source evidence and the grading model. Store the original activation, setup definition or canonical digest, feed provenance, cutoff and revision lineage. Preserve trigger-time H1 attribution and prospective blackout history.
- [x] In `register_rules`, version a changed same-ID plan and retain the previous revision. Supersede pending plans prospectively. Preserve triggered positions under their original terms. Explicitly record removal or cancellation. A candle correction belongs to the same setup revision and can retract a trigger.
- [x] In `ledger.py`, retain immutable grading history and derive a current view. Repeated identical writes are idempotent. Reject stale updates and flag divergent equal-cutoff evidence unless an explicit correction links the versions. Count only the applicable grade once. Report superseded, withdrawn and corrected counts separately.
- [x] Store exact gains and risk denominators or high-precision decimal strings. Round only for display. Separate broker feeds, provisional data, unknown provenance and grading versions by default. Preserve legacy precision labels.

**Acceptance** — Replacing a triggered rule cannot turn that history into a pending record. Verify correction and retraction, duplicate replay, equal-cutoff conflict, concurrent writers, restart recovery, mixed feeds and aggregation of small values that round to zero individually.

## 4. Correct the execution model · P0 · H2, H3, H6

- [x] In `journal.py`, separate entry, exit, remaining weight and excursion calculations. Apply the same logic symmetrically to long and short positions. Model Ask-side execution once. Reconcile planned and realized R against their respective entry bases, commission and slippage.
- [x] Preserve documented next-M5-bar breakeven for existing plans. Add explicit immediate activation for new plans. When OHLC proves a return through the new stop after TP1, close the remainder. When feasible orderings disagree, return `ambiguous_bar` with no invented realized R. Include gaps and multiple targets in the same candle.
- [x] Compute holding-period MFE and MAE. Bound uncertain fill and exit candle moves separately. Omit indeterminate point estimates from exact averages and publish sample counts. Retain full-bar estimates only as labeled legacy diagnostics.
- [x] For new unweighted plans, exit 100% at the final target or applicable stop. Intermediate touches are milestones. Require explicit weights for partial exits. Report the terminal exit reason separately from the highest milestone. Keep the old unweighted exclusion under the legacy model only.

**Acceptance** — With long entry 100, stop 98, equal targets at 101 and 102, a first bar O100 H101 L99 C99 followed by O101 H102 L101 C102 yields +0.25R under immediate activation and +0.75R under next-bar activation. A full exit at +1R cannot report +20R MFE from later movement. An unweighted TP1 touch followed by the original stop realizes −1R gross under the new model. Mirror all cases for shorts and nonzero spreads.

## 5. Enforce execution eligibility · P1 · M2, M3

- [x] Keep technical triggers separate from fill eligibility in `rules.py` and `journal.py`. Preserve time-stamped spread evidence when available. A configured spread above the cap disallows a modeled fill. A modeled spread within the cap is an assumption, never proof of historical eligibility. Separate unverified simulations from verified results.
- [x] Define pending-order deadlines separately from trigger expiry. Cancel unfilled orders at the first applicable blackout, rollover, structural invalidation or entry deadline. Preserve protective exits on filled positions. Apply calendar edits prospectively. If a boundary falls inside a possible fill bar and order is unknowable, report uncertainty.

**Acceptance** — Test exact boundary times, delayed limits and stops, invalidation before fill, missed entries, spread equal to or above cap, missing spread evidence and edits after a recorded fill. Confirm no later quote changes an earlier fill.

## 6. Improve structural warnings and scoring · P1 · M1

- [x] In `zones.py` and `reconcile.py`, compute all qualified zones once. Check every zone between entry and TP1 before limiting the displayed table. Refresh warnings when structural revisions change the path. Specify behavior for overlapping entry and target boundaries.
- [x] Separate distinct price reactions from multi-timeframe corroboration. Group overlapping observations of the same swing, retain anchors and timeframe evidence, and require chronological role-reversal evidence for a confirmed flip. Expose recency and reaction size. Version any scoring change and compare old/new rankings on fixed examples.

**Acceptance** — Reproduce the 28-zone fixture with a blocking zone outside the displayed ten. A single swing visible on three timeframes counts as one reaction with three supporting timeframes. Separate retests remain distinct.

## 7. Reconcile statistics and publish validation · P2

- [x] Reconcile trigger, fill, resolved, ambiguous, excluded, gross, net and excursion sample counts by feed, direction, killzone, H1 alignment and explicit setup type. Report unresolved positions and cancellation reasons. Add realized-R drawdown ordered by exit time, profit factor, losing streaks and uncertainty intervals with declared methods. Handle zero losses, missing costs, small samples and tied timestamps explicitly.
- [x] Update `AGENTS.md`, `README.md`, `docs/candle-helper.md`, CLI schemas and `docs/validation.md`. Document model defaults, missing evidence, migration, exclusions and Vietnamese/English reporting. Keep compact output and measure changes against both benchmark intervals.

**Acceptance** — Hand-calculated synthetic ledgers match every aggregate and denominator. Reordering input rows does not change results. Preserve fast/full parity for unchanged history and require full refresh after reconnect or suspected historical revisions.

## Release and rollback

1. Run the gates below for every calculation change. Add seeded fuzz tests for event ordering, mirrored positions, immutable revisions and post-exit invariance. Run the CI matrix locally across Python 3.10–3.13.
2. Dry-run migration on a temporary copy. Compare row counts, key collisions, exclusions, changed outcomes and gross/net differences by reason. Regrade only where validated source snapshots exist. Keep unreconstructable rows labeled legacy. Never infer missing quotes or fabricate fills.
3. Publish any approved migration to a separate versioned ledger, verify it on reread and keep the original unchanged. Roll back by selecting the previous reader and ledger. Keep private ledgers, backups and lock files out of Git.
4. Do not combine new and legacy expectancy by default. Release the revised journal and statistics together after steps 1–5 and denominator reconciliation pass. Structural scoring and additional analytics can ship separately.

~~~sh
python3 -m compileall -q scripts tests
python3 -m unittest discover -s tests -v
mypy --strict scripts/xauusd.py scripts/xauusd_lib
ruff check --target-version py310 scripts tests
uv run --isolated --no-project --with tiktoken tests/benchmark_tokens.py
~~~
