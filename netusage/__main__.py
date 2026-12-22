"""Command line: `python3 -m netusage [run|status]`."""
import argparse
import logging
import signal
import threading
import time
from datetime import date

from . import alerts, db as database, net, queries, server
from .collector import Collector

INTERVAL = 2


def run(port):
    db = database.connect()
    collector = Collector(db, net.NetworkManager())
    state = {"rx_rate": 0, "tx_rate": 0, "networks": []}
    web = server.make_server(lambda: dict(state), port)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logging.info("dashboard on http://127.0.0.1:%d", port)
    last = None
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
            alerts.check(db, date.today())
        except Exception:
            logging.exception("collection failed; retrying")
        stop.wait(INTERVAL)
    collector.tick(time.time())
    web.shutdown()


def status():
    summary = queries.summary(database.connect(), date.today())
    for period, title in (("day", "Today"), ("week", "This week"),
                          ("month", "This month")):
        item = summary[period]
        print(f"{title:<11}{alerts.human(item['rx'] + item['tx']):>11}")
        for n in item["networks"]:
            print(f"  {n['name']:<28}{alerts.human(n['rx'] + n['tx']):>11}")


def main():
    parser = argparse.ArgumentParser(prog="netusage")
    parser.add_argument("command", nargs="?", default="status",
                        choices=("run", "status"))
    parser.add_argument("--port", type=int, default=server.PORT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run(args.port) if args.command == "run" else status()


main()
