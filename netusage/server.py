"""Local-only HTTP API and dashboard."""
import csv
import io
import json
import tempfile
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import alerts, apps, backup, db as database
from . import packages, quality, queries, speedtest, spikes, weekly

WEB = Path(__file__).parent / "web"
PORT = 8765
MAX_BACKUP = 500 * 1024 ** 2
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/theme.js": ("theme.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
STATIC.update({f"/{name}": (name, "font/woff2")
               for name in ("jakarta.woff2", "jakarta-ext.woff2")})
ICON_CACHE = [("Cache-Control", "max-age=3600")]


def csv_safe(text):
    """Network names come from strangers; stop spreadsheets running them."""
    return "'" + text if text[:1] in "=+-@\t\r" else text


def to_csv(report):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["period", "download_bytes", "upload_bytes"])
    for p in report["series"]:
        writer.writerow([p["label"], p["rx"], p["tx"]])
    rest = report["unplotted"]
    if rest["rx"] or rest["tx"]:
        writer.writerow(["only known as daily or monthly totals",
                         rest["rx"], rest["tx"]])
    writer.writerow([])
    writer.writerow(["network", "download_bytes", "upload_bytes"])
    for n in report["networks"]:
        writer.writerow([csv_safe(n["name"]), n["rx"], n["tx"]])
    return out.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", status=200, extra=()):
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if not any(key == "Cache-Control" for key, _ in extra):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def local_request(self):
        """Reject other host names, which blocks DNS-rebinding web pages."""
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.local_request():
            return self.reply({"error": "forbidden"}, status=403)
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path in STATIC:
            name, kind = STATIC[url.path]
            return self.reply((WEB / name).read_bytes(), kind,
                              extra=ICON_CACHE if kind == "font/woff2" else ())
        if url.path == "/api/icon":
            path = apps.icon_file(query.get("app", ""))
            if path is None:
                return self.reply({"error": "no icon"}, status=404)
            kind = "image/svg+xml" if path.suffix == ".svg" else "image/png"
            return self.reply(path.read_bytes(), kind, extra=ICON_CACHE)
        db = database.connect(self.server.db_path)
        try:
            if url.path == "/api/backup":
                return self.send_backup(db)
            self.get_api(db, url.path, query)
        except (ValueError, KeyError) as error:
            self.reply({"error": str(error)}, status=400)
        finally:
            db.close()

    def send_backup(self, db):
        with tempfile.TemporaryDirectory(dir=backup.folder(db)) as tmp:
            path = Path(tmp) / "backup.db"
            backup.copy_to(db, path)
            body = path.read_bytes()
        name = f"network-usage-{date.today()}.db"
        self.reply(body, "application/octet-stream", extra=[
            ("Content-Disposition", f'attachment; filename="{name}"')])

    def receive_backup(self, db):
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= MAX_BACKUP:
            raise ValueError("the backup file is empty or too large")
        with tempfile.TemporaryDirectory(dir=backup.folder(db)) as tmp:
            path = Path(tmp) / "upload.db"
            with path.open("wb") as out:
                while length:
                    chunk = self.rfile.read(min(length, 1 << 20))
                    if not chunk:
                        raise ValueError("the upload stopped early")
                    out.write(chunk)
                    length -= len(chunk)
            backup.restore(db, path)
        self.server.restored()

    def get_api(self, db, path, query):
        today = date.today()
        if path == "/api/live":
            self.reply(self.server.live())
        elif path == "/api/summary":
            self.reply(queries.summary(db, today))
        elif path == "/api/today":
            first = queries.stamp(today)
            rows = queries.by_network(db, first, first + 2 * 86400)
            live = self.server.live()
            connected = live.get("networks", [])
            package = next(
                (p for p in packages.all_statuses(db, int(time.time()), active_only=True)
                 if p["network"] in connected), None)
            self.reply({**queries.totals(rows), "networks": rows, "live": live,
                        "package": package})
        elif path in ("/api/usage", "/api/export.csv"):
            report = queries.report(
                db, date.fromisoformat(query["from"]),
                date.fromisoformat(query["to"]), query.get("group", "day"),
                query.get("network") or None)
            if path == "/api/usage":
                self.reply(report)
            else:
                name = f"usage-{report['from']}-to-{report['to']}.csv"
                self.reply(to_csv(report), "text/csv", extra=[
                    ("Content-Disposition", f'attachment; filename="{name}"')])
        elif path == "/api/heatmap":
            first, last = (date.fromisoformat(query[k]) for k in ("from", "to"))
            if not timedelta(0) <= last - first <= timedelta(days=3660):
                raise ValueError("range too long for the heatmap")
            self.reply(queries.heatmap(db, first, last, query.get("network") or None))
        elif path == "/api/quality":
            self.reply({**quality.report(
                db, date.fromisoformat(query["from"]), date.fromisoformat(query["to"])),
                "now": self.server.live().get("quality")})
        elif path == "/api/speedtest":
            self.reply({**self.server.speed.status(), "results": speedtest.results(db)})
        elif path == "/api/weekly":
            self.reply(weekly.summary(db, today))
        elif path == "/api/app":
            self.reply(queries.app_detail(
                db, date.fromisoformat(query["from"]),
                date.fromisoformat(query["to"]), query["name"]))
        elif path == "/api/config":
            self.reply({
                "billing_day": int(database.get_setting(db, "billing_day", 1)),
                "connections": [dict(r) for r in db.execute(
                    "SELECT * FROM connections ORDER BY name")],
                "spike": spikes.settings(db),
                "notify": {k: alerts.wanted(db, k) for k in alerts.KINDS},
                "saver": {"on": database.get_setting(db, "data_saver", "") == "1",
                          **self.server.live().get("saver", {})},
                "packages": packages.all_statuses(db, int(time.time())),
                "limits": [{**dict(r), "used": alerts.used(db, r, today)[1]}
                           for r in db.execute("SELECT * FROM limits").fetchall()]})
        else:
            self.reply({"error": "not found"}, status=404)

    def do_POST(self):
        port = self.server.server_address[1]
        origin = self.headers.get("Origin")
        kind = ("application/octet-stream" if self.path == "/api/restore"
                else "application/json")
        # Neither content type can be sent cross-site without a preflight.
        if (not self.local_request()
                or self.headers.get("Content-Type") != kind
                or origin not in (None, f"http://127.0.0.1:{port}",
                                  f"http://localhost:{port}")):
            return self.reply({"error": "forbidden"}, status=403)
        db = database.connect(self.server.db_path)
        try:
            if self.path == "/api/restore":
                self.receive_backup(db)
                return self.reply({"ok": True})
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length < 10_000:
                raise ValueError("bad request size")
            self.post_api(db, self.path, json.loads(self.rfile.read(length)))
            db.commit()
            self.reply({"ok": True})
        except (ValueError, KeyError, TypeError, OverflowError) as error:
            self.reply({"error": str(error)}, status=400)
        finally:
            db.close()

    def post_api(self, db, path, data):
        if path == "/api/connection":
            database.edit_connection(
                db, str(data["id"]), str(data["alias"]).strip()[:64],
                str(data["tag"]).strip()[:32])
        elif path == "/api/limit":
            period, scope = data["period"], data["scope"]
            target = "" if scope == "all" else str(data["target"]).strip()
            size = int(float(data["gb"]) * 1024 ** 3)
            if (period not in ("day", "week", "month") or size <= 0
                    or scope not in ("all", "network", "tag")
                    or (scope != "all" and not target)):
                raise ValueError("invalid limit")
            db.execute(
                "INSERT INTO limits(period, scope, target, bytes) VALUES(?,?,?,?) "
                "ON CONFLICT(period, scope, target) DO UPDATE SET bytes=excluded.bytes",
                (period, scope, target, size))
            db.execute("DELETE FROM alerts_sent WHERE limit_id IN (SELECT id FROM "
                       "limits WHERE period=? AND scope=? AND target=?)",
                       (period, scope, target))
        elif path == "/api/limit/delete":
            db.execute("DELETE FROM limits WHERE id=?", (int(data["id"]),))
            db.execute("DELETE FROM alerts_sent WHERE limit_id=?", (int(data["id"]),))
        elif path == "/api/package":
            packages.save(db, data, int(time.time()))
        elif path == "/api/package/delete":
            packages.delete(db, int(data["id"]))
        elif path == "/api/notify":
            if data["kind"] not in alerts.KINDS:
                raise ValueError("unknown notification")
            database.set_setting(db, "notify_" + data["kind"], "1" if data["on"] is True else "")
        elif path == "/api/spike":
            spikes.save(db, data["on"], data["gb"])
        elif path == "/api/quality":
            database.set_setting(db, "quality_on", "1" if data["on"] is True else "")
        elif path == "/api/speedtest":
            self.server.speed.start(self.server.db_path,
                                    lambda: self.server.live().get("conn"))
        elif path == "/api/saver":
            database.set_setting(db, "data_saver", "1" if data["on"] is True else "")
        elif path == "/api/billing":
            day = int(data["day"])
            if not 1 <= day <= 28:
                raise ValueError("billing day must be 1-28")
            database.set_setting(db, "billing_day", day)
        else:
            raise ValueError("unknown action")


def make_server(live, port=PORT, db_path=None, speed=None, restored=lambda: None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.live = live
    server.restored = restored
    server.speed = speed or speedtest.Speedtest()
    server.db_path = db_path
    server.started = time.time()
    return server
