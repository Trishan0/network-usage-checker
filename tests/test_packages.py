import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from netusage import alerts, db as database, packages

GB = packages.GB
START = datetime(2026, 3, 1, 9, 7)  # deliberately inside a 15-minute bucket


def at(days=0, hour=12, minute=0):
    day = START.date() + timedelta(days=days)
    return int(datetime(day.year, day.month, day.day, hour, minute).timestamp())


class PackageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = database.connect(Path(tmp.name) / "t.db")
        database.save_connection(self.db, "a", "Dialog 4G", "802-11-wireless")
        database.save_connection(self.db, "b", "Other", "802-11-wireless")

    def use(self, ts, gb, conn="a"):
        database.add_usage(self.db, ts, conn, int(gb * GB), 0)

    def add(self, **more):
        data = {"network": "Dialog 4G", "gb": "10", "starts": START.isoformat(),
                "ends": (START + timedelta(days=30)).isoformat(), **more}
        packages.save(self.db, data, at(3))

    def one(self, now=None):
        return packages.all_statuses(self.db, now or at(3))[0]

    def test_counts_its_network_from_the_start_bucket(self):
        self.use(at(0, 8, 0), 5)      # before activation
        self.use(at(0, 9, 10), 1)     # the bucket holding the activation
        self.use(at(1), 2)
        self.use(at(1), 4, conn="b")
        self.add()
        self.assertEqual((self.one()["used"], self.one()["left"]), (3 * GB, 7 * GB))

    def test_balance_correction_then_more_usage(self):
        self.use(at(1), 2)
        self.add(left_gb="4")
        self.assertEqual(self.one()["left"], 4 * GB)
        self.use(at(2), 1)
        self.assertEqual(self.one()["left"], 3 * GB)

    def test_night_quota_crosses_midnight_and_overflows(self):
        self.use(at(1, 23), 2)
        self.use(at(2, 3), 2)
        self.use(at(2, 12), 1)
        self.add(night_gb="3", night_from="22", night_to="6")
        item = self.one()
        self.assertEqual(item["night_left"], 0)
        self.assertEqual(item["used"], 2 * GB)  # 1 by day and 1 over the night quota
        self.add(id=item["id"], night_gb="3", night_from="22", night_to="6",
                 left_gb="5", night_left_gb="1")
        item = self.one()
        self.assertEqual((item["left"], item["night_left"]), (5 * GB, GB))

    def test_merged_names_and_rename(self):
        database.edit_connection(self.db, "b", "Dialog 4G", "")
        self.use(at(1), 1)
        self.use(at(1), 1, conn="b")
        self.add()
        self.assertEqual(self.one()["used"], 2 * GB)
        database.edit_connection(self.db, "b", "", "")
        database.edit_connection(self.db, "a", "Home", "")
        self.assertEqual((self.one()["network"], self.one()["used"]), ("Home", GB))

    def test_forecast_and_expiry(self):
        self.use(at(1), 6)
        self.add()
        item = self.one()
        self.assertTrue(item["short"])
        self.assertLess(item["runs_out"], item["ends"])
        self.assertIsNone(self.one(at(0, 18))["runs_out"])  # too early to tell
        ended = self.one(at(40))
        self.assertEqual((ended["state"], ended["runs_out"]), ("ended", None))

    def test_overlaps_and_bad_input_are_refused(self):
        self.add()
        with self.assertRaises(ValueError):
            self.add()
        later = START + timedelta(days=30)
        self.add(starts=later.isoformat(), ends=(later + timedelta(days=30)).isoformat())
        for bad in ({"network": "Nobody"}, {"gb": "0"}, {"gb": "inf"},
                    {"ends": START.isoformat()}, {"left_gb": "11"}):
            with self.assertRaises(ValueError, msg=bad):
                self.add(network=bad.pop("network", "Other"), **bad)

    def test_alerts_fire_once_and_not_after_expiry(self):
        sent = []
        check = lambda now: alerts.check_packages(
            self.db, now, lambda title, *_: sent.append(title))
        self.use(at(1), 8.5)
        self.add()
        check(at(3))
        check(at(3))
        self.assertEqual(len(sent), 1)
        self.use(at(4), 2)
        check(at(5))
        check(at(5))
        self.assertEqual(len(sent), 2)
        check(at(40))
        self.assertEqual(len(sent), 2)

    def test_expiry_warning(self):
        sent = []
        self.add()
        for _ in range(2):
            alerts.check_packages(self.db, at(29, 20),
                                  lambda title, *_: sent.append(title))
        self.assertEqual(len(sent), 1)
