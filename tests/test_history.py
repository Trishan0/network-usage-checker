import unittest
from datetime import date, datetime

from netusage import db as database, history, queries


def at(month, day, hour=0, minute=0):
    return int(datetime(2026, month, day, hour, minute).timestamp())


def entry(start, rx):
    return {"timestamp": start, "rx": rx, "tx": 0}


INTERFACE = {
    "name": "wl0",
    "created": {"timestamp": at(10, 5)},
    "updated": {"timestamp": at(12, 22, 12)},
    "traffic": {
        "fiveminute": [entry(at(12, 22, 10), 10), entry(at(12, 22, 11), 20)],
        "hour": [entry(at(12, 22, 9), 5), entry(at(12, 22, 10), 15),
                 entry(at(12, 22, 11), 20)],
        "day": [entry(at(12, 21), 100), entry(at(12, 22), 47)],
        "month": [entry(at(10, 1), 1000), entry(at(12, 1), 500)],
    },
}
EVENTS = [(at(12, 22, 9, 59), "wl0", "Home"), (at(12, 22, 10, 30), "wl0", "Dialog")]


class HistoryTest(unittest.TestCase):
    def total(self, lo, hi):
        return sum(c[2] for c in history.chunks(INTERFACE, lo, hi))

    def test_nothing_is_counted_twice(self):
        # October 1000 + December 500, which holds the finer December entries.
        self.assertEqual(self.total(0, at(12, 23)), 1500)

    def test_window_stops_where_tracking_began_and_can_resume(self):
        cut = at(12, 22, 10, 30)
        later = self.total(cut, at(12, 23))
        self.assertEqual(self.total(0, cut) + later, 1500)
        self.assertGreaterEqual(later, 20)

    def test_network_names_and_coarse_data(self):
        rows = history.plan([INTERFACE], EVENTS, {}, 0, at(12, 23))
        names = {}
        for _, resolution, conn, rx, _ in rows:
            names[conn[1]] = names.get(conn[1], 0) + rx
        self.assertEqual(names["Home"], 15)  # 5 min step and its hour's rest
        self.assertEqual(names["Dialog"], 20)
        db = database.connect(":memory:")
        history.save(db, rows, at(12, 22, 12))
        got = queries.report(db, date(2026, 10, 1), date(2026, 12, 31), "day",
                             apps_path="/nonexistent")
        plotted = sum(p["rx"] for p in got["series"])
        self.assertEqual(got["total"]["rx"], 1500)
        self.assertEqual(plotted + got["unplotted"]["rx"], 1500)
        self.assertGreater(got["unplotted"]["rx"], 1000)
        monthly = queries.report(db, date(2026, 10, 1), date(2026, 12, 31),
                                 "month", apps_path="/nonexistent")
        self.assertEqual(monthly["unplotted"]["rx"], 0)
        self.assertEqual(history.window(db, at(12, 23))[0], at(12, 22, 12))
