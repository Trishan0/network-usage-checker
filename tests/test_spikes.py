import sqlite3
import tempfile
import unittest
from pathlib import Path

from appmon import netusage_apps as monitor
from netusage import db as database, spikes

NOW = 1_800_000_000
GB = spikes.GB


class SpikeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t.db"
        self.apps = str(Path(tmp.name) / "apps.db")
        self.db = database.connect(self.path)
        self.monitor = monitor.open_db(self.apps)
        self.addCleanup(self.monitor.close)
        self.sent = []

    def use(self, app, gb, lan=0, ts=NOW):
        monitor.store(self.monitor, ts, [(app, lan, int(gb * GB), 0)])

    def check(self, now=NOW, db=None):
        spikes.check(db or self.db, now, lambda title, *_: self.sent.append(title),
                     self.apps)

    def test_fires_once_even_after_a_restart_then_rearms(self):
        self.use("big-app", 3)
        self.check()
        self.check()
        self.check(db=database.connect(self.path))
        self.assertEqual(len(self.sent), 1)
        self.check(NOW + 3600)  # quiet again
        self.use("big-app", 3, ts=NOW + 7200)
        self.check(NOW + 7200)
        self.assertEqual(len(self.sent), 2)

    def test_local_traffic_and_small_use_are_ignored(self):
        self.use("big-app", 5, lan=1)
        self.use("small-app", 1)
        self.check()
        self.assertEqual(self.sent, [])

    def test_helper_processes_count_as_one_app(self):
        self.use("chrome", 1.1)
        self.use("chrome_crashpad", 1.1)
        self.use("google-chrome", 1.1)
        self.check()
        self.assertEqual(len(self.sent), 1)

    def test_switch_size_and_missing_monitor(self):
        self.use("big-app", 3)
        spikes.save(self.db, False, 2)
        self.check()
        spikes.save(self.db, True, 4)
        self.check()
        spikes.check(self.db, NOW, self.fail, self.apps + ".none")
        self.assertEqual(self.sent, [])
        for bad in (0, -1, "nan", "inf"):
            with self.assertRaises(ValueError):
                spikes.save(self.db, True, bad)
