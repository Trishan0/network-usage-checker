import ctypes
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from appmon import netusage_apps as apps
from netusage import apps as names, queries


class AppsTest(unittest.TestCase):
    @unittest.skipUnless(os.path.exists("/sys/kernel/btf/vmlinux"), "no kernel BTF")
    def test_offsets_come_from_the_running_kernel(self):
        flags = apps.offset_flags()
        self.assertIn("-DOFF_DADDR=0", flags)
        self.assertEqual(len(flags), 5)

    def test_names(self):
        cases = {
            "0::/user.slice/app.slice/app-gnome-google\\x2dchrome-42.scope": "google-chrome",
            "0::/user.slice/app.slice/snap.firefox.firefox-1a2b.scope": "firefox",
            "0::/system.slice/ssh.service": "comm",
        }
        for cgroup, name in cases.items():
            self.assertEqual(apps.app_name(cgroup, "comm"), name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = datetime(2026, 12, 22, 9).timestamp()
        self.start = queries.stamp(date(2026, 12, 22))

    def test_address_scope(self):
        source = apps.SCOPE_C + "int v4(unsigned a) { return scope_v4(a); }\n" \
            "int v6(unsigned a, unsigned b, unsigned c, unsigned d) " \
            "{ return scope_v6(a, b, c, d); }\n"
        lib = self.tmp / "scope.so"
        subprocess.run(["gcc", "-shared", "-fPIC", "-x", "c", "-", "-o", str(lib)],
                       input=source, text=True, check=True)
        c = ctypes.CDLL(str(lib))

        def words(address):
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            raw = socket.inet_pton(family, address)
            return [ctypes.c_uint(int.from_bytes(raw[i:i + 4], sys.byteorder))
                    for i in range(0, len(raw), 4)]

        for address, want in (
                ("127.0.0.53", -1), ("::1", -1), ("192.168.1.4", 1),
                ("10.0.0.1", 1), ("172.17.0.1", 1), ("172.32.0.1", 0),
                ("8.8.8.8", 0), ("0.0.0.0", 0), ("fe80::1", 1), ("fd00::2", 1),
                ("ff02::fb", 1), ("2606:4700::1111", 0),
                ("::ffff:192.168.1.1", 1), ("::ffff:1.1.1.1", 0)):
            w = words(address)
            self.assertEqual((c.v4 if len(w) == 1 else c.v6)(*w), want, address)

    def test_scope_of_packets_and_send_addresses(self):
        source = apps.SCOPE_C + \
            "int to(const unsigned char *a) { return scope_sockaddr(a); }\n" \
            "int source(const unsigned char *a) { return scope_source(a); }\n"
        lib = self.tmp / "packet.so"
        subprocess.run(["gcc", "-shared", "-fPIC", "-x", "c", "-", "-o", str(lib)],
                       input=source, text=True, check=True)
        c = ctypes.CDLL(str(lib))
        for address, want in (("8.8.8.8", 0), ("192.168.1.4", 1), ("127.0.0.1", -1),
                              ("0.0.0.0", -1), ("2606:4700::1111", 0), ("::1", -1),
                              ("::", -1), ("fe80::1", 1)):
            v6 = ":" in address
            family = socket.AF_INET6 if v6 else socket.AF_INET
            raw = socket.inet_pton(family, address)
            head = int(family).to_bytes(2, sys.byteorder) + bytes(6 if v6 else 2)
            self.assertEqual(c.to((head + raw).ljust(24, b"\0")), want, address)
            if address in ("0.0.0.0", "::"):
                continue
            header = bytearray(40)
            header[0] = 0x60 if v6 else 0x45
            start = 8 if v6 else 12
            header[start:start + len(raw)] = raw
            self.assertEqual(c.source(bytes(header)), want, address)

    def report(self, path, conns=None):
        return queries.by_app(self.start, self.start + 86400, path, conns)

    def test_split_by_network_and_scope(self):
        path = str(self.tmp / "apps.db")
        db = apps.open_db(path)
        apps.store(db, self.now, [("zz-tool", 0, 10, 1), ("zz-tool", 1, 5, 0)], "home")
        apps.store(db, self.now, [("zz-tool", 0, 100, 0)], "dialog")
        db.close()
        self.assertEqual(self.report(path),
                         [{"name": "zz-tool", "rx": 115, "tx": 1, "local": 5}])
        self.assertEqual(self.report(path, ["home"])[0]["rx"], 15)
        self.assertEqual(self.report(path, []), [])

    def test_old_records_are_kept_on_upgrade_and_compacted(self):
        path = str(self.tmp / "apps.db")
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE app_usage(bucket, app, rx, tx)")
        for hour in (9, 10):
            old.execute("INSERT INTO app_usage VALUES(?, 'zz-tool', 7, 0)",
                        (queries.stamp(date(2026, 1, 5)) + hour * 3600,))
        old.commit()
        old.close()
        db = apps.open_db(path)
        apps.compact(db, self.now)
        self.assertEqual(db.execute("SELECT bucket, rx FROM app_traffic").fetchall(),
                         [(queries.stamp(date(2026, 1, 5)), 14)])

    def test_live_speeds_expire(self):
        path = str(self.tmp / "live.json")
        apps.write_live([("zz-tool", 0, 50000, 0), ("zz-tool", 1, 50000, 0)],
                        5, self.now, path)
        self.assertEqual(names.live(path, self.now + 1)[0]["rx_rate"], 20000)
        self.assertEqual(names.live(path, self.now + 60), [])


class NamesTest(unittest.TestCase):
    def test_names_and_icons_come_from_desktop_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "applications").mkdir()
            (root / "pixmaps").mkdir()
            (root / "pixmaps/google-chrome.png").write_bytes(b"png")
            (root / "applications/google-chrome.desktop").write_text(
                "[Desktop Entry]\nName=Google Chrome\nIcon=google-chrome\n"
                "Exec=/usr/bin/google-chrome-stable %U\n")
            table = names.index([root])
            rows = [{"name": "chrome", "rx": 1}, {"name": "google-chrome", "rx": 2},
                    {"name": "curl", "rx": 9}]
            self.assertEqual(names.merge(rows, ("rx",), table),
                             [{"name": "curl", "rx": 9},
                              {"name": "Google Chrome", "rx": 3}])
            self.assertEqual(names.icon_file("Google Chrome", table, [root]),
                             root / "pixmaps/google-chrome.png")
            self.assertIsNone(names.icon_file("../../etc/passwd", table, [root]))
