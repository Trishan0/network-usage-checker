import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from netusage import alerts, db as database, queries
from netusage.collector import Collector


class FakeManager:
    def __init__(self):
        self.value = {}

    def active(self):
        return self.value


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sys = Path(self.tmp.name)
        self.db = database.connect(":memory:")
        self.nm = FakeManager()
        self.now = datetime(2026, 12, 22, 12).timestamp()

    def iface(self, name, rx, tx, index=2, physical=True):
        base = self.sys / name
        (base / "statistics").mkdir(parents=True, exist_ok=True)
        if physical:
            (base / "device").mkdir(exist_ok=True)
        (base / "ifindex").write_text(str(index))
        (base / "statistics/rx_bytes").write_text(str(rx))
        (base / "statistics/tx_bytes").write_text(str(tx))

    def tick(self, boot="a"):
        return Collector(self.db, self.nm, self.sys, boot).tick(self.now)

    def used(self):
        return {r["name"]: (r["rx"], r["tx"])
                for r in queries.by_network(self.db, 0, 2 ** 40)}

    def connect_to(self, uuid, name):
        self.nm.value = {"wl0": (uuid, name, "wifi")}

    def test_first_run_is_a_baseline(self):
        self.connect_to("h", "Home")
        self.iface("wl0", 5000, 500)
        self.assertEqual(self.tick(), (0, 0))
        self.assertEqual(self.used(), {})

    def test_switch_credits_the_previous_network(self):
        self.connect_to("h", "Home")
        self.iface("wl0", 100, 10)
        self.tick()
        self.connect_to("d", "Dialog 4G")
        self.iface("wl0", 400, 40)
        self.tick()
        self.iface("wl0", 450, 45)
        self.tick()
        self.assertEqual(self.used(), {"Home": (300, 30), "Dialog 4G": (50, 5)})

    def test_reboot_counts_from_zero_on_the_current_network(self):
        self.connect_to("h", "Home")
        self.iface("wl0", 1000, 100)
        self.tick()
        self.connect_to("d", "Dialog 4G")
        self.iface("wl0", 2000, 200)
        self.tick(boot="b")
        self.assertEqual(self.used(), {"Dialog 4G": (2000, 200)})

    def test_new_adapter_and_replug(self):
        self.connect_to("h", "Home")
        self.iface("wl0", 0, 0)
        self.tick()
        self.nm.value["usb0"] = ("p", "Phone", "ethernet")
        self.iface("usb0", 70, 7, index=9)
        self.tick()
        self.iface("usb0", 20, 2, index=10)
        self.tick()
        self.assertEqual(self.used()["Phone"], (90, 9))

    def test_virtual_interfaces_are_ignored(self):
        self.iface("tun0", 0, 0, physical=False)
        self.tick()
        self.iface("tun0", 999, 999, physical=False)
        self.assertEqual(self.tick(), (0, 0))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.db = database.connect(":memory:")
        for uuid, name in (("a", "CREDE (2.4GHz)"), ("b", "CREDE (5GHz)")):
            database.save_connection(self.db, uuid, name, "wifi")
        at = datetime(2026, 12, 22, 0, 5).timestamp()
        database.add_usage(self.db, at, "a", 100, 10)
        database.add_usage(self.db, at - 600, "b", 50, 5)  # previous day

    def report(self, first, last, group, **kw):
        return queries.report(self.db, first, last, group,
                              apps_path="/nonexistent", **kw)

    def test_local_midnight_splits_days(self):
        got = self.report(date(2026, 12, 21), date(2026, 12, 22), "day")
        self.assertEqual([p["rx"] for p in got["series"]], [50, 100])
        self.assertIsNone(got["apps"])

    def test_alias_merges_profiles(self):
        self.db.execute("UPDATE connections SET alias='CREDE'")
        got = self.report(date(2026, 12, 1), date(2026, 12, 31), "month")
        self.assertEqual([(n["name"], n["rx"]) for n in got["networks"]],
                         [("CREDE", 150)])

    def test_billing_cycle_and_week(self):
        self.assertEqual(queries.period_bounds("month", date(2027, 1, 3), 15),
                         (date(2026, 12, 15), date(2027, 1, 14)))
        self.assertEqual(queries.period_bounds("week", date(2026, 12, 22)),
                         (date(2026, 12, 21), date(2026, 12, 27)))

    def test_bad_ranges(self):
        with self.assertRaises(ValueError):
            self.report(date(2026, 2, 1), date(2026, 1, 1), "day")
        with self.assertRaises(ValueError):
            self.report(date(2000, 1, 1), date(2026, 1, 1), "hour")

    def test_limits_follow_a_rename_and_retag(self):
        database.edit_connection(self.db, "a", "", "SLT")
        self.db.execute("INSERT INTO limits VALUES(1,'day','network','CREDE (2.4GHz)',9)")
        self.db.execute("INSERT INTO limits VALUES(2,'day','tag','SLT',9)")
        database.edit_connection(self.db, "a", "CREDE", "Home")
        got = [r[0] for r in self.db.execute("SELECT target FROM limits ORDER BY id")]
        self.assertEqual(got, ["CREDE", "Home"])

    def test_alert_fires_once_per_threshold(self):
        self.db.execute("INSERT INTO limits VALUES(1,'day','all','',130)")
        sent = []
        for _ in range(2):
            alerts.check(self.db, date(2026, 12, 22), lambda *a: sent.append(a))
        self.assertEqual(len(sent), 1)
        self.assertIn("80%", sent[0][0])
        database.add_usage(self.db, datetime(2026, 12, 22, 9).timestamp(), "a", 100, 0)
        alerts.check(self.db, date(2026, 12, 22), lambda *a: sent.append(a))
        self.assertIn("100%", sent[1][0])


if __name__ == "__main__":
    unittest.main()
