import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from netusage import alerts, backup, db as database
from netusage.collector import Collector


class Manager:
    def active(self):
        return {"wlan0": ("home", "Home", "wifi")}


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = database.connect(self.tmp / "usage.db")
        self.addCleanup(self.db.close)
        database.save_connection(self.db, "home", "Home", "wifi")
        database.add_usage(self.db, 1_800_000_000, "home", 100, 10)
        database.set_setting(self.db, "billing_day", 5)
        database.set_setting(self.db, "initialised", "1")
        self.db.commit()
        self.file = self.tmp / "backup.db"
        backup.copy_to(self.db, self.file)

    def rows(self, sql):
        return [tuple(r) for r in self.db.execute(sql)]

    def test_restore_brings_history_back_and_keeps_the_present(self):
        database.save_connection(self.db, "cafe", "Cafe", "wifi")
        database.add_usage(self.db, 1_800_003_600, "cafe", 50, 5)
        database.set_setting(self.db, "billing_day", 9)
        database.set_setting(self.db, "summary_week", "2027-01-04")
        self.db.execute("INSERT INTO iface_state VALUES('wlan0','boot',3,9000,900,'home')")
        backup.restore(self.db, self.file)
        self.assertEqual(self.rows("SELECT conn_id, rx FROM usage"), [("home", 100)])
        self.assertEqual(database.get_setting(self.db, "billing_day", 1), "5")
        self.assertEqual(database.get_setting(self.db, "summary_week", ""), "2027-01-04")
        self.assertEqual(len(self.rows("SELECT * FROM connections")), 2)
        self.assertEqual(self.rows("SELECT rx FROM iface_state"), [(9000,)])
        kept = list(self.tmp.glob(backup.SAFETY.format("*")))
        self.assertEqual(len(kept), 1)
        backup.restore(self.db, self.file)  # a second restore keeps the first copy
        self.assertEqual(len(list(self.tmp.glob(backup.SAFETY.format("*")))), 2)
        safety = sqlite3.connect(kept[0])
        self.assertEqual(safety.execute("SELECT COUNT(*) FROM usage").fetchone()[0], 2)
        safety.close()

    def test_counters_after_a_restore_add_no_jump(self):
        stats = self.tmp / "net" / "wlan0"
        (stats / "statistics").mkdir(parents=True)
        (stats / "device").mkdir()

        def counters(rx):
            (stats / "ifindex").write_text("3")
            (stats / "statistics" / "rx_bytes").write_text(str(rx))
            (stats / "statistics" / "tx_bytes").write_text("0")

        collector = Collector(self.db, Manager(), self.tmp / "net", "boot")
        counters(1000)
        collector.tick(1_800_000_000)
        backup.copy_to(self.db, self.file)  # holds the counter at 1000
        counters(900_000)
        collector.tick(1_800_001_000)
        backup.restore(self.db, self.file)
        counters(900_200)
        self.assertEqual(collector.tick(1_800_002_000), (200, 0))

    def test_switched_off_notifications_stay_quiet(self):
        sent = []
        send = alerts.gated(self.db, "limits", lambda *a: sent.append(a))
        self.db.execute("INSERT INTO limits VALUES(1,'day','all','',1)")
        database.set_setting(self.db, "notify_limits", "")
        day = date.fromtimestamp(1_800_000_000)
        alerts.check(self.db, day, send)
        database.set_setting(self.db, "notify_limits", "1")
        alerts.check(self.db, day, send)
        self.assertEqual(sent, [])  # recorded while off, so no backlog

    def test_bad_files_change_nothing(self):
        other = self.tmp / "other.db"
        foreign = sqlite3.connect(other)
        foreign.execute("CREATE TABLE usage(x)")
        foreign.commit()
        foreign.close()
        text = self.tmp / "text.db"
        text.write_text("hello" * 100)
        wrong = self.tmp / "wrong.db"
        backup.copy_to(self.db, wrong)
        bad = sqlite3.connect(wrong)
        bad.execute("UPDATE usage SET rx = 'lots'")
        bad.commit()
        bad.close()
        for path in (other, text, wrong, self.tmp / "absent.db"):
            with self.assertRaises(ValueError):
                backup.restore(self.db, path)
        self.assertEqual(self.rows("SELECT rx FROM usage"), [(100,)])
        self.assertEqual(list(self.tmp.glob(backup.SAFETY.format("*"))), [])

    def test_a_backup_from_an_older_version(self):
        old = self.tmp / "old.db"
        db = sqlite3.connect(old)
        db.executescript(
            "CREATE TABLE usage(bucket INTEGER, conn_id TEXT, rx INTEGER, tx INTEGER);"
            "CREATE TABLE connections(id TEXT PRIMARY KEY, name TEXT, type TEXT);"
            "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);"
            "INSERT INTO usage VALUES(900, 'home', 7, 1);"
            "INSERT INTO connections VALUES('home', 'Home', 'wifi');")
        db.close()
        backup.restore(self.db, old)
        self.assertEqual(self.rows("SELECT bucket, rx FROM usage"), [(900, 7)])
