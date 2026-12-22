"""Outage and quality log: does the internet answer, and how quickly?

Off unless the user turns it on. About once a minute it asks Ubuntu's own
connectivity-check server (which NetworkManager already contacts) for a reply,
and only if that fails tries a second host before calling it a failure. Probes
run in their own thread; everything touching the database stays with the caller.
"""
import socket
import threading
import time
from datetime import datetime, timedelta

from . import db as database
from .queries import display_name, stamp

HOST = "connectivity-check.ubuntu.com"
SECOND = ("1.1.1.1", 443)
EVERY, RETRY = 60, 10    # seconds between checks, normally and while failing
FAILURES = 3             # this many in a row make an outage
GRACE = 60               # quiet time after waking from suspend
DROP_MIN, DROP_MAX = 10, 30 * 60  # a lost connection counts if it returns in between


def probe(timeout=5):
    """(answered, milliseconds to connect or None). Network work only."""
    try:
        # Look the name up first, so the time is that of the connection alone.
        address = socket.getaddrinfo(HOST, 80, type=socket.SOCK_STREAM)[0][4][:2]
        started = time.monotonic()
        with socket.create_connection(address, timeout) as s:
            ms = int((time.monotonic() - started) * 1000)
            s.sendall(f"GET / HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
            # Anything but 204 is a login page or a broken path.
            if s.recv(64).split()[1:2] == [b"204"]:
                return True, ms
    except OSError:
        pass
    try:
        socket.create_connection(SECOND, timeout).close()
        return True, None
    except OSError:
        return False, None


def asleep():
    """Total seconds this computer has spent suspended since it started."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)


def _thread(job):
    threading.Thread(target=job, daemon=True).start()


class Quality:
    def __init__(self, db, probe=probe, spawn=_thread):
        self.db, self.probe, self.spawn = db, probe, spawn
        self.slept = None
        self.quiet_until = 0  # no checks just after waking
        self.stale = False    # set from another thread after a restore
        self.status = {"last_ms": None, "failing": False}
        self.reset()

    def reset(self):
        """Forget what is in progress. A logged outage keeps its last seen end."""
        self.conn = self.pending = self.outage = self.first_fail = None
        self.dropped = None  # (connection, when it went away)
        self.fails = 0
        self.due = 0
        self.status = {"last_ms": None, "failing": False}

    def tick(self, now, slept, conn, radio_on, busy=False):
        """conn: id of the connection in use, or None. radio_on: Wi-Fi not switched off.

        busy: a speed test is filling the line, so checks wait.
        """
        if self.stale:  # the outage being extended may no longer be that row
            self.stale = False
            self.reset()
        if self.slept is not None and slept - self.slept > 5:
            self.reset()
            self.quiet_until = now + GRACE
        self.slept = slept
        if database.get_setting(self.db, "quality_on", "") != "1":
            self.reset()
            return
        if not radio_on and not conn:
            self.reset()
            return
        self._follow(now, conn)
        if busy:
            self.pending = None
        if self.pending and "result" in self.pending:
            done, self.pending = self.pending, None
            if done["conn"] == self.conn:  # otherwise it crossed a network change
                self._record(now, *done["result"])
        if self.conn and not busy and not self.pending and now >= max(self.due, self.quiet_until):
            job = self.pending = {"conn": self.conn}
            self.due = now + (RETRY if self.fails else EVERY)
            self.spawn(lambda: job.update(result=self.probe()))
        self.db.commit()

    def _follow(self, now, conn):
        """Notice a lost connection and whether the same one comes back."""
        if conn == self.conn:
            return
        if conn and self.dropped and self.dropped[0] == conn:
            start = self.dropped[1]
            if DROP_MIN <= now - start <= DROP_MAX:
                self.db.execute("INSERT INTO outages(conn_id, start, end, kind) "
                                "VALUES(?,?,?,'connection')", (conn, int(start), int(now)))
        dropped = (self.conn, now) if self.conn and not conn else None
        if conn:
            self.dropped = None
        elif dropped:
            self.dropped = dropped
        self.conn, self.pending, self.outage, self.fails = conn, None, None, 0
        self.status = {"last_ms": None, "failing": False}
        self.due = 0

    def _record(self, now, answered, ms):
        hour = int(now) // 3600 * 3600
        self.db.execute(
            "INSERT INTO latency VALUES(?,?,1,?,?,?,?) ON CONFLICT(bucket, conn_id) DO UPDATE "
            "SET sent = sent + 1, lost = lost + excluded.lost, timed = timed + excluded.timed, "
            "ms_sum = ms_sum + excluded.ms_sum, ms_max = MAX(ms_max, excluded.ms_max)",
            (hour, self.conn, int(not answered), int(ms is not None), ms or 0, ms or 0))
        if answered:
            if self.outage:
                self.db.execute("UPDATE outages SET end=? WHERE id=?", (int(now), self.outage))
            self.outage, self.fails = None, 0
        else:
            self.fails += 1
            if self.fails == 1:
                self.first_fail = now
                self.due = min(self.due, now + RETRY)
            if self.outage:  # kept current, so a crash leaves a true record
                self.db.execute("UPDATE outages SET end=? WHERE id=?", (int(now), self.outage))
            elif self.fails >= FAILURES:
                self.outage = self.db.execute(
                    "INSERT INTO outages(conn_id, start, end, kind) VALUES(?,?,?,'internet')",
                    (self.conn, int(self.first_fail), int(now))).lastrowid
        self.status = {"last_ms": ms, "failing": bool(self.outage)}


def report(db, first, last):
    """Per-network quality and the outages between two local dates."""
    start, end = stamp(first), stamp(last + timedelta(days=1))
    names = {r["id"]: display_name(r) for r in db.execute("SELECT * FROM connections")}
    networks = {}

    def network(conn):
        name = names.get(conn, "Unknown network")
        return networks.setdefault(name, {"name": name, "sent": 0, "lost": 0, "timed": 0,
                                          "ms_sum": 0, "ms_max": 0, "outages": 0, "down": 0})

    for r in db.execute("SELECT * FROM latency WHERE bucket >= ? AND bucket < ?", (start, end)):
        item = network(r["conn_id"])
        for key in ("sent", "lost", "timed", "ms_sum"):
            item[key] += r[key]
        item["ms_max"] = max(item["ms_max"], r["ms_max"])
    outages = []
    for r in db.execute("SELECT * FROM outages WHERE start >= ? AND start < ? "
                        "ORDER BY start DESC", (start, end)):
        item = network(r["conn_id"])
        item["outages"] += 1
        item["down"] += r["end"] - r["start"]
        outages.append({"network": item["name"], "start": r["start"],
                        "seconds": r["end"] - r["start"], "kind": r["kind"]})
    rows = [{**n, "ms": n["ms_sum"] // n["timed"] if n["timed"] else None}
            for n in networks.values()]
    return {"on": database.get_setting(db, "quality_on", "") == "1",
            "networks": sorted(rows, key=lambda n: -n["sent"]), "outages": outages[:100]}
