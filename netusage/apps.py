"""Friendly names and icons for apps, and the monitor's live speeds.

Names are resolved when shown, not when recorded, so better rules also apply to
older records.
"""
import json
import os
import shlex
import time
from configparser import ConfigParser, Error
from functools import lru_cache
from pathlib import Path

LIVE_PATH = Path("/run/netusage/live.json")
# Processes that belong to an app but carry another name.
HELPERS = {
    "chrome": "google-chrome", "chrome_crashpad": "google-chrome",
    "firefox-bin": "firefox", "firefox-esr": "firefox", "Web Content": "firefox",
    "Isolated Web Co": "firefox", "WebExtensions": "firefox",
    "Socket Process": "firefox", "Privileged Cont": "firefox",
    "RDD Process": "firefox", "Utility Process": "firefox",
}
# Launchers that would wrongly lend their entry's name to everything they run.
LAUNCHERS = {"env", "sh", "bash", "python", "python3", "flatpak", "snap", "gjs",
             "java", "node", "sudo", "pkexec", "gnome-terminal"}


def data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(p) for p in [home, *shared.split(":"),
                              "/var/lib/snapd/desktop",
                              "/var/lib/flatpak/exports/share"] if p]


def index(dirs):
    """Map the ways a process may be named to (app name, icon), from .desktop files."""
    by_id, by_hint = {}, {}
    for folder in dirs:
        for path in sorted((folder / "applications").glob("*.desktop")):
            parser = ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
                entry = parser["Desktop Entry"]
                words = shlex.split(entry.get("Exec", ""))
            except (Error, OSError, KeyError, ValueError):
                continue
            if not entry.get("Name"):
                continue
            app = (entry["Name"], entry.get("Icon", ""))
            stem = path.stem.lower()
            for key in (stem, stem.split("_")[-1], stem.split(".")[-1]):
                by_id.setdefault(key, app)
            if entry.get("NoDisplay", "").lower() == "true":
                continue
            program = os.path.basename(words[0]).lower() if words else ""
            for key in (entry.get("StartupWMClass", "").lower(), program):
                if key and key not in LAUNCHERS:
                    by_hint.setdefault(key, app)
    return {**by_hint, **by_id}


@lru_cache(maxsize=1)
def _cached(_period):
    return index(data_dirs())


def installed():
    return _cached(int(time.time() // 300))


def resolve(raw, table):
    key = HELPERS.get(raw, raw).lower()
    return table.get(key, (HELPERS.get(raw, raw), ""))


def merge(rows, fields, table=None):
    """Join rows that belong to one app, adding up `fields`."""
    table = installed() if table is None else table
    merged = {}
    for row in rows:
        name, _ = resolve(row["name"], table)
        item = merged.setdefault(name, {"name": name, **{f: 0 for f in fields}})
        for f in fields:
            item[f] += row[f]
    return sorted(merged.values(), key=lambda i: -sum(i[f] for f in fields[:2]))


def icon_file(name, table=None, dirs=None):
    """The image for an app name. Only paths named by installed apps are served."""
    table = installed() if table is None else table
    icon = next((i for n, i in table.values() if n == name and i), "")
    if not icon:
        return None
    if icon.startswith("/"):
        path = Path(icon)
        return path if path.suffix in (".png", ".svg") and path.is_file() else None
    for folder in data_dirs() if dirs is None else dirs:
        for sub in ("icons/hicolor/scalable/apps", "icons/hicolor/48x48/apps",
                    "icons/hicolor/64x64/apps", "icons/hicolor/128x128/apps",
                    "icons/hicolor/256x256/apps", "icons/Yaru/48x48/apps", "pixmaps"):
            for suffix in (".svg", ".png"):
                path = folder / sub / (icon + suffix)
                if path.is_file():
                    return path
    return None


def live(path=LIVE_PATH, now=None):
    """Apps moving data right now, or [] if the monitor is not reporting."""
    try:
        data = json.loads(Path(path).read_text())
        if (now or time.time()) - data["time"] > 15:
            return []
        rows = [{"name": a["app"], "rx_rate": a["rx_rate"], "tx_rate": a["tx_rate"]}
                for a in data["apps"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [r for r in merge(rows, ("rx_rate", "tx_rate"))
            if r["rx_rate"] + r["tx_rate"] >= 1024][:8]
