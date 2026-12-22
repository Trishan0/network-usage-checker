import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from appmon import netusage_apps as monitor
from netusage import db as database, weekly

GB = 1024 ** 3
MONDAY = date(2026, 3, 16)  # "today"; the week summarised starts on the 9th


def at(day, hour=12):
    return int(datetime(2026, 3, day, hour).timestamp())


class WeeklyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t.db"
        self.apps = str(Path(tmp.name) / "apps.db")
        self.db = database.connect(self.path)
        database.save_connection(self.db, "a", "Home", "802-11-wireless")
        self.sent = []

    def use(self, day, gb):
        database.add_usage(self.db, at(day), "a", int(gb * GB), 0)

    def summary(self):
        return weekly.summary(self.db, MONDAY, self.apps)

    def test_total_change_and_apps(self):
        self.use(2, 4)
        self.use(9, 3)
        self.use(15, 2)
        source = monitor.open_db(self.apps)
        monitor.store(source, at(9, 1), [("big", 0, GB, 0), ("nas", 1, 9 * GB, 0)])
        source.close()
        data = self.summary()
        self.assertEqual((data["total"], data["change"], data["network"]), (5 * GB, 25, "Home"))
        self.assertEqual([a["name"] for a in data["apps"]], ["big"])  # local is left out

    def test_unknown_network_is_never_named(self):
        database.save_connection(self.db, "earlier", "Earlier (network unknown)", "")
        database.add_usage(self.db, at(10), "earlier", 9 * GB, 0)
        self.use(9, 1)
        self.assertIsNone(self.summary()["network"])

    def test_month_only_import_does_not_inflate_a_week(self):
        self.use(2, 1)
        self.use(10, 1)
        self.db.execute("INSERT INTO history VALUES(?,?,?,?,?)",
                        (at(9, 0), "a", 2, 500 * GB, 0))
        data = self.summary()
        self.assertEqual((data["total"], data["change"], data["partial"]), (GB, None, True))

    def test_partly_tracked_weeks_are_not_compared(self):
        self.use(12, 1)
        data = self.summary()
        self.assertEqual((data["change"], data["partial"], data["apps"]), (None, True, []))

    def test_one_notice_per_week_and_none_on_first_install(self):
        send = lambda title, *_: self.sent.append(title)
        self.use(9, 1)
        weekly.check(self.db, at(13), send, self.apps)
        self.assertEqual(self.sent, [])
        weekly.check(self.db, at(16, 3), send, self.apps)   # too early on Monday
        self.assertEqual(self.sent, [])
        weekly.check(self.db, at(16, 9), send, self.apps)
        weekly.check(database.connect(self.path), at(17), send, self.apps)
        self.assertEqual(len(self.sent), 1)

    def test_nothing_recorded(self):
        self.assertIsNone(self.summary())
