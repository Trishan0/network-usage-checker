"""SQLite storage. Usage is kept in 15-minute UTC buckets.

Fifteen minutes (not an hour) so that local midnight falls on a bucket edge in
every time zone, including +05:30 and +05:45.
"""
import os
import sqlite3
from pathlib import Path

BUCKET = 900

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage(
  bucket INTEGER, conn_id TEXT, rx INTEGER, tx INTEGER,
  PRIMARY KEY(bucket, conn_id));
-- Imported from before installation. res: 0 = fine, 1 = day only, 2 = month only.
CREATE TABLE IF NOT EXISTS history(
  bucket INTEGER, conn_id TEXT, res INTEGER, rx INTEGER, tx INTEGER,
  PRIMARY KEY(bucket, conn_id, res));
CREATE VIEW IF NOT EXISTS all_usage AS
  SELECT bucket, conn_id, 0 AS res, rx, tx FROM usage
  UNION ALL SELECT bucket, conn_id, res, rx, tx FROM history;
CREATE TABLE IF NOT EXISTS connections(
  id TEXT PRIMARY KEY, name TEXT, type TEXT,
  alias TEXT NOT NULL DEFAULT '', tag TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS iface_state(
  iface TEXT PRIMARY KEY, boot_id TEXT, ifindex INTEGER,
  rx INTEGER, tx INTEGER, conn_id TEXT);
CREATE TABLE IF NOT EXISTS limits(
  id INTEGER PRIMARY KEY, period TEXT, scope TEXT, target TEXT, bytes INTEGER,
  UNIQUE(period, scope, target));
CREATE TABLE IF NOT EXISTS alerts_sent(
  limit_id INTEGER, period_start INTEGER, threshold INTEGER,
  PRIMARY KEY(limit_id, period_start, threshold));
-- starts and ends are Unix times; adjust is the user's balance correction.
CREATE TABLE IF NOT EXISTS packages(
  id INTEGER PRIMARY KEY, network TEXT, name TEXT, bytes INTEGER,
  starts INTEGER, ends INTEGER, adjust INTEGER,
  night_from INTEGER, night_to INTEGER, night_bytes INTEGER, night_adjust INTEGER);
CREATE TABLE IF NOT EXISTS package_alerts(
  package_id INTEGER, threshold INTEGER, PRIMARY KEY(package_id, threshold));
-- Networks the data saver marked as metered, to put back later.
CREATE TABLE IF NOT EXISTS metered(conn_id TEXT PRIMARY KEY, original TEXT, boot_id TEXT);
-- Apps already reported for the data spike they are in.
CREATE TABLE IF NOT EXISTS spikes(app TEXT PRIMARY KEY);
-- Quality checks per hour, and the outages they found.
CREATE TABLE IF NOT EXISTS latency(
  bucket INTEGER, conn_id TEXT, sent INTEGER, lost INTEGER, timed INTEGER,
  ms_sum INTEGER, ms_max INTEGER, PRIMARY KEY(bucket, conn_id));
CREATE TABLE IF NOT EXISTS outages(
  id INTEGER PRIMARY KEY, conn_id TEXT, start INTEGER, end INTEGER, kind TEXT);
-- Speed tests; down and up are bytes per second, used the data they cost.
CREATE TABLE IF NOT EXISTS speedtests(
  id INTEGER PRIMARY KEY, ts INTEGER, conn_id TEXT, ms INTEGER,
  down INTEGER, up INTEGER, used INTEGER);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


def data_dir():
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(os.environ.get("NETUSAGE_DATA") or Path(base) / "netusage")


def connect(path=None):
    if path is None:
        data_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        path = data_dir() / "usage.db"
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")  # no disk sync on every 2 s commit
    db.executescript(SCHEMA)
    return db


def add_usage(db, ts, conn_id, rx, tx):
    if rx <= 0 and tx <= 0:
        return
    db.execute(
        "INSERT INTO usage VALUES(?,?,?,?) ON CONFLICT(bucket, conn_id) "
        "DO UPDATE SET rx = rx + excluded.rx, tx = tx + excluded.tx",
        (int(ts) // BUCKET * BUCKET, conn_id, rx, tx))


def save_connection(db, conn_id, name, kind):
    db.execute(
        "INSERT INTO connections(id, name, type) VALUES(?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, type = excluded.type",
        (conn_id, name, kind))


def edit_connection(db, conn_id, alias, tag):
    """Rename or retag a network, moving any limits that follow the old value."""
    old = db.execute("SELECT name, alias, tag FROM connections WHERE id=?",
                     (conn_id,)).fetchone()
    if old is None:
        raise ValueError("unknown network")
    db.execute("UPDATE connections SET alias=?, tag=? WHERE id=?",
               (alias, tag, conn_id))
    moves = (("network", old["alias"] or old["name"], alias or old["name"],
              "COALESCE(NULLIF(alias, ''), name)"),
             ("tag", old["tag"], tag, "tag"))
    for scope, before, after, column in moves:
        if not before or not after or before == after or db.execute(
                f"SELECT 1 FROM connections WHERE {column}=?", (before,)).fetchone():
            continue
        if scope == "network":
            db.execute("UPDATE packages SET network=? WHERE network=?", (after, before))
        # A limit already set on the new value wins over the one being moved.
        db.execute("UPDATE OR IGNORE limits SET target=? WHERE scope=? AND target=?",
                   (after, scope, before))
        db.execute("DELETE FROM limits WHERE scope=? AND target=?", (scope, before))


def get_setting(db, key, default):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, str(value)))
