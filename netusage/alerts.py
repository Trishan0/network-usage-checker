"""Usage limits and desktop notifications."""
import subprocess
from datetime import timedelta

from . import db as database
from . import packages, queries

THRESHOLDS = (100, 80)
NAMES = {"day": "Daily", "week": "Weekly", "month": "Monthly"}
# Kinds of notification that can be switched off. Spike alerts have their own switch.
KINDS = ("limits", "packages", "saver", "weekly")


def human(n):
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2)):
        if n >= size:
            return f"{n / size:.2f} {unit}"
    return f"{n / 1024 ** 2:.2f} MB"


def used(db, limit, today):
    billing = int(database.get_setting(db, "billing_day", 1))
    first, last = queries.period_bounds(limit["period"], today, billing)
    rows = queries.by_network(
        db, queries.stamp(first), queries.stamp(last + timedelta(days=1)))
    if limit["scope"] == "network":
        rows = [r for r in rows if r["name"] == limit["target"]]
    elif limit["scope"] == "tag":
        rows = [r for r in rows if r["tag"] == limit["target"]]
    total = queries.totals(rows)
    return queries.stamp(first), total["rx"] + total["tx"]


def notify(title, body, critical):
    subprocess.run(
        ["notify-send", "--app-name=Network Usage",
         "--urgency=" + ("critical" if critical else "normal"), "--", title, body],
        check=False, timeout=10)


def wanted(db, kind):
    return database.get_setting(db, "notify_" + kind, "1") == "1"


def gated(db, kind, send=notify):
    """`send`, silent while that kind is switched off.

    The checks still record what they would have said, so switching a kind back
    on does not release a backlog.
    """
    def quiet(title, body, critical):
        if wanted(db, kind):
            send(title, body, critical)
    return quiet


def check_packages(db, now, send=notify):
    """Warn at 80% and 100% of a package, and a day before unused data expires."""
    for item in packages.all_statuses(db, now, active_only=True):
        reached = [t for t in THRESHOLDS if item["used"] * 100 >= item["bytes"] * t]
        # Threshold 0 marks the expiry warning.
        if item["ends"] - now <= packages.DAY and item["left"] > 0:
            reached.append(0)
        new = [t for t in reached if not db.execute(
            "SELECT 1 FROM package_alerts WHERE package_id=? AND threshold=?",
            (item["id"], t)).fetchone()]
        if not new:
            continue
        what = " ".join(filter(None, (item["network"], item["name"], "package")))
        if max(new):
            send(f"{what}: {max(new)}% used",
                 f"{human(max(0, item['left']))} of {human(item['bytes'])} left.",
                 max(new) >= 100)
        if 0 in new:
            send(f"{what} expires soon",
                 f"{human(item['left'])} is still unused.", False)
        for t in reached:
            db.execute("INSERT OR IGNORE INTO package_alerts VALUES(?,?)",
                       (item["id"], t))
    db.commit()


def check(db, today, send=notify):
    """Notify once per limit, period and threshold."""
    for limit in db.execute("SELECT * FROM limits").fetchall():
        start, amount = used(db, limit, today)
        reached = [t for t in THRESHOLDS if amount * 100 >= limit["bytes"] * t]
        new = [t for t in reached if not db.execute(
            "SELECT 1 FROM alerts_sent WHERE limit_id=? AND period_start=? "
            "AND threshold=?", (limit["id"], start, t)).fetchone()]
        if not new:
            continue
        where = limit["target"] or "all networks"
        send(f"{NAMES[limit['period']]} data limit: {max(new)}% reached",
             f"{human(amount)} of {human(limit['bytes'])} used on {where}.",
             max(new) >= 100)
        # Mark lower thresholds too, so 80% does not fire after 100%.
        for t in reached:
            db.execute("INSERT OR IGNORE INTO alerts_sent VALUES(?,?,?)",
                       (limit["id"], start, t))
    db.commit()
