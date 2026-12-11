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
        self.assertEqual(by_id["fixture"]["status"], "invalidated")
        self.assertEqual(by_id["fixture"]["triggered_at"], at(11, "08:20"))
        self.assertIn(by_id["fixture"]["outcome"], ("stop", "tp1", "tp2", "open"))
        self.assertEqual(by_id["ambiguous"]["outcome"], "ambiguous_bar")
        self.assertEqual(by_id["ambiguous"]["first_hit_time"], at(11, "08:25"))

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


if __name__ == "__main__":
    unittest.main()
