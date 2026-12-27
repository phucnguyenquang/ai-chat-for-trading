import copy
import json
import random
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_xauusd import at, request, x
from xauusd_lib.ingest import _extract_quote_dict
from xauusd_lib.journal import _grade
from xauusd_lib.ledger import (
    _bucket_summary,
    record_snapshot_to_ledger,
    summarize_ledger,
)
from xauusd_lib.pricing import normalize_quote
from xauusd_lib.reconcile import register_rules


def replay(candles, *, context=None, **plan):
    start = at(11, "08:00")
    bars = [
        dict(
            timestamp=start + i * 300000,
            **dict(
                zip(("open", "high", "low", "close"), [p * x.SCALE for p in prices])
            ),
        )
        for i, prices in enumerate(candles)
    ]
    rule = {
        "id": "test",
        "after": start,
        "steps": [{"period": "M_5", "all": [["close", "==", 100]]}],
        "invalid": {"period": "M_5", "all": [["close", "<", 85]]},
        "plan": {
            "direction": "long",
            "entry": 95,
            "stop": 94,
            "targets": [102],
            "entry_mode": "trigger_close",
        }
        | plan,
    }
    state = {
        "feed": "fixture",
        "symbol": "XAUUSD",
        "digits": 2,
        "asof": start + len(bars) * 300000,
        "rules": [rule],
        "bars": {"M_5": bars},
    }
    state.update(context or {})
    return _grade(state)["setups"][0]


class AuditRegression(unittest.TestCase):
    def test_trigger_close_and_terminal_invariance(self):
        bars = [(100, 100, 100, 100), (100, 102, 100, 102)]
        result = replay(bars)
        self.assertEqual(result["execution_price"], "100.00")
        self.assertEqual(result["realized_gross_R"], "0.33")
        rng = random.Random(291)
        for _ in range(64):
            high, low = rng.randint(102, 200), rng.randint(10, 102)
            later = replay(bars + [(102, high, low, rng.randint(low, high))])
            for k in (
                "mfe_R",
                "mae_R",
                "realized_gross_R",
                "exit_time",
                "bars_in_trade",
            ):
                self.assertEqual(result[k], later[k])
        spread_fill = replay(bars, costs={"spread": "0.20"})
        self.assertEqual(spread_fill["execution_price"], "100.20")
        self.assertEqual(spread_fill["realized_net_R"], spread_fill["realized_gross_R"])

    def test_partial_and_ambiguous(self):
        bars = [(100, 100, 100, 100), (100, 101, 99, 99)]
        partial = replay(bars, targets=[101, 102], weights=["0.5", "0.5"])
        self.assertEqual(partial["remaining_weight"], "0.5")
        stats = _bucket_summary([partial])
        self.assertEqual(
            (stats["resolved"], stats["wins"], stats["net_R_samples"]), (0, 0, 0)
        )
        limit = replay(bars, entry=99, stop=98, targets=[101], entry_mode="limit")
        self.assertEqual(limit["outcome"], "ambiguous_bar")
        self.assertNotIn("realized_gross_R", limit)

    def test_blackout_registration_preserves_history(self):
        s = x.review(request("08:46"))[1]
        rule = s["rules"][0]
        before = x.events(s, rule)
        trig = before[0][1]
        window = {"start": trig - 1, "end": s["asof"] + 300000}
        _, registered = register_rules(
            s, {"append": True, "rules": [], "blackout_windows": [window]}
        )
        self.assertEqual(x.events(registered, rule), before)
        self.assertGreater(registered["blackout_windows"][0]["start"], s["asof"])

    def test_quote_contract(self):
        bidask = {"bid": 10000000, "ask": 10010000}
        good = dict(symbolId=2, **bidask)
        bad = {"symbolId": 1, "error": "PRICE_TIMEOUT"}
        self.assertEqual(
            _extract_quote_dict({"prices": [bad, good]}, "XAUUSD", 2), good
        )
        with self.assertRaisesRegex(ValueError, "PRICE_TIMEOUT"):
            _extract_quote_dict({"prices": [good, bad]}, "XAUUSD", 1)
        for ts, status in [
            (None, "unknown"),
            (900000, "future"),
            (1000, "stale"),
            (300000, "fresh"),
        ]:
            quote = normalize_quote(
                dict(timestamp=ts, **bidask), 2, "ctrader_int", 300000
            )
            self.assertEqual(quote["freshness"], status)
            plan = {
                "direction": "long",
                "entry": 100,
                "stop": 99,
                "targets": [101],
                "max_spread": 1,
            }
            self.assertFalse(x.risk(plan, 2, quote)["quote_ok"])
            self.assertEqual(x.risk(plan, 2, dict(quote, broker_verified=True))["quote_ok"], status == "fresh")

    def test_ledger_concurrency_cutoff_and_alignment(self):
        early = x.review(request("08:46"))[1]
        late = x.review(request("09:53"))[1]
        for bar in late["bars"]["H_1"]:
            if bar["timestamp"] + 3600000 > early["asof"]:
                bar.update(high=500000000, close=500000000)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            record_snapshot_to_ledger(early, path)
            alignment = json.loads(path.read_text())["h1_alignment"]
            record_snapshot_to_ledger(late, path)
            self.assertEqual(json.loads(path.read_text())["h1_alignment"], alignment)
            self.assertEqual(record_snapshot_to_ledger(early, path)["upserted"], 0)

            def insert(i):
                snap = copy.deepcopy(early)
                snap["rules"][0]["id"] = str(i)
                return record_snapshot_to_ledger(snap, path)

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(insert, range(12)))
            self.assertEqual(len(path.read_text().splitlines()), 13)

    def test_ledger_counts_direction_before_trigger(self):
        req = request("08:46")
        short = req["rules"][0]
        short["steps"][0]["all"] = [["close", "<", "3000"]]
        short["invalid"]["all"] = [["close", ">", "4000"]]
        long = {
            **short,
            "id": "invalidated_long",
            "invalid": {"period": "M_5", "all": [["close", "<", "4000"]]},
            "plan": {
                "direction": "long",
                "entry": "3655",
                "stop": "3650",
                "targets": ["3660"],
            },
        }
        req["rules"].append(long)
        _, snapshot = x.review(req)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            record_snapshot_to_ledger(snapshot, path)
            stats = summarize_ledger(path)
            self.assertEqual(stats["status_counts"], {"invalidated": 1, "pending": 1})
            self.assertEqual(stats["setups"], 2)
            for direction in ("long", "short"):
                bucket = stats["by_direction"][direction]
                self.assertEqual(bucket["setups"], 1)
                self.assertEqual(bucket["trigger_rate"], "0.00")
                self.assertEqual(bucket["triggered"], 0)
                self.assertEqual(bucket["filled"], 0)
                self.assertEqual(bucket["net_R_samples"], 0)
                for metric in (
                    "fill_rate",
                    "win_rate",
                    "expectancy_gross_R",
                    "expectancy_net_R",
                ):
                    self.assertNotIn(metric, bucket)

    def test_first_slot_has_twenty_tr14_samples(self):
        sched = x.build_schedule(
            {"asof": "2026-12-11T18:15:00+00:00", "preset": "ic_markets_xauusd"}
        )
        current = sched["session"][1]
        step = x.PERIOD["M_15"]
        rows = [
            {"timestamp": t, "high": 10200000, "low": 9900000, "close": 10000000}
            for t in range(sched["since"]["M_15"], current + step, step)
            if x.trading(sched, t, step)
        ]
        from xauusd_lib.indicators import volatility_regime

        self.assertEqual(
            volatility_regime(dict(sched, digits=2, bars={"M_15": rows}))["samples"], 20
        )
