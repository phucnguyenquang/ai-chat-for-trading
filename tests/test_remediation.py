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
