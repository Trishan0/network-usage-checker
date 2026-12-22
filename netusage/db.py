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


def get_setting(db, key, default):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, str(value)))
