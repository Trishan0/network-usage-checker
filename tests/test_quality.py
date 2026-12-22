import tempfile
import unittest
from datetime import date
from pathlib import Path

from netusage import db as database, quality

T = 1_800_000_000


class QualityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = database.connect(Path(tmp.name) / "t.db")
        database.save_connection(self.db, "a", "Home", "802-11-wireless")
        database.set_setting(self.db, "quality_on", "1")
        self.answers, self.probes = True, 0
        self.q = self.new()

    def new(self):
        def fake():
            self.probes += 1
            return self.answers, 40 if self.answers else None
        return quality.Quality(self.db, fake, spawn=lambda job: job())

    def run_for(self, start, seconds, conn="a", slept=0, radio=True):
        for now in range(T + start, T + start + seconds, 2):
            self.q.tick(now, slept, conn, radio)

    def outages(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM outages")]

    def test_one_failure_is_not_an_outage(self):
        self.run_for(0, 30)
        self.answers = False
        self.run_for(60, 8)
        self.answers = True
        self.run_for(68, 60)
        self.assertEqual(self.outages(), [])

    def test_outage_is_recorded_while_it_lasts(self):
        self.answers = False
        self.run_for(0, 60)
        first = self.outages()[0]
        self.assertGreater(first["end"], first["start"])
        self.answers = True
        self.run_for(60, 30)
        self.run_for(90, 120)
        self.assertEqual(len(self.outages()), 1)
        self.assertFalse(self.q.status["failing"])

    def test_suspend_resets_and_waits(self):
        self.answers = False
        self.run_for(0, 14)          # two failures
        self.run_for(1000, 30, slept=900)
        self.assertEqual((self.outages(), self.probes), ([], 2))

    def test_restart_during_an_outage_keeps_the_record(self):
        self.answers = False
        self.run_for(0, 60)
        before = self.outages()
        self.q = self.new()
        self.answers = True
        self.run_for(500, 10)
        self.assertEqual(self.outages(), before)

    def test_network_switch_discards_the_waiting_probe(self):
        self.answers = False
        self.run_for(0, 14)
        self.run_for(14, 4, conn="b")
        self.answers = True
        self.run_for(18, 60, conn="b")
        self.assertEqual(self.outages(), [])

    def test_a_drop_counts_only_if_the_same_network_returns(self):
        self.run_for(0, 10)
        self.run_for(10, 120, conn=None)
        self.run_for(130, 10)
        self.assertEqual([o["kind"] for o in self.outages()], ["connection"])
        self.run_for(140, 120, conn=None)
        self.run_for(260, 10, conn="b")          # moved elsewhere
        self.run_for(270, 60, conn=None, radio=False)  # switched off by the user
        self.run_for(330, 10, conn="b")
        self.run_for(340, 40, conn=None)
        self.run_for(380, 10, conn="b", slept=500)  # the gap was a suspend
        self.assertEqual(len(self.outages()), 1)

    def test_waits_while_a_speed_test_runs(self):
        for now in range(T, T + 200, 2):
            self.q.tick(now, 0, "a", True, busy=True)
        self.assertEqual(self.probes, 0)

    def test_off_means_no_probes(self):
        database.set_setting(self.db, "quality_on", "")
        self.run_for(0, 200)
        self.assertEqual(self.probes, 0)

    def test_report_groups_by_name(self):
        self.run_for(0, 130)
        self.answers = False
        self.run_for(180, 60)
        day = date.fromtimestamp(T)
        out = quality.report(self.db, day, date.fromtimestamp(T + 300))
        item = out["networks"][0]
        self.assertEqual((item["name"], item["ms"], item["outages"]), ("Home", 40, 1))
        self.assertGreater(item["lost"], 2)
