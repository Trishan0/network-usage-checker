import os
import unittest
from datetime import date, datetime

from appmon import netusage_apps as apps
from netusage import queries


class AppsTest(unittest.TestCase):
    @unittest.skipUnless(os.path.exists("/sys/kernel/btf/vmlinux"), "no kernel BTF")
    def test_offsets_come_from_the_running_kernel(self):
        flags = apps.offset_flags()
        self.assertIn("-DOFF_DADDR=0", flags)
        self.assertEqual(len(flags), 3)

    def test_names(self):
        cases = {
            "0::/user.slice/app.slice/app-gnome-google\\x2dchrome-42.scope": "google-chrome",
            "0::/user.slice/app.slice/snap.firefox.firefox-1a2b.scope": "firefox",
            "0::/system.slice/ssh.service": "comm",
        }
        for cgroup, name in cases.items():
            self.assertEqual(apps.app_name(cgroup, "comm"), name)

    def test_store_skips_the_vpn_and_reports(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + "/apps.db"
            db = apps.open_db(path)
            now = datetime(2026, 12, 22, 9).timestamp()
            apps.store(db, now, [(0, "curl", 10, 1), (0, "curl", 5, 0),
                                 (0, "warp-svc", 99, 99)])
            db.close()
            start = queries.stamp(date(2026, 12, 22))
            self.assertEqual(queries.by_app(start, start + 86400, path),
                             [{"name": "curl", "rx": 15, "tx": 1}])
