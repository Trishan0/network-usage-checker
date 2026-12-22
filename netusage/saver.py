"""Data saver: mark a network as metered while its package is nearly used up.

Ubuntu's automatic updates wait on metered networks. The change is made with
`nmcli --temporary`, so the saved profile is never altered and a reboot undoes
it. A value the user chose themselves is left alone.
"""
import logging

from . import db as database
from . import packages
from .queries import display_name

THRESHOLD = 80
RETRY = 300  # seconds before trying a refused change again


def needy(db, now):
    """Names of networks whose running package should be saved."""
    out = set()
    for p in packages.all_statuses(db, now, active_only=True):
        night = (p["night_bytes"] and p["night_left"] > 0
                 and packages.at_night(now, p["night_from"], p["night_to"]))
        if p["used"] * 100 >= p["bytes"] * THRESHOLD and not night:
            out.add(p["network"])
    return out


class Saver:
    """manager: has metered(id) -> (profile value, device is metered),
    set_metered(id, value) -> error text or None, and primary() -> id."""

    def __init__(self, db, manager, boot, notify):
        self.db, self.manager, self.boot, self.notify = db, manager, boot, notify
        self.retry = {}   # id -> when to try again
        self.errors = {}  # id -> what went wrong
        self.report = {"marked": [], "notes": []}

    def names(self):
        return {r["id"]: display_name(r)
                for r in self.db.execute("SELECT * FROM connections")}

    def change(self, conn_id, value, now):
        if self.retry.get(conn_id, 0) > now:
            return False
        self.db.commit()  # do not hold the database locked while nmcli runs
        error = self.manager.set_metered(conn_id, value)
        if error:
            if conn_id not in self.errors:
                logging.warning("data saver: %s", error)
            self.retry[conn_id], self.errors[conn_id] = now + RETRY, error
            return False
        self.retry.pop(conn_id, None)
        self.errors.pop(conn_id, None)
        return True

    def forget(self, conn_id):
        self.db.execute("DELETE FROM metered WHERE conn_id=?", (conn_id,))

    def restore(self, row, now):
        current, _ = self.manager.metered(row["conn_id"])
        # Anything but "yes" means the user has since chosen something else.
        if current != "yes" or self.change(row["conn_id"], row["original"], now):
            self.forget(row["conn_id"])

    def tick(self, now, active):
        """Bring the metered marks in line. active: ids of connected profiles."""
        # A temporary mark normally vanishes on reboot, but it reaches disk if
        # the user saved that profile meanwhile, so check before forgetting it.
        for row in self.db.execute("SELECT * FROM metered WHERE boot_id != ?",
                                   (self.boot,)).fetchall():
            self.restore(row, now)
        on = database.get_setting(self.db, "data_saver", "") == "1"
        wanted = needy(self.db, now) if on else set()
        names = self.names()
        notes = []
        for row in self.db.execute("SELECT * FROM metered").fetchall():
            if names.get(row["conn_id"]) not in wanted:
                self.restore(row, now)
        marked = {r["conn_id"] for r in self.db.execute("SELECT conn_id FROM metered")}
        for conn_id in active:
            name = names.get(conn_id)
            if name not in wanted:
                continue
            if conn_id not in marked:
                current, device = self.manager.metered(conn_id)
                if current is None:
                    continue
                if current == "no":
                    notes.append(f"{name} is set to not metered, so it was left alone.")
                elif current == "yes" or device:
                    notes.append(f"Ubuntu already treats {name} as metered.")
                else:
                    # Recorded first, so a crash cannot leave a mark nobody undoes.
                    self.db.execute("INSERT INTO metered VALUES(?,?,?)",
                                    (conn_id, current, self.boot))
                    if self.change(conn_id, "yes", now):
                        marked.add(conn_id)
                        self.notify("Data saver is on for " + name,
                                    "Automatic updates will wait until the package is renewed.",
                                    False)
                    else:
                        self.forget(conn_id)
            primary = self.manager.primary()
            if conn_id in marked and primary and primary != conn_id:
                notes.append(f"Apps are using another connection than {name}, "
                             "so they may not see that it is metered.")
        for conn_id in list(self.errors):
            if conn_id not in marked and names.get(conn_id) not in wanted:
                del self.errors[conn_id]
                self.retry.pop(conn_id, None)
        notes += [f"Could not change {names.get(i, i)}: {e}" for i, e in self.errors.items()]
        self.report = {"marked": sorted({names.get(i, i) for i in marked}), "notes": notes}
        self.db.commit()

    def release(self, now):
        """Undo every mark, when the tracker stops."""
        self.retry.clear()
        for row in self.db.execute("SELECT * FROM metered").fetchall():
            self.restore(row, now)
        self.db.commit()
