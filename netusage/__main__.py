"""Command line: `python3 -m netusage [run|status|import]`."""
import argparse
import logging
import signal
import threading
import time
from datetime import date

from . import alerts, apps, db as database, history, net, queries, server, spikes, weekly
from .collector import Collector
from .quality import Quality, asleep
from .saver import Saver
from .speedtest import Speedtest

INTERVAL = 2


def run(port):
    db = database.connect()
    manager = net.NetworkManager()
    collector = Collector(db, manager)
    saver = Saver(db, manager, collector.boot, alerts.gated(db, "saver"))
    state = {"rx_rate": 0, "tx_rate": 0, "networks": []}
    quality = Quality(db)
    speed = Speedtest()
    web = server.make_server(
        lambda: {**state, "apps": apps.live(), "saver": saver.report,
                 "quality": quality.status}, port, speed=speed,
        restored=lambda: setattr(quality, "stale", True))
    threading.Thread(target=web.serve_forever, daemon=True).start()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logging.info("dashboard on http://127.0.0.1:%d", port)
    last = None
    next_spike_check = 0
    while not stop.is_set():
        try:
            now = time.monotonic()
            rx, tx = collector.tick(time.time())
            if last:
                seconds = now - last
                names = [r["alias"] or r["name"] for i in collector.active_names
                         for r in db.execute(
                             "SELECT name, alias FROM connections WHERE id=?", (i,))]
                state.update(rx_rate=int(rx / seconds), tx_rate=int(tx / seconds),
                             networks=names)
            last = now
            alerts.check(db, date.today(), alerts.gated(db, "limits"))
            alerts.check_packages(db, int(time.time()), alerts.gated(db, "packages"))
        except Exception:
            logging.exception("collection failed; retrying")
        try:
            saver.tick(int(time.time()), collector.active_names)
        except Exception:
            logging.exception("data saver failed; retrying")
        try:
            active, primary = collector.active_names, manager.primary()
            conn = primary if primary in active else next(iter(active), None)
            state["conn"] = conn
            quality.tick(time.time(), asleep(), conn, manager.wifi_enabled(), speed.running)
        except Exception:
            logging.exception("quality check failed; retrying")
        if time.monotonic() >= next_spike_check:
            next_spike_check = time.monotonic() + 60
            try:
                spikes.check(db, time.time(), alerts.notify)
            except Exception:
                logging.exception("spike check failed; retrying")
            try:
                weekly.check(db, time.time(), alerts.gated(db, "weekly"))
            except Exception:
                logging.exception("weekly summary failed; retrying")
        stop.wait(INTERVAL)
    collector.tick(time.time())
    saver.release(int(time.time()))
    web.shutdown()


def status():
    summary = queries.summary(database.connect(), date.today())
    for period, title in (("day", "Today"), ("week", "This week"),
                          ("month", "This month")):
        item = summary[period]
        print(f"{title:<11}{alerts.human(item['rx'] + item['tx']):>11}")
        for n in item["networks"]:
            print(f"  {n['name']:<28}{alerts.human(n['rx'] + n['tx']):>11}")


def import_history(dry_run):
    rows = history.run(database.connect(), dry_run)
    by_name = {}
    for _, _, conn, rx, tx in rows:
        by_name[conn[1]] = by_name.get(conn[1], 0) + rx + tx
    print("Would import:" if dry_run else "Imported:")
    for name, amount in sorted(by_name.items(), key=lambda i: -i[1]):
        print(f"  {name:<28}{alerts.human(amount):>12}")
    print(f"  {'Total':<28}{alerts.human(sum(by_name.values())):>12}")


def main():
    parser = argparse.ArgumentParser(prog="netusage")
    parser.add_argument("command", nargs="?", default="status",
                        choices=("run", "status", "import"))
    parser.add_argument("--dry-run", action="store_true",
                        help="with import: show the result without saving")
    parser.add_argument("--port", type=int, default=server.PORT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.command == "run":
        run(args.port)
    elif args.command == "import":
        import_history(args.dry_run)
    else:
        status()


main()
