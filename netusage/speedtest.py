"""A speed test that runs only when asked, against Cloudflare's measurement endpoints.

https://developers.cloudflare.com/network-quality/reference/measurement-endpoints/
Time and bytes are both capped, since every test spends the user's data.
"""
import http.client
import logging
import statistics
import threading
import time
from urllib.parse import urlsplit

from . import db as database
from .queries import display_name

SERVER = "https://speed.cloudflare.com"
HEADERS = {"User-Agent": "netusage"}
MB = 1024 ** 2


class Speedtest:
    down_cap, down_seconds, down_request = 60 * MB, 10, 10 * MB
    up_cap, up_seconds, up_request = 20 * MB, 8, 256 * 1024
    streams, warmup = 4, 1.5

    def __init__(self, server=SERVER):
        parts = urlsplit(server)
        self.kind = (http.client.HTTPSConnection if parts.scheme == "https"
                     else http.client.HTTPConnection)
        self.host = parts.netloc
        self.lock = threading.Lock()
        self.running, self.phase, self.error = False, "", ""

    def connect(self):
        return self.kind(self.host, timeout=10)

    def status(self):
        return {"running": self.running, "phase": self.phase, "error": self.error,
                "max_mb": (self.down_cap + self.up_cap) // MB}

    def latency(self):
        conn, times = self.connect(), []
        try:
            for _ in range(4):
                started = time.monotonic()
                conn.request("GET", "/__down?bytes=0", headers=HEADERS)
                self.answer(conn).read()
                times.append((time.monotonic() - started) * 1000)
        finally:
            conn.close()
        return int(statistics.median(times[1:]))  # the first includes connecting

    @staticmethod
    def answer(conn):
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"the test server answered {response.status}")
        return response

    def measure(self, cap, seconds, request, transfer):
        """Run parallel transfers. Returns (bytes per second, bytes moved)."""
        started = time.monotonic()
        deadline = started + seconds
        state = {"planned": 0, "moved": 0, "early": None, "errors": []}

        def count(n):
            with self.lock:
                state["moved"] += n
                if state["early"] is None and time.monotonic() - started >= self.warmup:
                    state["early"] = (time.monotonic(), state["moved"])

        def stream():
            conn = self.connect()
            try:
                while time.monotonic() < deadline and not state["errors"]:
                    with self.lock:  # reserved first, so the cap cannot be passed
                        size = min(request, cap - state["planned"])
                        state["planned"] += size
                    if size <= 0:
                        break
                    transfer(conn, size, count, deadline)
            except (OSError, http.client.HTTPException) as error:
                state["errors"].append(error)
            finally:
                conn.close()

        threads = [threading.Thread(target=stream, daemon=True) for _ in range(self.streams)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        end, moved = time.monotonic(), state["moved"]
        if not moved:
            raise OSError(state["errors"][0] if state["errors"] else "nothing was transferred")
        since, early = state["early"] or (started, 0)
        if end - since < 0.5:  # too short after warming up: use the whole run
            since, early = started, 0
        return int((moved - early) / max(end - since, 0.001)), moved

    def download(self, conn, size, count, deadline):
        conn.request("GET", f"/__down?bytes={size}", headers=HEADERS)
        response = self.answer(conn)
        while chunk := response.read(64 * 1024):
            count(len(chunk))
            if time.monotonic() >= deadline:
                conn.close()
                return

    def upload(self, conn, size, count, deadline):
        conn.request("POST", "/__up", body=bytes(size), headers=HEADERS)
        self.answer(conn).read()
        count(size)  # counted once the server has it

    def run(self):
        """One full test: {ms, down, up, used}."""
        self.phase = "Measuring the delay"
        ms = self.latency()
        self.phase = "Testing download"
        down, got = self.measure(self.down_cap, self.down_seconds, self.down_request,
                                 self.download)
        self.phase = "Testing upload"
        up, sent = self.measure(self.up_cap, self.up_seconds, self.up_request, self.upload)
        return {"ms": ms, "down": down, "up": up, "used": got + sent}

    def start(self, db_path, connection):
        """Test in the background. connection() names the network in use."""
        conn_id = connection()
        if not conn_id:
            raise ValueError("not connected to a network")
        with self.lock:
            if self.running:
                raise ValueError("a speed test is already running")
            self.running, self.error = True, ""

        def work():
            try:
                result = self.run()
                if connection() != conn_id:
                    raise OSError("the network changed during the test")
                db = database.connect(db_path)
                try:
                    db.execute("INSERT INTO speedtests(ts, conn_id, ms, down, up, used) "
                               "VALUES(?,?,?,?,?,?)",
                               (int(time.time()), conn_id, result["ms"], result["down"],
                                result["up"], result["used"]))
                    db.commit()
                finally:
                    db.close()
            except Exception as error:
                logging.warning("speed test failed: %s", error)
                self.error = f"The test did not finish: {error}"
            finally:
                self.running, self.phase = False, ""

        threading.Thread(target=work, daemon=True).start()


def results(db, limit=20):
    names = {r["id"]: display_name(r) for r in db.execute("SELECT * FROM connections")}
    return [{**dict(r), "network": names.get(r["conn_id"], "Unknown network")}
            for r in db.execute("SELECT * FROM speedtests ORDER BY ts DESC LIMIT ?", (limit,))]
