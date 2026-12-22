"""A summary of the last whole Monday-to-Sunday week, and one notice about it."""
import sqlite3
from datetime import datetime, timedelta

from . import db as database
from . import queries
from .alerts import human

NOTIFY_HOUR = 8  # not in the small hours of Monday


def _monday(day):
    return day - timedelta(days=day.weekday())


def _covers(oldest, first):
    """Whether records begin by the end of that week's first day."""
    return oldest is not None and oldest < queries.stamp(first + timedelta(days=1))


def _week(db, first, apps_path):
    report = queries.report(db, first, first + timedelta(days=6), "week", apps_path=apps_path)
    # The plotted series, not the total: month-only imports sit on one date.
    total = sum(p["rx"] + p["tx"] for p in report["series"])
    oldest = db.execute("SELECT MIN(bucket) m FROM all_usage").fetchone()["m"]
    rest = report["unplotted"]
    return report, total, _covers(oldest, first) and not rest["rx"] + rest["tx"]


def _app_records_begin(apps_path):
    try:
        source = sqlite3.connect(f"file:{apps_path}?mode=ro", uri=True, timeout=5)
        try:
            return source.execute("SELECT MIN(bucket) FROM app_traffic").fetchone()[0]
        finally:
            source.close()
    except sqlite3.Error:
        return None


def summary(db, today, apps_path=queries.APPS_DB):
    """Last week's figures, or None if nothing was recorded."""
    first = _monday(today) - timedelta(days=7)
    report, total, whole = _week(db, first, apps_path)
    if not total:
        return None
    _, before, before_whole = _week(db, first - timedelta(days=7), apps_path)
    apps = []
    if report["apps"] and _covers(_app_records_begin(apps_path), first):
        ranked = sorted(((a["rx"] + a["tx"] - a["local"], a["name"]) for a in report["apps"]),
                        reverse=True)
        apps = [{"name": name, "bytes": used} for used, name in ranked[:3] if used > 0]
    top = report["networks"][0] if whole and report["networks"] else None
    # If most of it has no known network, naming the next one would mislead.
    unnamed = {queries.display_name(r) for r in db.execute(
        "SELECT * FROM connections WHERE id IN ('earlier', 'unknown')")}
    if top and top["name"] in unnamed:
        top = None
    return {
        "from": first.isoformat(), "to": (first + timedelta(days=6)).isoformat(),
        "total": total, "partial": not whole,
        "change": round(100 * (total - before) / before)
        if whole and before_whole and before else None,
        "apps": apps, "network": top["name"] if top else None,
    }


def text(data):
    parts = []
    if data["change"] is not None:
        parts.append(f"{abs(data['change'])}% {'more' if data['change'] >= 0 else 'less'} "
                     "than the week before.")
    if data["apps"]:
        top = data["apps"][0]
        parts.append(f"Most used: {top['name']}, {human(top['bytes'])}.")
    if data["partial"]:
        parts.append("Records for that week are incomplete.")
    return " ".join(parts) or "Open the dashboard for details."


def check(db, now, send, apps_path=queries.APPS_DB):
    """Notify once a week, on Monday morning or when the computer is next on."""
    moment = datetime.fromtimestamp(now)
    this_week = _monday(moment.date()).isoformat()
    marker = database.get_setting(db, "summary_week", "")
    if marker == this_week or (marker and moment.weekday() == 0 and moment.hour < NOTIFY_HOUR):
        return
    # Saved before sending, so a restart cannot repeat it. A new install only
    # notes the week, so nothing fires at once.
    database.set_setting(db, "summary_week", this_week)
    db.commit()
    data = summary(db, moment.date(), apps_path) if marker else None
    if data:
        send(f"Last week: {human(data['total'])}", text(data), False)
