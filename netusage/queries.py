"""Reports over the stored buckets. All calendar maths is in local time."""
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from . import apps, db as database

GROUPS = ("hour", "day", "week", "month", "year")
# Coarsest imported data each grouping can place: 0 fine, 1 daily, 2 monthly.
PLOTS = {"hour": 0, "day": 1, "week": 1, "month": 2, "year": 2}
MAX_POINTS = 2000
APPS_DB = Path("/var/lib/netusage/apps.db")


def stamp(day):
    """Unix time of local midnight at the start of `day`."""
    return int(datetime(day.year, day.month, day.day).timestamp())


def period_bounds(period, today, billing_day=1):
    """(first day, last day) of the day, week or billing month holding `today`."""
    if period == "day":
        return today, today
    if period == "week":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    year, month = today.year, today.month
    if today.day < billing_day:
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    start = date(year, month, billing_day)
    nxt = date(year + month // 12, month % 12 + 1, billing_day)
    return start, nxt - timedelta(days=1)


def label(moment, group):
    if group == "hour":
        return moment.strftime("%Y-%m-%d %H:00")
    if group == "day":
        return moment.strftime("%Y-%m-%d")
    if group == "week":
        return (moment.date() - timedelta(days=moment.weekday())).isoformat()
    return moment.strftime("%Y-%m" if group == "month" else "%Y")


def labels_between(first, last, group):
    moment = datetime(first.year, first.month, first.day)
    end = datetime(last.year, last.month, last.day) + timedelta(days=1)
    step = timedelta(hours=1) if group == "hour" else timedelta(days=1)
    out = {}
    while moment < end:
        out[label(moment, group)] = None
        if len(out) > MAX_POINTS:
            raise ValueError("range too long for this grouping")
        moment += step
    return list(out)


def display_name(row):
    return row["alias"] or row["name"] or row["id"]


def by_network(db, start, end):
    """Totals per network in [start, end). Profiles sharing a name are merged."""
    rows = db.execute(
        "SELECT c.id, c.name, c.alias, c.tag, c.type, SUM(u.rx) rx, SUM(u.tx) tx "
        "FROM all_usage u JOIN connections c ON c.id = u.conn_id "
        "WHERE u.bucket >= ? AND u.bucket < ? GROUP BY c.id", (start, end))
    merged = {}
    for r in rows:
        item = merged.setdefault(display_name(r), {
            "name": display_name(r), "tag": r["tag"], "type": r["type"],
            "rx": 0, "tx": 0})
        item["rx"] += r["rx"]
        item["tx"] += r["tx"]
        item["tag"] = item["tag"] or r["tag"]
    return sorted(merged.values(), key=lambda i: -(i["rx"] + i["tx"]))


def totals(rows):
    return {"rx": sum(r["rx"] for r in rows), "tx": sum(r["tx"] for r in rows)}


def by_app(start, end, path=APPS_DB, conns=None):
    """Per-app totals from the optional root monitor, or None if not installed.

    `local` is the part exchanged with the local network. `conns` limits the
    result to those network profiles.
    """
    if not Path(path).exists():
        return None
    db = None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='app_traffic'").fetchone():
            sql = ("SELECT app, SUM(rx), SUM(tx), SUM(lan * (rx + tx)) "
                   "FROM app_traffic WHERE bucket >= ? AND bucket < ?")
        elif conns is None:  # a monitor older than 0.2
            sql = ("SELECT app, SUM(rx), SUM(tx), 0 FROM app_usage "
                   "WHERE bucket >= ? AND bucket < ?")
        else:
            return []
        values = [start, end]
        if conns is not None:
            sql += f" AND conn IN ({','.join('?' * len(conns)) or 'NULL'})"
            values += conns
        rows = [{"name": n, "rx": rx, "tx": tx, "local": local}
                for n, rx, tx, local in db.execute(sql + " GROUP BY app", values)]
    except sqlite3.Error:
        return None
    finally:
        if db:
            db.close()
    return apps.merge(rows, ("rx", "tx", "local"))


def app_detail(db, first, last, name, path=APPS_DB):
    """One app over a range: what it used per day and on which network."""
    if not Path(path).exists():
        return None
    start, end = stamp(first), stamp(last + timedelta(days=1))
    names = {r["id"]: display_name(r) for r in db.execute("SELECT * FROM connections")}
    table = apps.installed()
    days, networks = {}, {}
    source = None
    try:
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        for bucket, raw, conn, rx, tx in source.execute(
                "SELECT bucket, app, conn, rx, tx FROM app_traffic "
                "WHERE bucket >= ? AND bucket < ?", (start, end)):
            if apps.resolve(raw, table)[0] != name:
                continue
            for totals_by, key in ((days, label(datetime.fromtimestamp(bucket), "day")),
                                   (networks, names.get(conn, "Network not recorded"))):
                item = totals_by.setdefault(key, {"name": key, "rx": 0, "tx": 0})
                item["rx"] += rx
                item["tx"] += tx
    except sqlite3.Error:
        return None
    finally:
        if source:
            source.close()
    return {"days": [days[k] for k in sorted(days, reverse=True)],
            "networks": sorted(networks.values(), key=lambda i: -(i["rx"] + i["tx"]))}


def report(db, first, last, group, network=None, apps_path=APPS_DB):
    if group not in GROUPS:
        raise ValueError("unknown grouping")
    if last < first:
        raise ValueError("'from' is after 'to'")
    series = {name: [0, 0] for name in labels_between(first, last, group)}
    start, end = stamp(first), stamp(last + timedelta(days=1))
    unplotted = {"rx": 0, "tx": 0}
    for r in db.execute(
            "SELECT u.bucket, u.res, u.rx, u.tx, c.id, c.name, c.alias FROM all_usage u "
            "JOIN connections c ON c.id = u.conn_id "
            "WHERE u.bucket >= ? AND u.bucket < ?", (start, end)):
        if network and display_name(r) != network:
            continue
        if r["res"] > PLOTS[group]:
            unplotted["rx"] += r["rx"]
            unplotted["tx"] += r["tx"]
            continue
        key = label(datetime.fromtimestamp(r["bucket"]), group)
        if key in series:
            series[key][0] += r["rx"]
            series[key][1] += r["tx"]
    networks = by_network(db, start, end)
    chosen = [n for n in networks if not network or n["name"] == network]
    conns = None
    if network:
        conns = [r["id"] for r in db.execute("SELECT * FROM connections")
                 if display_name(r) == network]
    per_app = by_app(start, end, apps_path, conns)
    return {
        "from": first.isoformat(), "to": last.isoformat(), "group": group,
        "series": [{"label": k, "rx": v[0], "tx": v[1]} for k, v in series.items()],
        "networks": networks, "total": totals(chosen), "apps": per_app,
        "unplotted": unplotted,
    }


def heatmap(db, first, last, network=None, now=None):
    """Average bytes in each hour of each weekday, Monday first.

    Quiet hours count as zero. Hours that have not ended, or that came before
    detailed records began, are left out; a cell with none of them is None.
    """
    oldest = db.execute("SELECT MIN(bucket) m FROM all_usage WHERE res = 0").fetchone()["m"]
    now = datetime.now().timestamp() if now is None else now
    cells = [[None] * 24 for _ in range(7)]
    if oldest is None:
        return {"from": None, "cells": cells}
    start = max(stamp(first), oldest)
    end = min(stamp(last + timedelta(days=1)), now)
    hours = {}  # start of a counted hour -> bytes
    moment = datetime.fromtimestamp(start).replace(minute=0, second=0, microsecond=0)
    while (moment + timedelta(hours=1)).timestamp() <= end:
        hours[moment] = 0
        moment += timedelta(hours=1)
    for r in db.execute(
            "SELECT u.bucket, u.rx + u.tx total, c.id, c.name, c.alias FROM all_usage u "
            "JOIN connections c ON c.id = u.conn_id "
            "WHERE u.res = 0 AND u.bucket >= ? AND u.bucket < ?", (start, end)):
        if network and display_name(r) != network:
            continue
        hour = datetime.fromtimestamp(r["bucket"]).replace(minute=0, second=0, microsecond=0)
        if hour in hours:
            hours[hour] += r["total"]
    sums, counts = defaultdict(int), defaultdict(int)
    for hour, amount in hours.items():
        sums[hour.weekday(), hour.hour] += amount
        counts[hour.weekday(), hour.hour] += 1
    for (day, hour), count in counts.items():
        cells[day][hour] = sums[day, hour] // count
    return {"from": datetime.fromtimestamp(start).date().isoformat(), "cells": cells}


def summary(db, today):
    billing = int(database.get_setting(db, "billing_day", 1))
    out = {}
    for period in ("day", "week", "month"):
        first, last = period_bounds(period, today, billing)
        rows = by_network(db, stamp(first), stamp(last + timedelta(days=1)))
        out[period] = {"from": first.isoformat(), "to": last.isoformat(),
                       "networks": rows, **totals(rows)}
    month = out["month"]
    first, last = date.fromisoformat(month["from"]), date.fromisoformat(month["to"])
    elapsed = (datetime.now().timestamp() - stamp(first)) / (
        stamp(last + timedelta(days=1)) - stamp(first))
    tracked = db.execute("SELECT MIN(bucket) m FROM all_usage").fetchone()["m"]
    # A forecast from a partly tracked month would be badly low, so skip it.
    full = tracked is not None and tracked <= stamp(first + timedelta(days=1))
    month["forecast"] = (int((month["rx"] + month["tx"]) / elapsed)
                         if full and elapsed > 0.1 else None)
    return out
