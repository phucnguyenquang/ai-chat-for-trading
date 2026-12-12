import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import xauusd as x
from xauusd_lib.journal import _grade

RAW = json.loads((ROOT / "tests/fixtures/xauusd-20261211.json").read_text())


def at(day, hm):
    return int(
        datetime.fromisoformat(f"2026-12-{day:02}T{hm}:00+07:00").timestamp() * 1000
    )


def request(hm, raw=RAW, baseline=None):
    req = {
        "instrument": "XAUUSD",
        "symbol": "XAUUSD",
        "feed": "IC Markets remote",
        "digits": 2,
        "asof": at(11, hm),
        "since": {p: v[0]["timestamp"] for p, v in raw.items()},
        "session": [at(10, "06:00"), at(11, "06:00"), at(12, "06:00")],
        "breaks": [[at(day, "05:00"), at(day, "06:00")] for day in [9, 10, 11]],
        "rules": [
            {
                "id": "fixture",
                "after": at(11, "08:15"),
                "steps": [
                    {
                        "period": "M_5",
                        "all": [["high", ">=", "3665.00"], ["close", "<", "3660.00"]],
                    }
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "3667.00"]]},
                "plan": {
                    "direction": "short",
                    "entry": "3655",
                    "stop": "3659.50",
                    "targets": ["3647.30", "3646.17"],
                },
            }
        ],
    }
    starts = x.fetch_from(baseline) if baseline else req["since"]
    req["bars"] = {
        p: [r.copy() for r in rows if starts[p] <= r["timestamp"] <= req["asof"]]
        for p, rows in raw.items()
    }
    return req


def corrected(trigger=True, invalid=True):
    raw = copy.deepcopy(RAW)
    for p, close, val, enabled in [
        ("M_5", "08:20", 366010000, trigger),
        ("M_5", "08:45", 366690000, invalid),
        ("M_15", "08:45", 366690000, invalid),
    ]:
        if enabled:
            next(r for r in raw[p] if r["timestamp"] + x.PERIOD[p] == at(11, close))[
                "close"
            ] = val
    return raw


class Replay(unittest.TestCase):
    def advance(self, old, hm, raw):
        packet, state = x.review(request(hm, raw, old), old)
        full, reference = x.review(request(hm, raw))
        self.assertEqual(state, reference)
        self.assertEqual(packet["context"], full["context"])
        self.assertEqual(x.events(state, state["rules"][0]), full["events"]["fixture"])
        return packet, state

    def test_clock_and_revisions(self):
        old = x.review(request("08:15"))[1]
        for hm, expected in [
            ("08:19", []),
            ("08:20", ["08:20"]),
            ("08:44", ["08:20"]),
            ("08:46", ["08:20", "08:45"]),
        ]:
            _, old = self.advance(old, hm, RAW)
            self.assertEqual(
                [e[1] for e in x.events(old, old["rules"][0])],
                [at(11, k) for k in expected],
            )
        _, old = self.advance(old, "09:51", RAW)
        change, old = self.advance(old, "09:53", corrected(invalid=False))
        diff = change["events"]["fixture"]
        self.assertEqual([e[1] for e in diff["retract"]], [at(11, "08:20")])
        self.assertEqual([e[1] for e in diff["add"]], [at(11, "08:30")])
        change, old = self.advance(old, "09:53", corrected())
        self.assertEqual(
            [e[1] for e in change["events"]["fixture"]["retract"]], [at(11, "08:45")]
        )
        change, _ = self.advance(old, "09:53", corrected())
        self.assertNotIn("events", change)
        self.assertNotIn("revised_opens", change)

    def test_batch(self):
        old = x.review(request("08:15"))[1]
        pkt, _ = self.advance(old, "08:46", RAW)
        self.assertEqual(
            [e[0] for e in pkt["events"]["fixture"]["add"]],
            ["triggered", "invalidated"],
        )

    def test_missing_revision_window_and_rollover(self):
        old = x.review(request("09:51"))[1]
        req = request("09:53", baseline=old)
        req["bars"]["M_5"] = req["bars"]["M_5"][-2:]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            x.review(req, old)
        req["asof"] = req["session"][2]
        with self.assertRaisesRegex(ValueError, "outside session"):
            x.review(req, old)

    def test_extremes_precision_and_risk(self):
        pkt, _ = x.review(request("09:53"))
        self.assertEqual(
            pkt["plans"]["fixture"], {"risk": "4.50", "gross_R": ["1.71", "1.96"]}
        )
        self.assertEqual(pkt["current"]["low"][0], "3646.17")  # excludes forming M5 low
        self.assertEqual(pkt["prior"]["low"][0], "3681.35")
        self.assertEqual(pkt["M15_TR14_mean"], "12.31")
        for args in [
            {"direction": "long", "entry": 3, "stop": 4, "targets": [5]},
            {"direction": "short", "entry": "3.333", "stop": 4, "targets": [2]},
        ]:
            with self.assertRaises(ValueError):
                x.risk(args, 2)
        r = request("09:53")
        r["bars"]["M_5"][0]["close"] += 1
        with self.assertRaisesRegex(ValueError, "precision"):
            x.review(r)

    def test_activation_and_simultaneous_cancellation(self):
        r = request("08:46")
        rule = r["rules"][0]
        rule["steps"] *= 2
        p, _ = x.review(r)
        self.assertEqual(
            [e[0] for e in p["events"]["fixture"]], ["step", "triggered", "invalidated"]
        )
        rule["invalid"] = rule["steps"][0]
        p, _ = x.review(r)
        self.assertEqual([e[0] for e in p["events"]["fixture"]], ["invalidated"])

    def test_duplicates_gaps_feed_and_retry(self):
        old = x.review(request("09:51"))[1]
        req = request("09:53", baseline=old)
        rows = req["bars"]["M_5"]
        rows.append(dict(rows[0]))
        first = x.review(req, old)
        self.assertEqual(first, x.review(req, old))
        rows[-1]["close"] += 1000
        with self.assertRaisesRegex(ValueError, "conflicting duplicate"):
            x.review(req, old)
        req = request("09:53", baseline=old)
        req["feed"] = "another feed"
        with self.assertRaisesRegex(ValueError, "feed changed"):
            x.review(req, old)
        req = request("09:53")
        req["breaks"] = []
        with self.assertRaisesRegex(ValueError, "incomplete"):
            x.review(req)

    def test_context_replay_with_corrected_history(self):
        # Synthetic trading sessions, including a one-hour shift of the open.
        day = 24 * x.PERIOD["H_1"]
        current = 21 * day
        starts = [i * day + (x.PERIOD["H_1"] if i < 10 else 0) for i in range(1, 21)]
        req = {
            "feed": "fixture",
            "symbol": "XAUUSD",
            "instrument": "XAUUSD",
            "digits": 2,
            "rules": [],
            "breaks": [],
            "asof": current + x.PERIOD["H_1"],
            "session": [starts[-1], current, current + day],
            "comparison_sessions": [[t, t + 23 * x.PERIOD["H_1"]] for t in starts],
            "since": {"H_1": starts[-1], "M_15": starts[0], "M_5": starts[-1]},
            "bars": {},
        }
        offset = 3 * x.PERIOD["M_15"]
        prior_slots = {t + offset: i for i, t in enumerate(starts, 1)}
        for p, step in x.PERIOD.items():
            rows = []
            for t in range(req["since"][p], req["asof"] + step, step):
                row = dict.fromkeys(x.FIELDS, 100 * x.SCALE)
                row["timestamp"] = t
                if p == "M_15":
                    row["volume"] = prior_slots.get(t, 21)
                rows.append(row)
            req["bars"][p] = rows
        packet, old = x.review(req)
        rv = packet["context"]["M15_relative_tick_volume"]
        self.assertEqual(
            (rv["samples"], rv["median"], rv["ratio"]), (20, "10.5", "2.00")
        )
        profile = packet["context"]["prior_M5_time_price_profile"]
        self.assertEqual(profile["poc_band"], ["100.00", "101.00"])
        self.assertEqual(profile["total_touches"], 288)

        # Correct a prior slot and prior M5 ranges, then compare both real paths.
        for r in req["bars"]["M_15"]:
            if r["timestamp"] == starts[0] + offset:
                r["volume"] = 30
        for r in req["bars"]["M_5"]:
            if r["timestamp"] < current:
                r["high"] = 101 * x.SCALE
        starts_to_fetch = x.fetch_from(old)
        inc = dict(
            req,
            bars={
                p: [r for r in rows if r["timestamp"] >= starts_to_fetch[p]]
                for p, rows in req["bars"].items()
            },
        )
        update, state = x.review(inc, old)
        full, reference = x.review(req)
        self.assertEqual(update["context"], full["context"])
        self.assertEqual(state, reference)
        self.assertEqual(full["context"]["M15_relative_tick_volume"]["median"], "11.5")
        profile = full["context"]["prior_M5_time_price_profile"]
        self.assertEqual(
            (profile["poc_band"], profile["value_area"]),
            (["100.00", "101.00"], ["100.00", "102.00"]),
        )
        row = next(
            r for r in req["bars"]["M_15"] if r["timestamp"] == starts[0] + offset
        )
        del row["volume"]
        self.assertEqual(
            x.review(req)[0]["context"]["M15_relative_tick_volume"]["samples"], 19
        )
        for r in req["bars"]["M_15"]:
            r["volume"] = 0
        self.assertEqual(
            x.review(req)[0]["context"]["M15_relative_tick_volume"]["unavailable"],
            "zero comparison median",
        )

    def test_ema_seed_and_precision(self):
        rows = [
            {"timestamp": i * x.PERIOD["H_1"], "close": (100 + i) * x.SCALE}
            for i in range(21)
        ]

        def ema(count):
            return x.hourly_ema20({"bars": {"H_1": rows[:count]}, "digits": 2})

        self.assertIn("unavailable", ema(19))
        self.assertEqual(ema(20)["value"], "109.50")
        self.assertIsNone(ema(20)["slope"])
        self.assertEqual(
            (ema(21)["value"], ema(21)["slope"], ema(21)["close_position"]),
            ("110.50", "rising", "above"),
        )

    def test_session_vwap_and_corrected_indicator_replay(self):
        raw = copy.deepcopy(RAW)
        current = at(11, "06:00")
        key = "session_M5_tick_weighted_VWAP_estimate"
        rows = [r for r in raw["M_5"] if r["timestamp"] >= current]
        for r in rows:
            r.update(dict.fromkeys(x.FIELDS, 100 * x.SCALE), volume=0)
        rows[0].update(high=106 * x.SCALE, volume=1)  # Typical price 102
        rows[1].update(high=109 * x.SCALE, volume=3)  # Typical price 103
        for hm, expected in [("06:04", None), ("06:05", "102.00"), ("06:11", "102.75")]:
            packet, _ = x.review(request(hm, raw))
            self.assertEqual(packet["context"][key].get("value"), expected)
        packet, old = x.review(request("08:15", raw))
        ema_before = packet["context"]["H1_EMA20"]["value"]
        # Correct the EMA seed and the first M5 tick count before the update overlap.
        first = raw["H_1"][0]
        first["high"] += 100 * x.SCALE
        first["close"] = first["high"]
        rows[0]["volume"] = 3
        update, _ = self.advance(old, "08:19", raw)
        self.assertNotEqual(update["context"]["H1_EMA20"]["value"], ema_before)
        self.assertEqual(update["context"][key]["value"], "102.50")
        del rows[0]["volume"]
        self.assertIn("unavailable", self.advance(old, "08:19", raw)[0]["context"][key])
        rows[0]["volume"] = rows[1]["volume"] = 0
        self.assertIn("unavailable", x.review(request("08:19", raw))[0]["context"][key])

    def test_volatility_refetches_history_before_both_sessions(self):
        def short_sessions(raw, baseline=None):
            req = request("09:53", raw, baseline)
            req.update(
                session=[at(11, "08:30"), at(11, "09:00"), at(11, "10:00")], rules=[]
            )
            return req

        initial, old = x.review(short_sessions(RAW))
        raw = copy.deepcopy(RAW)
        revised = next(r for r in raw["M_15"] if r["timestamp"] == at(11, "07:30"))
        revised["high"] += 14 * x.SCALE
        for period, hm in [("M_5", "07:30"), ("H_1", "07:00")]:
            row = next(r for r in raw[period] if r["timestamp"] == at(11, hm))
            row["high"] = max(row["high"], revised["high"])
        update, state = x.review(short_sessions(raw, old), old)
        full, reference = x.review(short_sessions(raw))
        self.assertEqual(initial["M15_TR14_mean"], "12.31")
        self.assertEqual(update["M15_TR14_mean"], "13.31")
        self.assertEqual(update["M15_TR14_mean"], full["M15_TR14_mean"])
        self.assertEqual(x.summary(state), x.summary(reference))
        self.assertEqual(update["context"], full["context"])

    def test_revised_prior_session_extremes(self):
        baseline, old = x.review(request("09:51"))
        raw = copy.deepcopy(RAW)
        for period, hm in [("M_15", "23:30"), ("H_1", "23:00")]:
            row = next(r for r in raw[period] if r["timestamp"] == at(10, hm))
            row["high"] = 4000 * x.SCALE
        # M5 history begins mid-session. A correction there must also be replayed.
        raw["M_5"][0]["low"] = 3500 * x.SCALE
        update, _ = self.advance(old, "09:53", raw)
        self.assertEqual(baseline["prior"]["high"][0], "3842.85")
        self.assertEqual(update["prior"]["high"], ["4000.00", "M_15", at(10, "23:30")])
        self.assertEqual(
            update["prior"]["low"], ["3500.00", "M_5", raw["M_5"][0]["timestamp"]]
        )

    def test_m5_coverage_skips_only_verified_closures(self):
        for idx, key in [
            (0, "prior_M5_time_price_profile"),
            (1, "session_M5_tick_weighted_VWAP_estimate"),
        ]:
            with self.subTest(indicator=key):
                req = request("09:53")
                req["session"][:2] = (
                    [at(11, "05:00"), at(11, "08:00")]
                    if idx == 0
                    else [at(10, "06:00"), at(11, "05:00")]
                )
                req["since"]["M_5"] = at(11, "05:00")
                expected = x.review(req)[0]["context"][key]
                self.assertNotIn("unavailable", expected)
                req["since"]["M_5"] = at(11, "06:00")
                self.assertEqual(x.review(req)[0]["context"][key], expected)
                req["since"]["M_5"] = at(11, "06:05")
                self.assertIn("unavailable", x.review(req)[0]["context"][key])

    def test_malformed_plans_rejected_before_reporting_r(self):
        for overrides in [{"targets": value} for value in ("23", {}, [], None)] + [
            {"stop": 0},
            {"entry": -1, "stop": -2},
            {"direction": "short", "stop": 2, "targets": [0]},
        ]:
            with self.subTest(overrides=overrides):
                req = request("09:53")
                req["rules"][0]["plan"] = {
                    "direction": "long",
                    "entry": 1,
                    "stop": "0.50",
                    "targets": [2],
                    **overrides,
                }
                with self.assertRaises(ValueError):
                    x.review(req)

    def test_cli_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            def run(*args):
                return subprocess.run(
                    [sys.executable, ROOT / "scripts/xauusd.py", *args],
                    check=False,
                    capture_output=True,
                    text=True,
                )

            req, base = d / "input", d / "snapshot"
            req.write_text(json.dumps(request("09:51")))
            self.assertEqual(run("check", req, "--save", base).returncode, 0)
            old = json.loads(base.read_text())
            detail = run(
                "evidence",
                base,
                "--period",
                "M_5",
                "--from-ms",
                str(at(11, "08:15")),
                "--to-ms",
                str(at(11, "08:20")),
            )
            self.assertEqual(json.loads(detail.stdout)[0][-1], "3658.10")
            self.assertEqual(json.loads(run("window", base).stdout), x.fetch_from(old))
            req.write_text(json.dumps(request("09:53", baseline=old)))
            p = run("update", req, "--baseline", base, "--save", d / "next")
            self.assertEqual(json.loads(p.stdout)["new"], dict.fromkeys(x.PERIOD, 0))
            self.assertNotEqual(
                run("update", req, "--baseline", base, "--save", base).returncode, 0
            )
            req.write_text(json.dumps(request("09:53")))
            full = json.loads(run("check", req).stdout)
            self.assertEqual(json.loads(p.stdout)["context"], full["context"])
            self.assertEqual(json.loads(base.read_text()), old)

    def test_decimal_feed_and_provisional_flag(self):
        int_req = request("09:51")
        dec_req = copy.deepcopy(int_req)
        dec_req["price_format"] = "decimal"
        dec_req["provisional"] = True
        for rows in dec_req["bars"].values():
            for r in rows:
                for k in x.FIELDS:
                    r[k] = x.fmt(x.Decimal(r[k]) / x.SCALE, 2)
        int_pkt, int_state = x.review(int_req)
        dec_pkt, dec_state = x.review(dec_req)
        self.assertNotIn("provisional", int_pkt)
        self.assertTrue(dec_pkt["provisional"])
        self.assertEqual(dec_state["bars"], int_state["bars"])
        self.assertEqual(dec_pkt["context"], int_pkt["context"])
        self.assertEqual(dec_pkt["zones"], int_pkt["zones"])
        # Update with matching decimal format succeeds; switching format or provisional fails.
        upd = copy.deepcopy(request("09:53", baseline=dec_state))
        upd["price_format"] = "decimal"
        upd["provisional"] = True
        for rows in upd["bars"].values():
            for r in rows:
                for k in x.FIELDS:
                    r[k] = x.fmt(x.Decimal(r[k]) / x.SCALE, 2)
        upd_pkt, _ = x.review(upd, dec_state)
        self.assertTrue(upd_pkt["provisional"])
        bad_fmt = copy.deepcopy(upd)
        bad_fmt["price_format"] = "ctrader_int"
        with self.assertRaisesRegex(ValueError, "price_format changed"):
            x.review(bad_fmt, dec_state)
        bad_prov = copy.deepcopy(upd)
        bad_prov["provisional"] = False
        with self.assertRaisesRegex(ValueError, "provisional changed"):
            x.review(bad_prov, dec_state)
        # Reject excessive precision or boolean prices on decimal feeds.
        bad_prec = copy.deepcopy(dec_req)
        bad_prec["bars"]["M_5"][0]["close"] = "3650.123"
        with self.assertRaisesRegex(ValueError, "precision"):
            x.review(bad_prec)
        bad_bool = copy.deepcopy(dec_req)
        bad_bool["bars"]["M_5"][0]["close"] = True
        with self.assertRaisesRegex(ValueError, "decimal"):
            x.review(bad_bool)

    def test_stage_invalidation_expiry_and_field_predicates(self):
        # 1. Stage-specific invalidation: step 0 triggers, then step 1's invalid cancels failed retest.
        r = request("08:46")
        r["rules"] = [
            {
                "id": "bo_retest",
                "after": at(11, "08:15"),
                "steps": [
                    {
                        "period": "M_5",
                        "all": [["high", ">=", "3665.00"], ["close", "<", "open"]],
                    },
                    {
                        "period": "M_5",
                        "all": [["low", "<=", "3600.00"]],
                        "invalid": {
                            "period": "M_5",
                            "all": [["close", ">", "open"]],
                        },
                    },
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
            }
        ]
        pkt, _ = x.review(r)
        evs = pkt["events"]["bo_retest"]
        self.assertEqual([e[0] for e in evs], ["step", "invalidated"])
        self.assertEqual(evs[0][1], at(11, "08:20"))
        self.assertIn("open", evs[0][3])
        self.assertIn("close", evs[0][3])
        self.assertEqual(evs[1][2], "M_5")

        # 2. Time expiry: pending setup expires at expires_at, does not expire if already triggered.
        r_exp = request("08:46")
        r_exp["rules"] = [
            {
                "id": "never_hits",
                "after": at(11, "08:15"),
                "expires_at": at(11, "08:30"),
                "steps": [{"period": "M_5", "all": [["close", "<", "3000.00"]]}],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
            },
            {
                "id": "triggers_before_expiry",
                "after": at(11, "08:15"),
                "expires_at": at(11, "08:30"),
                "steps": [
                    {
                        "period": "M_5",
                        "all": [["high", ">=", "3665.00"], ["close", "<", "3660.00"]],
                    }
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
            },
        ]
        pkt_exp, _ = x.review(r_exp)
        self.assertEqual(
            pkt_exp["events"]["never_hits"], [["expired", at(11, "08:30"), None, {}]]
        )
        self.assertEqual(
            [e[0] for e in pkt_exp["events"]["triggers_before_expiry"]], ["triggered"]
        )
        # Before expiry, pending setup has not expired yet.
        r_early = copy.deepcopy(r_exp)
        r_early["asof"] = at(11, "08:25")
        self.assertEqual(x.review(r_early)[0]["events"]["never_hits"], [])

    def test_zones_detection_and_cli(self):
        pkt, state = x.review(request("09:53"))
        self.assertEqual(pkt["zone_tolerance"], "2.46")
        self.assertTrue(pkt["zones"])
        self.assertLessEqual(len(pkt["zones"]), 10)
        # Zones must be ordered highest to lowest by midpoint.
        mids = [
            (x.Decimal(z["zone"][0]) + x.Decimal(z["zone"][1])) / 2
            for z in pkt["zones"]
        ]
        self.assertEqual(mids, sorted(mids, reverse=True))
        for z in pkt["zones"]:
            self.assertLessEqual(
                x.Decimal(z["zone"][1]) - x.Decimal(z["zone"][0]),
                x.Decimal(pkt["zone_tolerance"]) * 2,
            )
            self.assertTrue(z["touches"] >= 2 or "H_1" in z["periods"])
        # Standalone CLI mode matches check output.
        self.assertEqual(
            x.detect_zones(state),
            {"tolerance": pkt["zone_tolerance"], "zones": pkt["zones"]},
        )

    def test_net_r_and_position_sizing(self):
        plan = {
            "direction": "short",
            "entry": "3655.00",
            "stop": "3659.50",
            "targets": ["3647.30", "3646.17"],
            "costs": {"spread": "0.12", "commission": "0.07", "slippage": "0.05"},
        }
        r = x.risk(plan, 2)
        self.assertEqual(r["risk"], "4.50")
        self.assertEqual(r["gross_R"], ["1.71", "1.96"])
        self.assertEqual(r["cost"], "0.24")
        self.assertEqual(r["net_risk"], "4.74")
        self.assertEqual(r["net_R"], ["1.57", "1.81"])

        sized = x.position_size(
            {
                "digits": 2,
                "direction": "short",
                "entry": "3655.00",
                "stop": "3659.50",
                "balance": "10000",
                "risk_pct": "1.0",
                "contract_size": "100",
                "lot_step": "0.01",
                "min_lot": "0.01",
                "max_lot": "50.00",
                "costs": {"spread": "0.12", "commission": "0.08"},
            }
        )
        # Budget = 100, risk_per_oz = 4.70, 1 lot risk = 470 -> raw = 0.2128 -> floor 0.21
        self.assertEqual(sized["risk_budget"], "100.00")
        self.assertEqual(sized["risk_per_oz"], "4.70")
        self.assertEqual(sized["lots"], "0.21")
        self.assertEqual(sized["actual_risk_amount"], "98.70")
        self.assertNotIn("below_min_lot", sized)

        tiny = x.position_size(
            {
                "digits": 2,
                "direction": "long",
                "entry": "3650.00",
                "stop": "3640.00",
                "risk_amount": "5",
                "contract_size": "100",
                "lot_step": "0.01",
                "min_lot": "0.01",
                "max_lot": "10.00",
            }
        )
        self.assertEqual(tiny["lots"], "0.00")
        self.assertTrue(tiny["below_min_lot"])

    def test_schedule_builder_dst_and_holidays(self):
        # Test winter EST date (2026-12-11 Friday) with Thanksgiving holiday exclusions.
        sched = x.build_schedule(
            {
                "preset": "ic_markets_xauusd",
                "asof": "2026-12-11T13:38:00+07:00",
                "comparison_count": 20,
                "holidays": [
                    {
                        "date": "2026-11-26",
                        "close_hm": "13:00",
                        "exclude_comparison": True,
                    },
                    {
                        "date": "2026-11-27",
                        "close_hm": "13:45",
                        "exclude_comparison": True,
                    },
                ],
            }
        )
        self.assertEqual(sched["session"][0], at(10, "06:00"))
        self.assertEqual(sched["session"][1], at(11, "06:00"))
        # Friday's next session opens Sunday 18:00 NY = Monday 06:00 UTC+7.
        self.assertEqual(sched["session"][2], at(14, "06:00"))
        self.assertEqual(len(sched["comparison_sessions"]), 20)
        # Verify DST spring-forward transition (2026-03-08 US DST starts -> 18:00 EDT = 22:00 UTC = 05:00 UTC+7).
        dst_sched = x.build_schedule(
            {
                "preset": "ic_markets_xauusd",
                "asof": "2026-03-10T10:00:00+07:00",
                "comparison_count": 5,
            }
        )
        # Monday 2026-03-09 session opened Sunday 2026-03-08 18:00 EDT = 2026-03-09 05:00+07.
        mon_open = int(
            datetime.fromisoformat("2026-03-09T05:00:00+07:00").timestamp() * 1000
        )
        tue_open = int(
            datetime.fromisoformat("2026-03-10T05:00:00+07:00").timestamp() * 1000
        )
        self.assertEqual(dst_sched["session"][0], mon_open)
        self.assertEqual(dst_sched["session"][1], tue_open)
        # All breaks and sessions must be M5-aligned and strictly ordered.
        for a, b in dst_sched["breaks"]:
            self.assertLess(a, b)
            self.assertEqual(a % x.PERIOD["M_5"], 0)
            self.assertEqual(b % x.PERIOD["M_5"], 0)

    def test_journal_grading_and_ambiguous_bar(self):
        # Use fixture where setup triggers at 08:20 and later price hits targets or stop.
        req = request("09:53")
        # Add a second rule that triggers at 08:20 with tight TP & SL both inside the next bar -> ambiguous_bar.
        m5_after = next(
            r for r in req["bars"]["M_5"] if r["timestamp"] == at(11, "08:20")
        )
        mid_px = x.fmt(
            x.Decimal(m5_after["high"] + m5_after["low"]) / (2 * x.SCALE), 2
        )
        tight_tp = x.fmt(x.Decimal(m5_after["low"]) / x.SCALE, 2)
        tight_sl = x.fmt(x.Decimal(m5_after["high"]) / x.SCALE, 2)
        req["rules"].append(
            {
                "id": "ambiguous",
                "after": at(11, "08:15"),
                "steps": [
                    {
                        "period": "M_5",
                        "all": [["high", ">=", "3665.00"], ["close", "<", "3660.00"]],
                    }
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
                "plan": {
                    "direction": "short",
                    "entry": mid_px,
                    "stop": tight_sl,
                    "targets": [tight_tp],
                },
            }
        )
        _, state = x.review(req)
        report = x.grade_journal(state)
        by_id = {item["id"]: item for item in report["setups"]}
        self.assertEqual(by_id["fixture"]["status"], "triggered")
        self.assertEqual(by_id["fixture"]["triggered_at"], at(11, "08:20"))
        self.assertEqual(by_id["fixture"]["post_trigger_invalidated_at"], at(11, "08:45"))
        self.assertEqual(by_id["fixture"]["fill_status"], "unfilled")
        self.assertEqual(by_id["fixture"]["outcome"], "unfilled_invalidated")
        self.assertEqual(by_id["ambiguous"]["status"], "triggered")
        self.assertEqual(by_id["ambiguous"]["fill_status"], "filled")
        self.assertEqual(by_id["ambiguous"]["outcome"], "ambiguous_bar")
        self.assertEqual(by_id["ambiguous"]["first_hit_time"], at(11, "08:25"))

        # Verify pre-trigger invalidation still reports status == 'invalidated'.
        pre_inv = request("08:46")
        pre_inv["rules"][0]["steps"][0]["all"] = [["close", "<", "3000.00"]]
        _, pre_state = x.review(pre_inv)
        pre_rep = x.grade_journal(pre_state)
        self.assertEqual(pre_rep["setups"][0]["status"], "invalidated")

    def test_new_cli_subcommands(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            def run(*args):
                return subprocess.run(
                    [sys.executable, ROOT / "scripts/xauusd.py", *args],
                    check=False,
                    capture_output=True,
                    text=True,
                )

            req_path, snap_path = d / "req.json", d / "snap.json"
            req_path.write_text(json.dumps(request("09:53")))
            self.assertEqual(run("check", req_path, "--save", snap_path).returncode, 0)
            z_res = run("zones", snap_path)
            self.assertEqual(z_res.returncode, 0)
            self.assertIn("zones", json.loads(z_res.stdout))
            j_res = run("journal", snap_path)
            self.assertEqual(j_res.returncode, 0)
            self.assertEqual(len(json.loads(j_res.stdout)["setups"]), 1)
            sched_path = d / "sched.json"
            sched_path.write_text(
                json.dumps(
                    {"preset": "ic_markets_xauusd", "asof": "2026-12-11T13:38:00+07:00"}
                )
            )
            s_res = run("schedule", sched_path)
            self.assertEqual(s_res.returncode, 0)
            self.assertEqual(len(json.loads(s_res.stdout)["comparison_sessions"]), 20)
            size_path = d / "size.json"
            size_path.write_text(
                json.dumps(
                    {
                        "digits": 2,
                        "direction": "long",
                        "entry": "3650.00",
                        "stop": "3645.00",
                        "risk_amount": "100",
                        "contract_size": "100",
                        "lot_step": "0.01",
                        "min_lot": "0.01",
                        "max_lot": "10",
                    }
                )
            )
            sz_res = run("size", size_path)
            self.assertEqual(sz_res.returncode, 0)
            self.assertEqual(json.loads(sz_res.stdout)["lots"], "0.20")

    def test_symmetric_zones_anchors_and_scoring(self):
        # Verify symmetric diameter clustering: two pivots 1.80 * tolerance apart merge into one cluster,
        # which previously failed when anchor was pinned to the highest pivot (1.0 * tolerance cap).
        req = request("09:53")
        # Construct controlled synthetic bars with TR14 = 5.00 -> tolerance = 1.00 (diameter <= 2.00).
        base_t = req["session"][0]
        m15_rows = []
        for i in range(-15, 20):
            t = base_t + i * x.PERIOD["M_15"]
            if not x.trading(req, t, x.PERIOD["M_15"]) or t + x.PERIOD["M_15"] > req["asof"]:
                continue
            m15_rows.append(
                {
                    "timestamp": t,
                    "open": 360000000,
                    "high": 360500000,
                    "low": 360000000,
                    "close": 360200000,
                }
            )
        # Inject two 3-bar swing highs on M_15 at 3660.90 and 3659.10 (1.80 USD apart, <= 2 * 1.00 tol)
        # and a third swing high at 3658.40 (2.50 USD below 3660.90 -> must form separate cluster).
        m15_rows[-8]["high"] = 366090000
        m15_rows[-5]["high"] = 365910000
        m15_rows[-2]["high"] = 365840000
        synth_s = {
            "digits": 2,
            "asof": m15_rows[-1]["timestamp"] + x.PERIOD["M_15"],
            "session": [m15_rows[2]["timestamp"], m15_rows[8]["timestamp"], m15_rows[-1]["timestamp"] + 10 * x.PERIOD["M_15"]],
            "breaks": [],
            "bars": {
                "H_1": [],
                "M_15": m15_rows,
                "M_5": [
                    {
                        "timestamp": m15_rows[2]["timestamp"] + j * x.PERIOD["M_5"],
                        "open": 360200000,
                        "high": 360500000,
                        "low": 360000000,
                        "close": 360200000,
                    }
                    for j in range((m15_rows[-1]["timestamp"] + x.PERIOD["M_15"] - m15_rows[2]["timestamp"]) // x.PERIOD["M_5"])
                ],
            },
        }
        z_out = x.detect_zones(synth_s, tr14_mean="5.00")
        self.assertEqual(z_out["tolerance"], "1.00")
        merged = [z for z in z_out["zones"] if z["zone"] == ["3659.10", "3660.90"]]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["role"], "resistance")
        self.assertGreaterEqual(merged[0]["score"], 4)

        # Real fixture zones include role, state, score, and prior.close (PDC).
        pkt, _ = x.review(req)
        self.assertIn("close", pkt["prior"])
        for z in pkt["zones"]:
            self.assertIn(z["role"], ("resistance", "support", "in_zone"))
            self.assertIn(z["state"], ("fresh", "multi_test", "flipped", "testing"))
            self.assertGreater(z["score"], 0)

    def test_journal_bid_ask_spread_partial_tp_and_breakeven(self):
        # Build clean synthetic post-trigger M5 path to verify:
        # 1) Short stop hit on Ask (Bid high 3659.40 + 0.15 spread = 3659.55 >= 3659.50 stop)
        # 2) Long limit missed on Ask (Bid low 3650.00 + 0.20 spread = 3650.20 > 3650.00 limit)
        # 3) Partial TP (50% at TP1 +2R, 50% stopped at breakeven -> +1.00 gross R)
        t0 = at(11, "08:00")
        m5 = [
            # 08:00 trigger bar
            {"timestamp": t0, "open": 365500000, "high": 365600000, "low": 365400000, "close": 365500000},
            # 08:05 fills 3655.00 short & 3655.00 long; Bid high 3659.40, Bid low 3650.00
            {"timestamp": t0 + 300000, "open": 365500000, "high": 365940000, "low": 365450000, "close": 365600000},
            # 08:10 drops to 3651.00 (hits partial_be TP1 at 3651.00; Bid low 3650.00 for long_limit)
            {"timestamp": t0 + 600000, "open": 365600000, "high": 365600000, "low": 365000000, "close": 365150000},
            # 08:15 bounces back to 3655.20 (hits partial_be moved breakeven stop at 3655.00, below initial 3657.00 stop!)
            {"timestamp": t0 + 900000, "open": 365150000, "high": 365520000, "low": 365150000, "close": 365510000},
        ]
        state = {
            "feed": "synthetic",
            "symbol": "XAUUSD",
            "digits": 2,
            "asof": t0 + 1200000,
            "bars": {"H_1": [], "M_15": [], "M_5": m5},
            "rules": [
                {
                    "id": "short_ask_stop",
                    "after": t0,
                    "steps": [{"period": "M_5", "all": [["close", "==", "3655.00"]]}],
                    "invalid": {"period": "M_5", "all": [["close", ">", "4000.00"]]},
                    "plan": {
                        "direction": "short",
                        "entry": "3655.00",
                        "stop": "3659.50",
                        "targets": ["3645.00"],
                        "costs": {"spread": "0.15"},
                    },
                },
                {
                    "id": "long_ask_unfilled",
                    "after": t0,
                    "steps": [{"period": "M_5", "all": [["close", "==", "3655.00"]]}],
                    "invalid": {"period": "M_5", "all": [["close", "<", "3000.00"]]},
                    "plan": {
                        "direction": "long",
                        "entry": "3650.00",
                        "entry_mode": "limit",
                        "stop": "3645.00",
                        "targets": ["3660.00"],
                        "costs": {"spread": "0.20"},
                    },
                },
                {
                    "id": "partial_be",
                    "after": t0,
                    "steps": [{"period": "M_5", "all": [["close", "==", "3655.00"]]}],
                    "invalid": {"period": "M_5", "all": [["close", ">", "4000.00"]]},
                    "plan": {
                        "direction": "short",
                        "entry": "3655.00",
                        "entry_mode": "trigger_close",
                        "stop": "3660.00",
                        "targets": ["3645.00", "3635.00"],
                        "weights": ["0.5", "0.5"],
                        "breakeven_after_tp": 1,
                    },
                },
            ],
        }
        # Adjust 08:10 low to 3645.00 so partial_be hits TP1 (+2.0R on 50%), while long_ask_unfilled entry is 3644.90 (Bid low 3645.00 + 0.20 = 3645.20 > 3644.90).
        m5[2]["low"] = 364500000
        state["rules"][1]["plan"]["entry"] = "3644.90"
        state["rules"][1]["plan"]["stop"] = "3640.00"

        graded = {r["id"]: r for r in _grade(state)["setups"]}
        self.assertEqual(graded["short_ask_stop"]["outcome"], "stop")
        self.assertEqual(graded["short_ask_stop"]["execution_basis"], "bid_ask_spread")
        self.assertEqual(graded["long_ask_unfilled"]["fill_status"], "unfilled")
        self.assertEqual(graded["long_ask_unfilled"]["outcome"], "unfilled")
        self.assertEqual(graded["partial_be"]["outcome"], "tp1")
        self.assertTrue(graded["partial_be"]["breakeven_exit"])
        # 50% * (+2.0R) + 50% * (0.0R at breakeven) = +1.00R
        self.assertEqual(graded["partial_be"]["realized_gross_R"], "1.00")

    def test_candle_anatomy_within_bars_blackout_and_quote_gate(self):
        req = request("09:05")
        req["quote"] = {"bid": 365789000, "ask": 365801000, "timestamp": at(11, "09:04")}
        req["blackout_windows"] = [
            {"start": at(11, "08:18"), "end": at(11, "08:22"), "label": "Fed Speech"}
        ]
        req["rules"] = [
            # Blocked by Fed Speech blackout at 08:20
            {
                "id": "news_blocked",
                "after": at(11, "08:15"),
                "steps": [
                    {
                        "period": "M_5",
                        "all": [
                            ["upper_wick_ratio", ">=", "0.20"],
                            ["close", "<", "open"],
                        ],
                    }
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
                "plan": {
                    "direction": "short",
                    "entry": "3655.00",
                    "stop": "3660.00",
                    "targets": ["3645.00"],
                    "max_spread": "0.10",
                },
            },
            # Same-bar 2-step trigger using allow_same_bar + any + prev_low after blackout ends
            {
                "id": "same_bar_retest",
                "after": at(11, "08:45"),
                "steps": [
                    {"period": "M_5", "any": [["high", ">=", "3668.00"], ["low", "<=", "3659.00"]]},
                    {
                        "period": "M_5",
                        "within_bars": 1,
                        "allow_same_bar": True,
                        "all": [["close", "<", "prev_close"], ["body_ratio", ">=", "0.10"]],
                    },
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
            },
            # Step 1 expires after within_bars=1 fails to match
            {
                "id": "within_bars_timeout",
                "after": at(11, "08:45"),
                "steps": [
                    {"period": "M_5", "all": [["low", "<=", "3659.00"]]},
                    {"period": "M_5", "within_bars": 1, "all": [["close", "<", "3500.00"]]},
                ],
                "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
            },
        ]
        pkt, state = x.review(req)
        self.assertEqual(pkt["quote"]["spread"], "0.12")
        self.assertFalse(pkt["plans"]["news_blocked"]["spread_ok"])
        self.assertEqual(pkt["events"]["news_blocked"][0][0], "blocked_by_news")
        self.assertEqual(pkt["events"]["news_blocked"][0][3]["blackout"], "Fed Speech")
        self.assertEqual(
            [e[0] for e in pkt["events"]["same_bar_retest"]], ["step", "triggered"]
        )
        # Both steps matched on the exact same 08:45->08:50 M5 bar!
        self.assertEqual(
            pkt["events"]["same_bar_retest"][0][1],
            pkt["events"]["same_bar_retest"][1][1],
        )
        self.assertEqual(
            [e[0] for e in pkt["events"]["within_bars_timeout"]], ["step", "expired"]
        )
        self.assertEqual(
            x.grade_journal(state)["setups"][0]["status"], "blocked_by_news"
        )

    def test_killzones_regime_auto_profile_and_fast_window(self):
        # 1. Verify killzones on real IC Markets fixture
        req = request("09:53")
        pkt, _ = x.review(req)
        kz = pkt["context"]["killzones"]
        self.assertEqual(kz["active"], "asia")  # 09:53 UTC+7 = 21:53 EST (Asia session)
        self.assertIn("asia", kz["ranges"])

        # 2. Verify 20-session M15_TR14_regime, auto profile_step, and >90% M15 bar reduction with fast_window
        day = 24 * x.PERIOD["H_1"]
        current = 22 * day
        starts = [i * day for i in range(1, 21)]
        full_req = {
            "feed": "fixture",
            "symbol": "XAUUSD",
            "instrument": "XAUUSD",
            "digits": 2,
            "profile_step": "auto",
            "rules": [],
            "breaks": [],
            "asof": current + 4 * x.PERIOD["H_1"],
            "session": [21 * day, current, current + day],
            "comparison_sessions": [[t, t + 23 * x.PERIOD["H_1"]] for t in starts],
            "since": {"H_1": 21 * day, "M_15": starts[0] - 4 * x.PERIOD["H_1"], "M_5": 21 * day},
            "bars": {},
        }
        for p, step in x.PERIOD.items():
            rows = []
            for t in range(full_req["since"][p], full_req["asof"], step):
                # Prior session has $120 range (-> auto profile step $5.00), earlier comparison sessions $10, current session $30
                if 21 * day <= t < current:
                    rng = 120 * x.SCALE
                elif t >= current:
                    rng = 30 * x.SCALE
                else:
                    rng = 10 * x.SCALE
                row = {
                    "timestamp": t,
                    "open": 3600 * x.SCALE,
                    "high": (3600 * x.SCALE) + rng,
                    "low": 3600 * x.SCALE,
                    "close": 3600 * x.SCALE + (rng // 2),
                }
                if p in ("M_15", "M_5"):
                    row["volume"] = 100
                rows.append(row)
            full_req["bars"][p] = rows

        base_pkt, base_state = x.review(full_req)
        self.assertEqual(base_pkt["context"]["prior_M5_time_price_profile"]["step"], "5.00")
        reg = base_pkt["context"]["M15_TR14_regime"]
        self.assertEqual(reg["samples"], 20)
        self.assertEqual(reg["regime"], "expanded")
        self.assertEqual(reg["ratio"], "3.00")

        full_win = x.fetch_from(base_state, fast=False)
        fast_win = x.fetch_from(base_state, fast=True)
        # Advance 15 minutes
        next_asof = full_req["asof"] + x.PERIOD["M_15"]
        next_full = copy.deepcopy(full_req)
        next_full["asof"] = next_asof
        for p, step in x.PERIOD.items():
            for t in range(full_req["asof"], next_asof, step):
                if t % step == 0 and t + step <= next_asof:
                    row = {
                        "timestamp": t,
                        "open": 3600 * x.SCALE,
                        "high": 3630 * x.SCALE,
                        "low": 3600 * x.SCALE,
                        "close": 3615 * x.SCALE,
                        "volume": 100,
                    }
                    if p == "H_1":
                        del row["volume"]
                    next_full["bars"][p].append(row)

        fast_m15_bars = [
            r for r in next_full["bars"]["M_15"] if r["timestamp"] >= fast_win["M_15"]
        ]
        full_m15_bars = [
            r for r in next_full["bars"]["M_15"] if r["timestamp"] >= full_win["M_15"]
        ]
        # Fast window fetches >90% fewer M15 bars!
        self.assertLess(len(fast_m15_bars), len(full_m15_bars) * 0.10)

        fast_inc = copy.deepcopy(next_full)
        fast_inc["bars"] = {
            p: [r for r in rows if r["timestamp"] >= fast_win[p]]
            for p, rows in next_full["bars"].items()
        }
        upd_pkt, upd_state = x.review(fast_inc, base_state, fast=True)
        ref_pkt, ref_state = x.review(next_full)
        self.assertEqual(upd_state, ref_state)
        self.assertEqual(upd_pkt["context"], ref_pkt["context"])

    def test_ingest_structured_errors_schema_and_ledger_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            def run(*args):
                return subprocess.run(
                    [sys.executable, ROOT / "scripts/xauusd.py", *args],
                    check=False,
                    capture_output=True,
                    text=True,
                )

            # 1. Schema CLI
            sch_res = run("schema", "--target", "check")
            self.assertEqual(sch_res.returncode, 0)
            self.assertEqual(json.loads(sch_res.stdout)["properties"]["instrument"]["const"], "XAUUSD")

            # 2. Structured JSON error with exact missing_opens on stderr
            bad_req = request("09:53")
            dropped_ts = bad_req["bars"]["M_5"].pop(5)["timestamp"]
            bad_path = d / "bad.json"
            bad_path.write_text(json.dumps(bad_req))
            err_res = run("check", bad_path)
            self.assertNotEqual(err_res.returncode, 0)
            err_json = json.loads(err_res.stderr)
            self.assertEqual(err_json["error_code"], "INCOMPLETE_BARS")
            self.assertEqual(err_json["details"]["period"], "M_5")
            self.assertIn(dropped_ts, err_json["details"]["missing_opens"])

            # 3. Direct ingest of raw cTrader delta trendbars + paginated chunks + raw spot quote
            full_req = request("09:53")
            for p in x.PERIOD:
                # Convert M_5 into cTrader delta trendbars across 2 overlapping pages!
                if p == "M_5":
                    delta_bars = [
                        {
                            "utcTimestampInMinutes": r["timestamp"] // 60000,
                            "low": r["low"],
                            "deltaOpen": r["open"] - r["low"],
                            "deltaHigh": r["high"] - r["low"],
                            "deltaClose": r["close"] - r["low"],
                            "volume": r.get("volume", 10),
                        }
                        for r in RAW["M_5"]
                    ]
                    mid = len(delta_bars) // 2
                    (d / "m5_p1.json").write_text(json.dumps({"trendbar": delta_bars[: mid + 3]}))
                    (d / "m5_p2.json").write_text(json.dumps({"trendbar": delta_bars[mid:]}))
                else:
                    (d / f"{p}.json").write_text(json.dumps({"bars": RAW[p]}))

            (d / "quote.json").write_text(
                json.dumps({"spot": {"bid": 364850000, "ask": 364862000, "timestamp": at(11, "09:53")}})
            )
            ingest_cfg = {
                "feed": "IC Markets remote",
                "symbol": "XAUUSD",
                "digits": 2,
                "asof": at(11, "09:53"),
                "since": full_req["since"],
                "comparison_sessions": [],
                "schedule_config": {"preset": "ic_markets_xauusd"},
                "bars_files": {
                    "H_1": "H_1.json",
                    "M_15": "M_15.json",
                    "M_5": ["m5_p1.json", "m5_p2.json"],
                },
                "quote_file": "quote.json",
                "rules": [
                    {
                        "id": "short_win",
                        "after": at(11, "08:55"),
                        "steps": [{"period": "M_5", "all": [["high", ">=", "3666.00"]]}],
                        "invalid": {"period": "M_15", "all": [["close", ">", "4000.00"]]},
                        "plan": {
                            "direction": "short",
                            "entry": "3657.15",
                            "entry_mode": "trigger_close",
                            "stop": "3662.15",
                            "targets": ["3647.30"],
                            "costs": {"spread": "0.12", "commission": "0.07"},
                        },
                    }
                ],
            }
            ing_cfg_path = d / "ingest_cfg.json"
            ing_out_path = d / "ingested_req.json"
            snap_path = d / "snap.json"
            ledger_path = d / "journal.jsonl"
            ing_cfg_path.write_text(json.dumps(ingest_cfg))

            ing_res = run("ingest", ing_cfg_path, "--out", ing_out_path)
            self.assertEqual(ing_res.returncode, 0, ing_res.stderr)
            ing_meta = json.loads(ing_res.stdout)
            self.assertEqual(ing_meta["quote"]["spread"], "0.12")

            chk_res = run("check", ing_out_path, "--save", snap_path)
            self.assertEqual(chk_res.returncode, 0, chk_res.stderr)

            # 4. Ledger record (idempotent upsert) + stats
            rec1 = run("ledger", snap_path, "--ledger", ledger_path)
            self.assertEqual(rec1.returncode, 0, rec1.stderr)
            rec2 = run("ledger", snap_path, "--ledger", ledger_path)
            self.assertEqual(rec2.returncode, 0, rec2.stderr)
            self.assertEqual(json.loads(rec2.stdout)["total_records"], 1)

            st_res = run("ledger", "--action", "stats", "--ledger", ledger_path)
            self.assertEqual(st_res.returncode, 0, st_res.stderr)
            stats = json.loads(st_res.stdout)
            self.assertEqual(stats["wins"], 1)
            self.assertEqual(stats["win_rate"], "1.00")
            self.assertIn("expectancy_net_R", stats)
            self.assertIn("asia", stats["by_killzone"])

    def test_audit_edge_cases(self):
        # 1. Reject within_bars / allow_same_bar on first step (step index 0)
        bad_step0 = request("09:53")
        bad_step0["rules"][0]["steps"][0]["within_bars"] = 2
        with self.assertRaisesRegex(ValueError, "after step 1"):
            x.review(bad_step0)

        # 2. Reject mid-session profile_step mutation on update
        r1 = request("09:51")
        r1["profile_step"] = "2.00"
        _, base_s = x.review(r1)
        r2 = request("09:53", baseline=base_s)
        r2["profile_step"] = "1.00"
        with self.assertRaisesRegex(ValueError, "profile_step changed"):
            x.review(r2, base_s)

        # 3. Unweighted multi-TP that hits TP1 then reverses to stop is a full stop in model v2
        t0 = at(11, "08:00")
        unweighted_state = {
            "feed": "synthetic",
            "symbol": "XAUUSD",
            "digits": 2,
            "asof": t0 + 900000,
            "bars": {
                "H_1": [],
                "M_15": [],
                "M_5": [
                    {"timestamp": t0, "open": 365500000, "high": 365600000, "low": 365400000, "close": 365500000},
                    {"timestamp": t0 + 300000, "open": 365500000, "high": 365550000, "low": 364500000, "close": 364600000},
                    {"timestamp": t0 + 600000, "open": 364600000, "high": 366100000, "low": 364600000, "close": 366050000},
                ],
            },
            "rules": [
                {
                    "id": "unweighted_tp1_then_stop",
                    "after": t0,
                    "steps": [{"period": "M_5", "all": [["close", "==", "3655.00"]]}],
                    "invalid": {"period": "M_5", "all": [["close", ">", "4000.00"]]},
                    "plan": {
                        "direction": "short",
                        "entry": "3655.00",
                        "entry_mode": "trigger_close",
                        "stop": "3660.00",
                        "targets": ["3645.00", "3635.00"],
                    },
                }
            ],
        }
        g_item = _grade(unweighted_state)["setups"][0]
        self.assertEqual(g_item["outcome"], "tp1")
        self.assertEqual(g_item["stopped_at"], t0 + 900000)
        self.assertEqual(g_item["realized_gross_R"], "-1.00")
        self.assertEqual(g_item["exit_reason"], "stop")

    def test_register_closed_market_array_ingest_stale_quote_and_plan_warnings(self):
        # 1. Closed-market weekend schedule & review flags (Saturday 2026-12-12 12:00+07)
        sat_sched = x.build_schedule(
            {"preset": "ic_markets_xauusd", "asof": "2026-12-12T12:00:00+07:00"}
        )
        self.assertFalse(sat_sched["market_open"])

        # Early holiday/weekend closure from 09:00+07 onward -> market_open is False & killzones.active == 'closed'
        closed_req = request("09:30")
        closed_req["breaks"].append([at(11, "09:00"), at(12, "06:00")])
        for tf in x.PERIOD:
            closed_req["bars"][tf] = [
                r for r in closed_req["bars"][tf] if r["timestamp"] < at(11, "09:00")
            ]
        closed_pkt, _ = x.review(closed_req)
        self.assertFalse(closed_pkt["market_open"])
        self.assertEqual(closed_pkt["context"]["killzones"]["active"], "closed")
        self.assertFalse(closed_pkt["context"]["killzones"]["rollover_risk"])

        # 2. Stale quote (>60s old during open market) & broker QUOTE_ERROR rejection
        stale_req = request("09:53")
        stale_req["quote"] = {
            "bid": 364850000,
            "ask": 364865000,
            "timestamp": at(11, "09:50"),  # 3 minutes old
        }
        stale_pkt, _ = x.review(stale_req)
        self.assertTrue(stale_pkt["quote"]["stale"])
        with self.assertRaisesRegex(ValueError, "broker quote error"):
            x.normalize_quote({"errorCode": "SYMBOL_NOT_FOUND"}, 2, "ctrader_int", at(11, "09:53"))

        # 3. Conditional zones diff on update: omitted on quiet 09:51->09:53, emitted on active 08:15->08:46
        _, base_quiet = x.review(request("09:51"))
        quiet_upd, _ = x.review(request("09:53", baseline=base_quiet), base_quiet)
        self.assertNotIn("zones", quiet_upd)

        _, base_active = x.review(request("08:15"))
        active_upd, _ = x.review(request("08:46", baseline=base_active), base_active)
        self.assertIn("zones", active_upd)

        # 4. Isolated opening-bar session_high far above all 3-bar pivots becomes a standalone anchored zone
        iso_req = request("08:15")
        open_ts = iso_req["session"][1]
        for tf in ("H_1", "M_15", "M_5"):
            for r in iso_req["bars"][tf]:
                if r["timestamp"] == open_ts:
                    r["high"] = 395000000  # Opening spike far above 3-bar fractals
        iso_zones = x.detect_zones(x.reconcile(iso_req)[0], limit=25)["zones"]
        self.assertTrue(
            any("session_high" in z.get("anchors", []) and z["zone"] == ["3950.00", "3950.00"] for z in iso_zones)
        )

        # 5. CLI two-pass check -> register (anti-backdating + plan_warnings.intervening_zones + mid-session append)
        #    and OHLCV array bar ingestion
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            def run(*args):
                return subprocess.run(
                    [sys.executable, ROOT / "scripts/xauusd.py", *args],
                    check=False,
                    capture_output=True,
                    text=True,
                )

            # Ingest decimal [ts, O, H, L, C, V] array bars
            for p in x.PERIOD:
                arr_rows = [
                    [
                        r["timestamp"],
                        x.fmt(x.Decimal(r["open"]) / x.SCALE, 2),
                        x.fmt(x.Decimal(r["high"]) / x.SCALE, 2),
                        x.fmt(x.Decimal(r["low"]) / x.SCALE, 2),
                        x.fmt(x.Decimal(r["close"]) / x.SCALE, 2),
                        r.get("volume", 15),
                    ]
                    for r in RAW[p]
                ]
                (d / f"{p}_arr.json").write_text(json.dumps(arr_rows))

            base_req = request("09:51")
            ing_cfg = d / "ing_arr.json"
            req_out = d / "req_draft.json"
            draft_snap = d / "draft.json"
            reg_snap = d / "baseline.json"
            next_snap = d / "next.json"
            appended_snap = d / "appended.json"

            ing_cfg.write_text(
                json.dumps(
                    {
                        "feed": "TradingView fallback",
                        "symbol": "OANDA:XAUUSD",
                        "digits": 2,
                        "price_format": "decimal",
                        "provisional": True,
                        "asof": at(11, "09:51"),
                        "since": base_req["since"],
                        "comparison_sessions": [],
                        "schedule_config": {"preset": "ic_markets_xauusd"},
                        "bars_files": {p: f"{p}_arr.json" for p in x.PERIOD},
                    }
                )
            )
            self.assertEqual(run("ingest", ing_cfg, "--out", req_out).returncode, 0)
            chk_res = run("check", req_out, "--save", draft_snap)
            self.assertEqual(chk_res.returncode, 0, chk_res.stderr)

            # Reject backdated rule (after < draft.asof)
            backdated_path = d / "backdated.json"
            backdated_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "backdated",
                            "after": at(11, "08:15"),
                            "steps": [{"period": "M_5", "all": [["close", "<", "3660.00"]]}],
                            "invalid": {"period": "M_15", "all": [["close", ">", "3700.00"]]},
                        }
                    ]
                )
            )
            bd_res = run("register", draft_snap, "--rules", backdated_path, "--save", d / "fail.json")
            self.assertNotEqual(bd_res.returncode, 0)
            self.assertEqual(json.loads(bd_res.stderr)["error_code"], "BACKDATED_RULE")

            # Valid registration at asof with a wide target that crosses intervening resistance zones -> plan_warnings!
            valid_rules_path = d / "valid_rules.json"
            valid_rules_path.write_text(
                json.dumps(
                    {
                        "rules": [
                            {
                                "id": "long_across_zones",
                                "after": at(11, "09:51"),
                                "steps": [{"period": "M_5", "all": [["close", ">", "3650.00"]]}],
                                "invalid": {"period": "M_15", "all": [["close", "<", "3640.00"]]},
                                "plan": {
                                    "direction": "long",
                                    "entry": "3648.00",
                                    "stop": "3643.00",
                                    "targets": ["3700.00"],
                                },
                            }
                        ],
                        "blackout_windows": [
                            {"start": at(11, "21:25"), "end": at(11, "21:55"), "label": "Goolsbee"}
                        ],
                    }
                )
            )
            reg_res = run("register", draft_snap, "--rules", valid_rules_path, "--save", reg_snap)
            self.assertEqual(reg_res.returncode, 0, reg_res.stderr)
            reg_out = json.loads(reg_res.stdout)
            self.assertEqual(reg_out["registered_rules"], ["long_across_zones"])
            self.assertEqual(reg_out["blackout_count"], 1)
            self.assertIn("long_across_zones", reg_out.get("plan_warnings", {}))

            # Advance via ingest + update to 09:53, then append a second mid-session setup via register!
            upd_ing_cfg = d / "upd_ing.json"
            upd_req_out = d / "upd_req.json"
            upd_ing_cfg.write_text(
                json.dumps(
                    {
                        "baseline_file": str(reg_snap),
                        "asof": at(11, "09:53"),
                        "bars_files": {p: f"{p}_arr.json" for p in x.PERIOD},
                    }
                )
            )
            self.assertEqual(run("ingest", upd_ing_cfg, "--out", upd_req_out, "--fast").returncode, 0)
            self.assertEqual(
                run("update", upd_req_out, "--baseline", reg_snap, "--save", next_snap, "--fast").returncode,
                0,
            )

            append_path = d / "append.json"
            append_path.write_text(
                json.dumps(
                    {
                        "append": True,
                        "rules": [
                            {
                                "id": "mid_session_short",
                                "after": at(11, "09:53"),
                                "steps": [{"period": "M_5", "all": [["close", "<", "3646.00"]]}],
                                "invalid": {"period": "M_15", "all": [["close", ">", "3660.00"]]},
                            }
                        ],
                    }
                )
            )
            app_res = run("register", next_snap, "--rules", append_path, "--save", appended_snap)
            self.assertEqual(app_res.returncode, 0, app_res.stderr)
            self.assertEqual(
                json.loads(app_res.stdout)["registered_rules"],
                ["long_across_zones", "mid_session_short"],
            )


if __name__ == "__main__":
    unittest.main()
