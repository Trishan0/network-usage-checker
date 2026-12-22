import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from netusage import db as database, packages, server


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "t.db"
        database.connect(path).close()
        self.web = server.make_server(lambda: {}, 0, path)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        self.base = f"http://127.0.0.1:{self.web.server_address[1]}"

    def status(self, path, data=None, **headers):
        request = urllib.request.Request(
            self.base + path, data and json.dumps(data).encode(), headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def test_pages_and_ranges(self):
        for path in ("/", "/app.js", "/theme.js", "/style.css", "/jakarta.woff2", "/api/summary", "/api/today",
                     "/api/config", "/api/app?name=x&from=2026-01-01&to=2026-01-31",
                     "/api/usage?from=2026-01-01&to=2026-01-31",
                     "/api/export.csv?from=2026-01-01&to=2026-01-31",
                     "/api/heatmap?from=2026-01-01&to=2026-01-31",
                     "/api/quality?from=2026-01-01&to=2026-01-31", "/api/speedtest", "/api/weekly"):
            self.assertEqual(self.status(path), 200, path)
        self.assertEqual(self.status("/api/usage?from=bad&to=bad"), 400)

    def test_other_sites_are_refused(self):
        limit = {"period": "day", "scope": "all", "gb": "1"}
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(self.status("/api/summary", Host="evil.example"), 403)
        self.assertEqual(self.status("/api/limit", limit), 403)
        self.assertEqual(self.status("/api/limit", limit, **json_type,
                                     Origin="http://evil.example"), 403)
        self.assertEqual(self.status("/api/limit", limit, **json_type), 200)

    def test_backup_download_and_restore(self):
        with urllib.request.urlopen(self.base + "/api/backup") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            saved = response.read()

        def upload(body, **headers):
            request = urllib.request.Request(self.base + "/api/restore", body, headers)
            try:
                with urllib.request.urlopen(request) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        kind = {"Content-Type": "application/octet-stream"}
        self.assertEqual(upload(saved, **kind), 200)
        self.assertEqual(upload(b"not a database", **kind), 400)
        self.assertEqual(upload(saved, **kind, Origin="http://evil.example"), 403)
        self.assertEqual(upload(saved, **{"Content-Type": "text/plain"}), 403)

    def test_package_requests(self):
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(self.status("/api/package", {"network": "none"}, **json_type), 400)
        self.assertEqual(self.status("/api/package/delete", {"id": 1}, **json_type), 200)
        self.assertEqual(self.status("/api/saver", {"on": True}, **json_type), 200)
        self.assertEqual(self.status("/api/notify", {"kind": "weekly", "on": False}, **json_type), 200)
        self.assertEqual(self.status("/api/notify", {"kind": "other", "on": False}, **json_type), 400)
        self.assertEqual(self.status("/api/spike", {"on": True, "gb": "1"}, **json_type), 200)
        self.assertEqual(self.status("/api/spike", {"on": True, "gb": "nan"}, **json_type), 400)

    def test_today_carries_the_connected_package(self):
        db = database.connect(self.web.db_path)
        database.save_connection(db, "a", "Home", "802-11-wireless")
        day = 86400
        stamp = lambda t: datetime.fromtimestamp(t).isoformat()
        packages.save(db, {"network": "Home", "gb": "5", "starts": stamp(time.time() - day),
                           "ends": stamp(time.time() + day)}, int(time.time()))
        db.commit()
        db.close()
        for connected, found in (([], False), (["Home"], True)):
            self.web.live = lambda: {"networks": connected}
            with urllib.request.urlopen(self.base + "/api/today") as response:
                self.assertEqual(json.load(response)["package"] is not None, found)

    def test_csv_formula_is_neutralised(self):
        self.assertEqual(server.csv_safe("=cmd()"), "'=cmd()")
