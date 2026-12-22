"""Data packages: a quota on one network between two moments.

The tracker sees only this computer, while phones and other devices may use the
same package. So the balance can be corrected from the provider's figure; the
correction is kept as an offset on top of what is tracked here.
"""
from datetime import datetime

from .db import BUCKET, get_setting
from .queries import display_name

DAY = 86400
GB = 1024 ** 3
FIELDS = ("network", "name", "bytes", "starts", "ends", "adjust",
          "night_from", "night_to", "night_bytes", "night_adjust")


def at_night(bucket, first, last):
    """Whether local time is inside the night hours, which may cross midnight."""
    hour = datetime.fromtimestamp(bucket).hour
    return first <= hour < last if first < last else hour >= first or hour < last


def tracked(db, package, now):
    """(main, night) bytes this computer counted for the package so far.

    Only live usage counts: imported daily totals cannot be placed against an
    activation time or night hours.
    """
    main = night = 0
    start = package["starts"] // BUCKET * BUCKET
    for r in db.execute(
            "SELECT u.bucket, u.rx + u.tx total, c.id, c.name, c.alias FROM usage u "
            "JOIN connections c ON c.id = u.conn_id "
            "WHERE u.bucket >= ? AND u.bucket < ?", (start, min(package["ends"], now))):
        if display_name(r) != package["network"]:
            continue
        if package["night_bytes"] and at_night(
                r["bucket"], package["night_from"], package["night_to"]):
            night += r["total"]
        else:
            main += r["total"]
    return main, night


def status(db, package, now):
    """The package plus what is used, what is left and when it will run out."""
    main, night = tracked(db, package, now)
    night_used = max(0, night + package["night_adjust"])
    overflow = max(0, night_used - package["night_bytes"]) if package["night_bytes"] else 0
    used = max(0, main + overflow + package["adjust"])
    left = package["bytes"] - used
    state = ("upcoming" if now < package["starts"]
             else "ended" if now >= package["ends"] else "active")
    since = package["starts"]
    if not package["adjust"]:  # nothing is known about the time before tracking
        since = max(since, int(get_setting(db, "tracking_since", 0)))
    runs_out = None
    if state == "active" and left > 0 and used > 0 and now - since >= DAY:
        runs_out = int(now + left * (now - since) / used)
    return {**dict(package), "used": used, "left": left, "state": state,
            "night_left": max(0, package["night_bytes"] - night_used),
            "runs_out": runs_out,
            "short": runs_out is not None and runs_out < package["ends"]}


def all_statuses(db, now, active_only=False):
    where = "WHERE starts <= ? AND ends > ?" if active_only else ""
    return [status(db, p, now) for p in db.execute(
        f"SELECT * FROM packages {where} ORDER BY ends",
        (now, now) if active_only else ()).fetchall()]


def _bytes(data, key):
    amount = float(data[key])
    if not 0 <= amount <= 1_000_000:
        raise ValueError("sizes must be between 0 and 1,000,000 GB")
    return int(amount * GB)


def _time(data, key):
    return int(datetime.fromisoformat(str(data[key])).timestamp())


def save(db, data, now):
    """Add a package, or change the one named by data["id"].

    left_gb and night_left_gb are optional: what the provider says is left now.
    """
    package_id = int(data["id"]) if data.get("id") else None
    old = None
    if package_id is not None:
        old = db.execute("SELECT * FROM packages WHERE id=?", (package_id,)).fetchone()
        if old is None:
            raise ValueError("unknown package")
    night = _bytes(data, "night_gb") if data.get("night_gb") else 0
    item = {
        "network": str(data["network"]),
        "name": str(data.get("name", "")).strip()[:40],
        "bytes": _bytes(data, "gb"),
        "starts": _time(data, "starts"),
        "ends": _time(data, "ends"),
        "adjust": old["adjust"] if old else 0,
        "night_from": int(data["night_from"]) if night else 0,
        "night_to": int(data["night_to"]) if night else 0,
        "night_bytes": night,
        "night_adjust": old["night_adjust"] if old and night else 0,
    }
    if item["network"] not in {display_name(r) for r in
                               db.execute("SELECT * FROM connections")}:
        raise ValueError("unknown network")
    if item["bytes"] <= 0:
        raise ValueError("the size must be above zero")
    if item["ends"] <= item["starts"]:
        raise ValueError("the package must expire after it starts")
    if night and not (0 <= item["night_from"] <= 23 and 0 <= item["night_to"] <= 23
                      and item["night_from"] != item["night_to"]):
        raise ValueError("night hours must be two different hours from 0 to 23")
    if db.execute(
            "SELECT 1 FROM packages WHERE network=? AND starts < ? AND ends > ? "
            "AND id IS NOT ?",
            (item["network"], item["ends"], item["starts"], package_id)).fetchone():
        raise ValueError("this network already has a package in that time; "
                         "edit that one, or start this one after it expires")

    main, night_tracked = tracked(db, item, now)
    if night and data.get("night_left_gb") not in (None, ""):
        left = _bytes(data, "night_left_gb")
        if left > night:
            raise ValueError("night data left cannot exceed the night quota")
        item["night_adjust"] = night - left - night_tracked
    if data.get("left_gb") not in (None, ""):
        left = _bytes(data, "left_gb")
        if left > item["bytes"]:
            raise ValueError("data left cannot exceed the package size")
        overflow = max(0, night_tracked + item["night_adjust"] - night) if night else 0
        item["adjust"] = item["bytes"] - left - main - overflow

    values = [item[f] for f in FIELDS]
    if old:
        db.execute(f"UPDATE packages SET {', '.join(f + '=?' for f in FIELDS)} "
                   "WHERE id=?", [*values, package_id])
        db.execute("DELETE FROM package_alerts WHERE package_id=?", (package_id,))
    else:
        db.execute(f"INSERT INTO packages({', '.join(FIELDS)}) "
                   f"VALUES({','.join('?' * len(FIELDS))})", values)


def delete(db, package_id):
    db.execute("DELETE FROM packages WHERE id=?", (package_id,))
    db.execute("DELETE FROM package_alerts WHERE package_id=?", (package_id,))
