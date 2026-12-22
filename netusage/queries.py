"""Reports over the stored buckets. All calendar maths is in local time."""
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from . import db as database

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


def by_app(start, end, path=APPS_DB):
    """Per-app totals from the optional root monitor, or None if not installed."""
    if not Path(path).exists():
        return None
    db = None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        return [{"name": n, "rx": rx, "tx": tx} for n, rx, tx in db.execute(
            "SELECT app, SUM(rx), SUM(tx) FROM app_usage WHERE bucket >= ? "
            "AND bucket < ? GROUP BY app ORDER BY SUM(rx) + SUM(tx) DESC",
            (start, end))]
    except sqlite3.Error:
        return None
    finally:
        if db:
            db.close()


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
    apps = by_app(start, end, apps_path)
    return {
        "from": first.isoformat(), "to": last.isoformat(), "group": group,
        "series": [{"label": k, "rx": v[0], "tx": v[1]} for k, v in series.items()],
        "networks": networks, "total": totals(chosen), "apps": apps,
        "unplotted": unplotted,
    }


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
