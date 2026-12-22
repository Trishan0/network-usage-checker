"""One-time import of usage from before the tracker was installed.

vnstat has totals per adapter in ever coarser steps: 5 minutes, hour, day,
month. The finest data is used first and each coarser total only fills what is
left, so the sum matches vnstat. NetworkManager's log tells which Wi-Fi was
connected, for the steps of an hour or less.
"""
import json
import re
import subprocess
from bisect import bisect_right
from datetime import datetime

from . import db as database
from . import net

EARLIER = "earlier"
EARLIER_NAME = "Earlier (network unknown)"
# (vnstat key, resolution stored: 0 = fine, 1 = day only, 2 = month only)
LEVELS = (("fiveminute", 0), ("hour", 0), ("day", 1), ("month", 2))
CONNECTED = re.compile(r'device \(([^)]+)\).*Connected to wireless network "(.*)"')


def step_end(key, start):
    if key == "fiveminute":
        return start + 300
    if key == "hour":
        return start + 3600
    moment = datetime.fromtimestamp(start)
    if key == "day":
        return int(datetime.fromordinal(moment.toordinal() + 1).timestamp())
    year, month = moment.year, moment.month
    return int(datetime(year + month // 12, month % 12 + 1, 1).timestamp())


def subtract(start, end, covered):
    """The parts of [start, end) that no interval in `covered` overlaps."""
    free = []
    for a, b in sorted(covered):
        if b <= start or a >= end:
            continue
        if a > start:
            free.append((start, a))
        start = max(start, b)
    if start < end:
        free.append((start, end))
    return free


def chunks(interface, lo, hi):
    """Yield (time, resolution, rx, tx) for one vnstat interface within [lo, hi)."""
    traffic = interface["traffic"]
    created = interface["created"]["timestamp"]
    updated = interface["updated"]["timestamp"]
    finer = []  # (start, end, rx, tx) of everything already accounted for
    for key, resolution in LEVELS:
        for entry in sorted(traffic.get(key, []), key=lambda e: e["timestamp"]):
            start = entry["timestamp"]
            end = min(step_end(key, start), updated)
            inside = [f for f in finer if start <= f[0] < end]
            rx = max(0, entry["rx"] - sum(f[2] for f in inside))
            tx = max(0, entry["tx"] - sum(f[3] for f in inside))
            free = subtract(max(start, min(created, end - 1)), end,
                            [f[:2] for f in inside])
            span = sum(b - a for a, b in free)
            finer = [f for f in finer if f not in inside]
            finer.append((start, step_end(key, start), entry["rx"], entry["tx"]))
            wanted = [(max(a, lo), min(b, hi)) for a, b in free
                      if max(a, lo) < min(b, hi)]
            if not span or not wanted:
                continue
            share = sum(b - a for a, b in wanted) / span
            yield wanted[0][0], resolution, round(rx * share), round(tx * share)


def read_vnstat():
    out = subprocess.run(["vnstat", "--json"], capture_output=True, text=True,
                         check=True, timeout=60).stdout
    return json.loads(out)["interfaces"]


def read_connections():
    """[(time, interface, ssid)] from the system log, oldest first."""
    out = subprocess.run(
        ["journalctl", "-u", "NetworkManager", "--no-pager", "-o", "json"],
        capture_output=True, text=True, check=False, timeout=120).stdout
    events = []
    for line in out.splitlines():
        entry = json.loads(line)
        message = entry.get("MESSAGE")
        if isinstance(message, list):  # journald sends odd bytes as numbers
            message = bytes(message).decode(errors="replace")
        match = CONNECTED.search(message or "")
        if match:
            events.append((int(entry["__REALTIME_TIMESTAMP"]) // 1_000_000,
                           match[1], match[2]))
    return sorted(events)


def ssid_at(events, start, length=300):
    """The network connected halfway through a step, or first joined during it."""
    times = [e[0] for e in events]
    i = bisect_right(times, start + length // 2)
    if i:
        return events[i - 1][2]
    return events[0][2] if events and events[0][0] < start + length else None


def plan(interfaces, events, profiles, lo, hi):
    """Return rows of (time, resolution, (conn id, name, type), rx, tx)."""
    rows = []
    for interface in interfaces:
        mine = [e for e in events if e[1] == interface["name"]]
        for start, resolution, rx, tx in chunks(interface, lo, hi):
            if rx + tx == 0:
                continue
            ssid = None
            # Only trust the log for short steps that it actually reaches.
            if resolution == 0 and mine and start + 300 > mine[0][0]:
                ssid = ssid_at(mine, start)
            if ssid is None:
                conn = (EARLIER, EARLIER_NAME, "")
            else:
                conn = profiles.get(ssid) or (
                    "ssid:" + ssid, ssid, "802-11-wireless")
            rows.append((start, resolution, conn, rx, tx))
    return rows


def window(db, now):
    """What is still to import: after the last import, before live tracking."""
    since = database.get_setting(db, "tracking_since", "")
    first = db.execute("SELECT MIN(bucket) FROM usage").fetchone()[0]
    hi = int(since) if since else (first or int(now))
    return int(database.get_setting(db, "imported_until", 0)), hi


def save(db, rows, until):
    for start, resolution, conn, rx, tx in rows:
        if not db.execute("SELECT 1 FROM connections WHERE id=?",
                          (conn[0],)).fetchone():
            database.save_connection(db, *conn)
        db.execute(
            "INSERT INTO history VALUES(?,?,?,?,?) ON CONFLICT(bucket, conn_id, res)"
            " DO UPDATE SET rx = rx + excluded.rx, tx = tx + excluded.tx",
            (start // database.BUCKET * database.BUCKET, conn[0], resolution, rx, tx))
    database.set_setting(db, "imported_until", until)
    db.commit()


def run(db, dry_run=False):
    interfaces = read_vnstat()
    physical = set(net.physical_interfaces())
    interfaces = [i for i in interfaces if i["name"] in physical]
    lo, hi = window(db, datetime.now().timestamp())
    try:
        profiles = net.NetworkManager().wifi_profiles()
    except Exception:
        profiles = {}
    rows = plan(interfaces, read_connections(), profiles, lo, hi)
    if not dry_run and interfaces:
        until = min(hi, max(i["updated"]["timestamp"] for i in interfaces))
        save(db, rows, max(lo, until))
    return rows
