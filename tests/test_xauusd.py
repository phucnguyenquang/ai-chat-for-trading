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
            self.assertEqual(json.loads(base.read_text()), old)


if __name__ == "__main__":
    unittest.main()
