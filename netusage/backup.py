"""Save the history to one file, and bring it back.

A restore copies rows into the existing database, so the running tracker is not
disturbed. What describes this boot (interface counters, metered marks, spikes
already announced) is never taken from a backup: old counters would be read as a
large burst of new usage.
"""
import os
import sqlite3
import time
from pathlib import Path

TABLES = ("usage", "history", "connections", "limits", "alerts_sent", "packages",
          "package_alerts", "latency", "outages", "speedtests", "settings")
REQUIRED = {"usage", "connections", "settings"}
KEEP_SETTINGS = ("initialised", "summary_week")  # about this computer, not its history
SAFETY = "before-restore-{}.db"  # never overwritten by a later restore


def folder(db):
    return Path(db.execute("PRAGMA database_list").fetchone()[2]).parent


def copy_to(db, path):
    """A consistent copy of the live database, readable only by its owner."""
    Path(path).unlink(missing_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_EXCL, 0o600))
    target = sqlite3.connect(path)
    try:
        db.backup(target)
    finally:
        target.close()


def _columns(db, table):
    return {r[1]: r[2].upper() for r in db.execute(f"PRAGMA table_info({table})")}


def _read(db, path):
    """{table: (columns, rows)} from a backup, or ValueError if it is not one."""
    source = None
    try:
        source = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("the backup file is damaged")
        found = {r[0] for r in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED <= found:
            raise ValueError("this is not a Network Usage backup")
        out = {}
        for table in TABLES:
            mine = _columns(db, table)
            theirs = _columns(source, table) if table in found else {}
            shared = [c for c in mine if c in theirs]
            if not shared:
                continue
            rows = source.execute(f"SELECT {','.join(shared)} FROM {table}").fetchall()
            for row in rows:
                for column, value in zip(shared, row):
                    if mine[column] == "INTEGER" and not isinstance(value, (int, type(None))):
                        raise ValueError(f"the backup has a bad value in {table}")
            out[table] = shared, rows
        return out
    except sqlite3.Error:
        raise ValueError("this is not a Network Usage backup, or it is damaged") from None
    finally:
        if source:
            source.close()


def restore(db, path):
    """Replace the history with that of the backup at `path`."""
    data = _read(db, path)  # everything is checked before anything changes
    db.commit()
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 10**9:09d}"
    copy_to(db, folder(db) / SAFETY.format(stamp))
    with db:
        db.execute("BEGIN IMMEDIATE")
        for table in TABLES:
            columns, rows = data.get(table, ((), ()))
            # Networks seen since the backup stay, or new usage would have no name.
            if table == "settings":
                marks = ",".join("?" * len(KEEP_SETTINGS))
                db.execute(f"DELETE FROM settings WHERE key NOT IN ({marks})", KEEP_SETTINGS)
                rows = [r for r in rows if r[columns.index("key")] not in KEEP_SETTINGS]
            elif table != "connections":
                db.execute(f"DELETE FROM {table}")
            if rows:
                db.executemany(
                    f"INSERT OR REPLACE INTO {table}({','.join(columns)}) "
                    f"VALUES({','.join('?' * len(columns))})", [tuple(r) for r in rows])
