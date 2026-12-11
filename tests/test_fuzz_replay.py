"""Property-based deterministic fuzzing of full vs. incremental (full & fast window) replay invariants."""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import xauusd as x


def _generate_session_dataset(rng: random.Random) -> dict:
    day = 24 * x.PERIOD["H_1"]
    current = 22 * day
    comp_starts = [i * day for i in range(1, 21)]
    breaks = [[i * day - x.PERIOD["H_1"], i * day] for i in range(1, 23)]
    since = {
        "H_1": 20 * day,
        "M_15": comp_starts[0],
        "M_5": 21 * day,
    }
    end_ts = current + 8 * x.PERIOD["H_1"]

    # Generate underlying M5 price random walk and aggregate deterministically to M15 and H1.
    px = 365000000
    m5_by_ts: dict[int, dict] = {}
    for t in range(comp_starts[0], end_ts, x.PERIOD["M_5"]):
        if any(a <= t < b for a, b in breaks):
            continue
        delta = rng.randint(-250000, 250000)
        o = px
        c = max(100000000, o + delta)
        hi = max(o, c) + rng.randint(0, 200000)
        lo = max(50000000, min(o, c) - rng.randint(0, 200000))
        # Align to 2 digits (divisible by 1000)
        o, hi, lo, c = (v // 1000 * 1000 for v in (o, hi, lo, c))
        hi = max(hi, o, c)
        lo = min(lo, o, c)
        m5_by_ts[t] = {
            "timestamp": t,
            "open": o,
            "high": hi,
            "low": lo,
            "close": c,
            "volume": rng.randint(10, 500),
        }
        px = c

    def aggregate(period_name: str, start_ts: int) -> list[dict]:
        step = x.PERIOD[period_name]
        rows = []
        for t in range(start_ts, end_ts, step):
            if any(a <= t < b for a, b in breaks):
                continue
            parts = [
                m5_by_ts[sub]
                for sub in range(t, t + step, x.PERIOD["M_5"])
                if sub in m5_by_ts
            ]
            if not parts:
                continue
            row = {
                "timestamp": t,
                "open": parts[0]["open"],
                "high": max(p["high"] for p in parts),
                "low": min(p["low"] for p in parts),
                "close": parts[-1]["close"],
            }
            if period_name != "H_1":
                row["volume"] = sum(p["volume"] for p in parts)
            rows.append(row)
        return rows

    bars = {
        "H_1": aggregate("H_1", since["H_1"]),
        "M_15": aggregate("M_15", since["M_15"]),
        "M_5": [m5_by_ts[t] for t in sorted(m5_by_ts) if t >= since["M_5"]],
    }

    rules = [
        {
            "id": "fuzz_short",
            "after": current + x.PERIOD["M_15"],
            "expires_at": current + 6 * x.PERIOD["H_1"],
            "steps": [
                {
                    "period": "M_5",
                    "all": [["upper_wick_ratio", ">=", "0.20"]],
                },
                {
                    "period": "M_5",
                    "within_bars": 3,
                    "allow_same_bar": True,
                    "all": [["close", "<", "open"]],
                },
            ],
            "invalid": {"period": "M_15", "all": [["close", ">", "3750.00"]]},
            "plan": {
                "direction": "short",
                "entry": "3650.00",
                "stop": "3660.00",
                "targets": ["3635.00", "3620.00"],
                "costs": {"spread": "0.12", "commission": "0.06"},
            },
        }
    ]

    return {
        "instrument": "XAUUSD",
        "feed": "fuzz_feed",
        "symbol": "XAUUSD",
        "digits": 2,
        "session": [21 * day, current, 23 * day],
        "breaks": breaks,
        "comparison_sessions": [[s, s + 23 * x.PERIOD["H_1"]] for s in comp_starts],
        "since": since,
        "rules": rules,
        "all_bars": bars,
    }


class FuzzReplayParity(unittest.TestCase):
    def test_randomized_incremental_fast_and_full_replay_invariants(self):
        rng = random.Random(20261211)
        for trial in range(25):
            with self.subTest(trial=trial):
                ds = _generate_session_dataset(rng)
                current = ds["session"][1]
                all_bars = ds["all_bars"]

                # Pick 4 increasing cutoffs across the current session
                offsets = sorted(rng.sample(range(30, 420, 5), 4))
                cutoffs = [current + m * 60_000 for m in offsets]

                def make_req(
                    dataset: dict,
                    asof_ms: int,
                    bars_src: dict,
                    starts: dict | None = None,
                ) -> dict:
                    st = starts or dataset["since"]
                    sliced = {}
                    for p, rows in bars_src.items():
                        subset = [
                            dict(r)
                            for r in rows
                            if st[p] <= r["timestamp"] <= asof_ms
                        ]
                        # Inject harmless identical duplicate pagination overlaps
                        if subset and rng.random() < 0.5:
                            subset.append(dict(subset[0]))
                        rng.shuffle(subset)
                        sliced[p] = subset
                    return {
                        "instrument": dataset["instrument"],
                        "feed": dataset["feed"],
                        "symbol": dataset["symbol"],
                        "digits": dataset["digits"],
                        "asof": asof_ms,
                        "session": dataset["session"],
                        "breaks": dataset["breaks"],
                        "comparison_sessions": dataset["comparison_sessions"],
                        "since": dataset["since"],
                        "rules": dataset["rules"],
                        "bars": sliced,
                    }

                _, state = x.review(make_req(ds, cutoffs[0], all_bars))

                for step_i, cutoff in enumerate(cutoffs[1:]):
                    use_fast = (step_i % 2 == 0)
                    # Occasionally mutate an active-session M5 & M15 & H1 bar retroactively!
                    if not use_fast and rng.random() < 0.5:
                        target_m5 = next(
                            r for r in all_bars["M_5"] if r["timestamp"] >= current
                        )
                        bump = 500000
                        target_m5["high"] += bump
                        for p in ("M_15", "H_1"):
                            for r in all_bars[p]:
                                if r["timestamp"] <= target_m5["timestamp"] < r["timestamp"] + x.PERIOD[p]:
                                    r["high"] = max(r["high"], target_m5["high"])

                    win = x.fetch_from(state, fast=use_fast)
                    inc_req = make_req(ds, cutoff, all_bars, starts=win)
                    upd_pkt, state = x.review(inc_req, state, fast=use_fast)

                    full_pkt, ref_state = x.review(make_req(ds, cutoff, all_bars))
                    self.assertEqual(state, ref_state)
                    self.assertEqual(upd_pkt["context"], full_pkt["context"])
                    self.assertEqual(
                        x.grade_journal(state),
                        x.grade_journal(ref_state),
                    )


if __name__ == "__main__":
    unittest.main()
