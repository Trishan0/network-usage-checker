import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from netusage import db as database, packages, saver

GB = packages.GB
NOW = int(datetime(2026, 3, 5, 12).timestamp())
NIGHT = int(datetime(2026, 3, 6, 2).timestamp())


class FakeNM:
    def __init__(self):
        self.value, self.guessed, self.error, self.calls = "unknown", False, None, []

    def metered(self, conn_id):
        return self.value, self.guessed or self.value == "yes"

    def set_metered(self, conn_id, value):
        self.calls.append(value)
        if not self.error:
            self.value = value
        return self.error

    def primary(self):
        return "a"


class SaverTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = database.connect(Path(tmp.name) / "t.db")
        database.save_connection(self.db, "a", "Dialog", "802-11-wireless")
        database.set_setting(self.db, "data_saver", "1")
        self.nm, self.sent = FakeNM(), []
        self.saver = saver.Saver(self.db, self.nm, "boot1",
                                 lambda *a: self.sent.append(a))

    def package(self, used, **more):
        start = datetime.fromtimestamp(NOW) - timedelta(days=2)
        database.add_usage(self.db, NOW - 3600, "a", int(used * GB), 0)
        packages.save(self.db, {"network": "Dialog", "gb": "10", "starts": start.isoformat(),
                                "ends": (start + timedelta(days=30)).isoformat(), **more}, NOW)

    def tick(self, now=NOW, active=("a",)):
        self.saver.tick(now, list(active))

    def marked(self):
        return self.db.execute("SELECT COUNT(*) FROM metered").fetchone()[0]

    def test_on_at_80_percent_once_and_off_again(self):
        self.package(7)
        self.tick()
        self.assertEqual(self.nm.calls, [])
        database.add_usage(self.db, NOW - 60, "a", GB, 0)
        self.tick()
        self.tick()
        self.assertEqual((self.nm.calls, len(self.sent)), (["yes"], 1))
        database.set_setting(self.db, "data_saver", "")
        self.tick(active=())  # restored even when no longer connected
        self.assertEqual((self.nm.value, self.marked()), ("unknown", 0))

    def test_restored_on_removal_correction_expiry_and_stop(self):
        self.package(9)
        item = packages.all_statuses(self.db, NOW)[0]
        for undo in (lambda: self.saver.release(NOW),
                     lambda: self.tick(NOW + 40 * 86400),
                     lambda: (packages.save(self.db, {
                         "id": item["id"], "network": "Dialog", "gb": "10", "left_gb": "9",
                         "starts": datetime.fromtimestamp(item["starts"]).isoformat(),
                         "ends": datetime.fromtimestamp(item["ends"]).isoformat()}, NOW),
                              self.tick())):
            self.tick()
            self.assertEqual(self.nm.value, "yes")
            undo()
            self.assertEqual((self.nm.value, self.marked()), ("unknown", 0))

    def test_users_own_choices_are_respected(self):
        self.package(9)
        for value, guessed in (("no", False), ("yes", False), ("unknown", True)):
            self.nm.value, self.nm.guessed = value, guessed
            self.tick()
            self.assertEqual((self.nm.calls, len(self.saver.report["notes"])), ([], 1))
        self.nm.value, self.nm.guessed = "unknown", False
        self.tick()
        self.nm.value = "no"  # changed by hand while marked
        self.tick()
        database.set_setting(self.db, "data_saver", "")
        self.tick()
        self.assertEqual((self.nm.calls, self.nm.value), (["yes"], "no"))

    def test_reboot_forgets_the_mark(self):
        self.package(9)
        self.tick()
        self.nm.value = "unknown"
        self.saver.boot = "boot2"
        self.tick()
        self.assertEqual((self.nm.calls, self.marked()), (["yes", "yes"], 1))

    def test_mark_that_survived_a_reboot_is_undone(self):
        self.package(9)
        self.tick()
        self.saver.boot = "boot2"
        database.set_setting(self.db, "data_saver", "")
        self.tick()
        self.assertEqual((self.nm.value, self.marked()), ("unknown", 0))

    def test_old_errors_disappear_when_switched_off(self):
        self.package(9)
        self.nm.error = "not authorised"
        with self.assertLogs(level="WARNING"):
            self.tick()
        database.set_setting(self.db, "data_saver", "")
        self.tick()
        self.assertEqual((self.saver.report["notes"], self.marked()), ([], 0))

    def test_night_data_lifts_the_mark(self):
        self.package(9, night_gb="5", night_from="0", night_to="8")
        self.tick()
        self.tick(NIGHT)
        self.assertEqual(self.nm.calls, ["yes", "unknown"])

    def test_failure_is_reported_and_retried_slowly(self):
        self.package(9)
        self.nm.error = "not authorised"
        with self.assertLogs(level="WARNING"):
            self.tick()
        self.tick(NOW + 2)
        self.assertEqual(self.nm.calls, ["yes"])
        self.assertIn("not authorised", self.saver.report["notes"][0])
        self.nm.error = None
        self.tick(NOW + saver.RETRY)
        self.assertEqual((self.marked(), self.saver.report["notes"]), (1, []))

    def test_off_by_default(self):
        database.set_setting(self.db, "data_saver", "")
        self.package(9)
        self.tick()
        self.assertEqual(self.nm.calls, [])
