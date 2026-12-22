"""Spike alerts: say which app is eating data while it can still be stopped."""
import math
from pathlib import Path

from . import db as database
from . import queries
from .alerts import human

GB = 1024 ** 3
DEFAULT_GB = 2


def settings(db, apps_path=queries.APPS_DB):
    return {"on": database.get_setting(db, "spike_on", "1") == "1",
            "gb": float(database.get_setting(db, "spike_gb", DEFAULT_GB)),
            "available": Path(apps_path).exists()}


def save(db, on, gb):
    gb = float(gb)
    if not math.isfinite(gb) or not 0 < gb <= 1_000_000:
        raise ValueError("the spike size must be above zero")
    database.set_setting(db, "spike_on", "1" if on is True else "")
    database.set_setting(db, "spike_gb", gb)
    db.execute("DELETE FROM spikes")  # judge every app afresh at the new size


def check(db, now, send, apps_path=queries.APPS_DB):
    """Notify once when an app passes the size within half an hour.

    The window is the current and previous 15-minute records, so it spans 15 to
    30 minutes. Local traffic uses no package and is left out.
    """
    config = settings(db, apps_path)
    if not config["on"]:
        return
    start = (int(now) // database.BUCKET - 1) * database.BUCKET
    rows = queries.by_app(start, int(now) + database.BUCKET, apps_path)
    if rows is None:
        return
    used = {r["name"]: r["rx"] + r["tx"] - r["local"] for r in rows}
    size = config["gb"] * GB
    for row in db.execute("SELECT app FROM spikes").fetchall():
        if used.get(row["app"], 0) < size / 2:  # quiet again: ready for the next one
            db.execute("DELETE FROM spikes WHERE app=?", (row["app"],))
    for app, amount in used.items():
        if amount < size:
            continue
        added = db.execute("INSERT OR IGNORE INTO spikes VALUES(?)", (app,)).rowcount
        db.commit()  # saved first, so a restart cannot repeat the notification
        if added:
            send(f"{app} is using a lot of data",
                 f"{human(amount)} in the last 30 minutes.", False)
    db.commit()
