import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from netusage import db as database, queries

MONDAY = date(2026, 3, 2)


def at(day, hour, minute=0):
    return int(datetime(2026, 3, day, hour, minute).timestamp())


class HeatmapTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = database.connect(Path(tmp.name) / "t.db")
        database.save_connection(self.db, "a", "Home", "802-11-wireless")

    def test_average_counts_quiet_weeks_and_skips_unrecorded_hours(self):
        database.add_usage(self.db, at(2, 9, 15), "a", 100, 0)
        database.add_usage(self.db, at(2, 9, 45), "a", 100, 0)
        # A day-only import must not land in one hour.
        self.db.execute("INSERT INTO history VALUES(?,?,?,?,?)", (at(3, 0), "a", 1, 999, 0))
        out = queries.heatmap(self.db, MONDAY, date(2026, 3, 15), now=at(16, 0))
        self.assertEqual(out["cells"][0][9], 100)      # 200 over two Mondays
        self.assertEqual(out["cells"][1][0], 0)
        self.assertEqual(out["from"], "2026-03-02")
        later = queries.heatmap(self.db, MONDAY, date(2026, 3, 8), now=at(2, 11, 30))
        self.assertIsNone(later["cells"][0][11])       # that hour has not ended
        self.assertIsNone(later["cells"][0][8])        # before the first record
        other = queries.heatmap(self.db, MONDAY, MONDAY, network="Other", now=at(3, 0))
        self.assertEqual(other["cells"][0][9], 0)

    def test_empty_database(self):
        out = queries.heatmap(self.db, MONDAY, MONDAY)
        self.assertEqual(out["cells"], [[None] * 24] * 7)
