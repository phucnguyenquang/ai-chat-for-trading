import copy
import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_xauusd import request, x
from xauusd_lib.reconcile import import_legacy


class SnapshotTests(unittest.TestCase):
    def test_cutoff_and_import(self):
        raw = request("08:15")
        _, s = x.review(raw)
        legacy = {k: v for k, v in s.items() if k not in ("version", "kind")}
        self.assertEqual(
            x.grade_journal(import_legacy(legacy))["setups"][0]["status"], "pending"
        )
        self.assertEqual(
            x.grade_journal(x.review(request("08:20"))[1])["setups"][0]["status"],
            "triggered",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger"
            path.write_text("unchanged")
            for bad in (
                raw,
                legacy,
                dict(s, bars=raw["bars"]),
                dict(s, bars={**s["bars"], "M_5": s["bars"]["M_5"][::-1]}),
            ):
                with self.assertRaises(ValueError):
                    x.record_snapshot_to_ledger(bad, path)
                self.assertEqual(path.read_text(), "unchanged")
            with self.assertRaises(ValueError):
                import_legacy(raw)
            damaged = copy.deepcopy(s)
            damaged["bars"]["H_1"].pop()
            with self.assertRaises(ValueError):
                x.fetch_from(damaged)

    def test_failed_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file"
            for fn in ("os.link", "os.fsync"):
                with (
                    patch(fn, side_effect=OSError(errno.EPERM, "failure")),
                    self.assertRaises((ValueError, OSError)),
                ):
                    x.publish(path, {})
                self.assertEqual(list(path.parent.iterdir()), [])
            x.publish(path, {})
            with self.assertRaises(ValueError):
                x.publish(path, {"changed": True})
            self.assertEqual(path.read_text(), "{}")


class IdentityTests(unittest.TestCase):
    def test_actions(self):
        r = dict(request("08:46"), symbol="XAUUSD.c", symbol_id=7, broker_verified=True)
        r["rules"][0]["plan"]["max_spread"] = 1

        def eligible():
            return x.review(r)[0]["plans"]["fixture"]["quote_ok"]

        for age, allowed in [(60000, True), (60001, False), (-1, False)]:
            r["quote"] = {
                "bid": 10000000,
                "ask": 10001000,
                "timestamp": r["asof"] - age,
                "symbolId": 7,
            }
            self.assertEqual(eligible(), allowed)
        r["quote"]["timestamp"] = r["asof"]
        r["provisional"] = True
        self.assertFalse(eligible())
        for fields in ({"symbolName": "XAUUSD"}, {"symbolId": 8}, {"symbol": "OTHER"}):
            r["quote"] = dict(bid=10000000, ask=10001000, **fields)
            with self.assertRaises(ValueError):
                eligible()
        del r["quote"]
        r["bars"]["M_5"][0]["symbolId"] = 4
        with self.assertRaises(ValueError):
            eligible()

    def test_nested_and_time(self):
        from xauusd_lib.identity import extract_quote
        from xauusd_lib.ingest import _parse_bar_timestamp

        q = {"symbolId": 7, "bid": 1, "ask": 2}
        with self.assertRaises(ValueError):
            extract_quote(q, "XAUUSD")
        for invalid in (
            {"symbol": "bad", "data": q},
            {"prices": [q, q]},
            {"data": q, "result": q},
        ):
            with self.assertRaises(ValueError):
                extract_quote(invalid, "XAUUSD", 7)
        with self.assertRaises(ValueError):
            _parse_bar_timestamp({"time": "2026-12-11T08:00:00"})
        self.assertEqual(
            _parse_bar_timestamp({"time": "2026-12-11T08:00:00+07:00"}),
            x.parse_asof("2026-12-11T01:00:00Z"),
        )


class RevisionTests(unittest.TestCase):
    def test_preserve_and_correct(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "grades"
            s = x.review(request("08:46"))[1]
            x.record_snapshot_to_ledger(s, path)
            evidence = json.loads(path.read_text())["evidence"]
            changed = copy.deepcopy(s)
            changed["bars"]["M_5"][-1]["high"] += 100000
            with self.assertRaises(ValueError):
                x.record_snapshot_to_ledger(changed, path)
            x.record_snapshot_to_ledger(changed, path, corrects=evidence)
            new = x.register_rules(changed, [dict(s["rules"][0], after=s["asof"])])[1]
            x.record_snapshot_to_ledger(new, path)
            self.assertEqual(
                x.summarize_ledger(path)["status_counts"],
                {"triggered": 1, "pending": 1},
            )
            self.assertEqual(x.summarize_ledger(path)["corrected"], 1)
            self.assertEqual(x.record_snapshot_to_ledger(new, path)["upserted"], 0)
            self.assertEqual(x.record_snapshot_to_ledger(changed, path)["upserted"], 0)
            self.assertEqual(x.summarize_ledger(path)["superseded"], 1)
            x.record_snapshot_to_ledger(dict(new, provisional=True), path)
            self.assertEqual(len(x.summarize_ledger(path)["by_source"]), 2)


class ExecutionTests(unittest.TestCase):
    def test_breakeven_and_mirror(self):
        from test_audit import replay

        for sign in (-1, 1):

            def run(bars, sign=sign, **options):
                candles = [(100, 100, 100, 100)]
                for o, h, l, c in bars:
                    candles.append(
                        (
                            100 + o * sign,
                            100 + max(h * sign, l * sign),
                            100 + min(h * sign, l * sign),
                            100 + c * sign,
                        )
                    )
                return replay(
                    candles,
                    direction="long" if sign > 0 else "short",
                    entry=100,
                    stop=100 - 2 * sign,
                    targets=[100 + sign, 100 + 2 * sign],
                    breakeven_after_tp=1,
                    weights=[0.5, 0.5],
                    **options,
                )

            bars = [(0, 1, -1, -1), (1, 2, 1, 2)]
            self.assertEqual(run(bars)["realized_gross_R"], "0.75")
            self.assertEqual(
                run(bars, breakeven_timing="immediate")["realized_gross_R"], "0.25"
            )
            for bar in [(0, 1, -1, 1), (0, 2, -1, 2)]:
                self.assertEqual(
                    run([bar], breakeven_timing="immediate")["outcome"], "ambiguous_bar"
                )
            self.assertEqual(run([(-3, 3, -3, 3)])["realized_gross_R"], "-1.50")

    def test_holding_bounds(self):
        from test_audit import replay

        b = [(100, 100, 100, 100)]
        result = replay(
            b + [(110, 110, 100, 100)],
            entry=100,
            entry_mode="limit",
            stop=99,
            targets=[115],
        )
        self.assertNotIn("mfe_R", result)
        self.assertEqual(result["mfe_R_bounds"], ["0", "10"])
        result = replay(b + [(100, 120, 100, 120)], entry=100, stop=99, targets=[101])
        self.assertEqual(result["mfe_R"], "1.00")


class EligibilityTests(unittest.TestCase):
    def test_eligibility(self):
        from test_audit import replay
        from test_xauusd import at

        trigger = at(11, "08:05")
        candles = [(100, 100, 100, 100), (100, 101, 99, 100)]
        plan = {"entry": 99, "stop": 98, "entry_mode": "limit", "targets": [102]}
        for deadline, status in [
            (trigger, "unfilled"),
            (trigger + 1, "unknown"),
            (trigger + 300000, "filled"),
        ]:
            r = replay(candles, entry_deadline=deadline, **plan)
            self.assertEqual(r["fill_status"], status)
        r = replay(candles, max_spread=0.1, costs={"spread": 0.2})
        self.assertEqual(r["cancel_reason"], "modeled_spread")
        r = replay(candles, max_spread=0.2, costs={"spread": 0.2})
        self.assertEqual(r["spread_evidence"], "modeled")
        future = {
            "spread_history": [
                {"observed": trigger + 1, "timestamp": trigger, "spread": "0.5"}
            ]
        }
        self.assertEqual(
            r, replay(candles, max_spread=0.2, costs={"spread": 0.2}, context=future)
        )
        context = {"blackout_windows": [{"start": trigger + 1, "end": trigger + 60000}]}
        self.assertEqual(
            replay(candles, context=context, **plan)["fill_status"], "unknown"
        )
        self.assertEqual(replay(candles, context=context)["fill_status"], "filled")


class ZoneTests(unittest.TestCase):
    def test_hidden_barrier(self):
        from decimal import Decimal

        pkt, s = x.review(request("09:51"))
        all_zones = x.detect_zones(s, limit=None)["zones"]
        self.assertEqual(len(all_zones), 28)
        z = next(v for v in all_zones if v not in pkt["zones"])
        lo, hi = map(Decimal, z["zone"])
        plan = {
            "direction": "long",
            "entry": str(lo - Decimal("0.01")),
            "stop": str(lo - 1),
            "targets": [str(hi + Decimal("0.01"))],
        }
        r = dict(s["rules"][0], plan=plan, after=s["asof"])
        report, _ = x.register_rules(s, [r])
        self.assertIn(
            z["zone"], report["plan_warnings"]["fixture"]["intervening_zones"]
        )
        self.assertTrue(any(v["reactions"] < v["touches"] for v in all_zones))


class StatisticsTests(unittest.TestCase):
    def test_precision_drawdown_and_ties(self):
        from xauusd_lib.ledger import _bucket_summary

        rows = [
            {
                "id": str(i),
                "status": "triggered",
                "fill_status": "filled",
                "terminal": True,
                "realized_gross_R": str(round(v, 2)),
                "exact_gross_R": str(v),
                "exit_time": i // 2,
            }
            for i, v in enumerate([2, -1, -1, 0.004, 0.004])
        ]
        result = _bucket_summary(rows)
        self.assertEqual(result, _bucket_summary(rows[::-1]))
        self.assertEqual(
            result["gross_performance"],
            {
                "max_losing_streak": 2,
                "max_drawdown_R": "2.00",
                "profit_factor": "1.00",
                "ordered_samples": 5,
            },
        )
        self.assertEqual(result["wins"], 3)
        self.assertEqual(result["total_gross_R"], "0.01")
        self.assertEqual(result["missing_net"], 5)
        self.assertIsNone(
            _bucket_summary(rows[:1])["gross_performance"]["profit_factor"]
        )
        self.assertEqual(
            _bucket_summary(rows[:1])["win_rate_95_wilson"], ["0.2065", "1.0000"]
        )

    def test_migration(self):
        import json

        from xauusd_lib.ledger import migrate_ledger

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "legacy"
            snap = p.with_name("snapshot")
            dest = p.with_name("v2")
            s = x.review(request("08:46"))[1]
            x.publish(snap, s)
            old = {
                "feed": s["feed"],
                "symbol": s["symbol"],
                "session_open": s["session"][1],
                "id": "fixture",
                "asof": s["asof"],
                "status": "pending",
            }
            p.write_text(json.dumps(old) + "\n")
            original = p.read_bytes()
            self.assertEqual(migrate_ledger(p, [])["legacy"], 1)
            self.assertEqual(migrate_ledger(p, [snap])["changes"]["status"], 1)
            self.assertEqual(migrate_ledger(p, [snap], dest)["regraded"], 1)
            self.assertEqual(json.loads(dest.read_text())["legacy_source"], old)
            with self.assertRaises(FileExistsError):
                migrate_ledger(p, [], dest)
            self.assertEqual(original, p.read_bytes())


class SecondPass(unittest.TestCase):
    def test_open_below_entry_before_immediate_activation(self):
        from test_audit import replay

        r = replay(
            [(100, 100, 100, 100), (99, 101, 99, 99)],
            entry=100,
            stop=98,
            targets=[101, 102],
            weights=[0.5, 0.5],
            breakeven_after_tp=1,
            breakeven_timing="immediate",
        )
        self.assertTrue(r["breakeven_exit"])
        self.assertEqual(r["realized_gross_R"], "0.25")

    def test_prior_spread_and_reconnection(self):
        from test_audit import replay
        from test_xauusd import at

        t = at(11, "08:05")
        for age, expected in [(60000, "unfilled"), (60001, "filled")]:
            context = {
                "spread_history": [
                    {"observed": t - 1, "timestamp": t - age, "spread": "0.5"}
                ]
            }
            r = replay(
                [(100, 100, 100, 100)],
                context=context,
                max_spread=0.2,
                costs={"spread": 0.1},
            )
            self.assertEqual(r["fill_status"], expected)
        _, base = x.review(request("08:15"))
        with self.assertRaisesRegex(ValueError, "reconnect"):
            x.review(dict(request("08:20"), reconnected=True), base, fast=True)

    def test_randomized_mirrors_with_spread(self):
        import random

        from test_audit import replay

        rng = random.Random(7007)
        for _ in range(100):
            # Long Bid 100 / Ask 101 mirrors short Bid 101 / Ask 102 around entry 101.
            bars = [(100, 100, 100, 100)]
            for i in range(5):
                lo, hi = rng.randint(95, 100), rng.randint(101, 107)
                bars.append((rng.randint(lo, hi), hi, lo, rng.randint(lo, hi)))
            timing = rng.choice(["next_bar", "immediate"])
            plan = {
                "costs": {"spread": 1, "commission": 0.1},
                "weights": [0.5, 0.5],
                "breakeven_after_tp": 1,
                "breakeven_timing": timing,
            }
            long = replay(bars, entry=101, stop=97, targets=[103, 105], **plan)
            # replay's trigger is fixed at Bid 100, so translate mirrored short prices down one.
            mirrored = [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in bars]
            short = replay(
                mirrored,
                direction="short",
                entry=100,
                stop=104,
                targets=[98, 96],
                **plan,
            )
            for key in (
                "outcome",
                "exit_reason",
                "exact_gross_R",
                "exact_net_R",
                "mfe_R",
                "mae_R",
                "mae_R_bounds",
                "mfe_R_bounds",
            ):
                self.assertEqual(long.get(key), short.get(key), key)

    def test_reaction_count(self):
        r = request("08:15")
        start = r["session"][1]
        for rows in r["bars"].values():
            for bar in rows:
                if bar["timestamp"] == start:
                    bar["high"] = 395000000
        s = x.review(r)[1]
        spike = next(
            z
            for z in x.detect_zones(s, limit=None)["zones"]
            if z["zone"] == ["3950.00", "3950.00"]
        )
        self.assertEqual((len(spike["periods"]), spike["reactions"]), (3, 1))
