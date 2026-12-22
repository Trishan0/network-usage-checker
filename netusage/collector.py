"""Turns raw interface counters into per-connection usage."""
from . import db as database
from . import net


def delta(previous, current, boot):
    """Bytes (rx, tx) since the previous reading of one interface.

    previous: stored state or None; current: (ifindex, rx, tx).
    """
    ifindex, rx, tx = current
    if previous is None:
        return None
    if (previous["boot_id"] != boot or previous["ifindex"] != ifindex
            or rx < previous["rx"] or tx < previous["tx"]):
        return rx, tx  # reboot, replug or reset: counters restarted from zero
    return rx - previous["rx"], tx - previous["tx"]


class Collector:
    def __init__(self, db, manager, sys_net=net.SYS_NET, boot=None):
        self.db, self.manager, self.sys_net = db, manager, sys_net
        self.boot = boot or net.boot_id()
        self.active_names = []

    def tick(self, now):
        """Record everything since the last tick. Returns total (rx, tx)."""
        active = self.manager.active()
        total_rx = total_tx = 0
        names = []
        first_run = not database.get_setting(self.db, "initialised", "")
        for iface in net.physical_interfaces(self.sys_net):
            current = net.read_counters(iface, self.sys_net)
            if current is None:
                continue
            previous = self.db.execute(
                "SELECT * FROM iface_state WHERE iface=?", (iface,)).fetchone()
            conn = active.get(iface)
            if conn:
                database.save_connection(self.db, *conn)
                names.append(conn[0])
            conn_id = conn[0] if conn else None
            # An adapter first seen after installation (a new USB tether) has
            # counted only since it appeared, so all of it belongs to us.
            if previous is None and not first_run:
                previous = {"boot_id": None, "ifindex": None, "rx": 0, "tx": 0,
                            "conn_id": conn_id}
            change = delta(previous, current, self.boot)
            if change:
                rx, tx = change
                # Bytes before this tick travelled over the earlier network.
                same_boot = previous["boot_id"] == self.boot
                owner = (previous["conn_id"] if same_boot else None) or conn_id
                if not owner and (rx or tx):
                    owner = net.UNKNOWN
                    database.save_connection(self.db, owner, "Unknown network", "")
                database.add_usage(self.db, now, owner, rx, tx)
                total_rx += rx
                total_tx += tx
            self.db.execute(
                "INSERT OR REPLACE INTO iface_state VALUES(?,?,?,?,?,?)",
                (iface, self.boot, *current, conn_id))
        database.set_setting(self.db, "initialised", "1")
        if not database.get_setting(self.db, "tracking_since", ""):
            # An existing database may predate this setting.
            oldest = self.db.execute("SELECT MIN(bucket) FROM usage").fetchone()[0]
            database.set_setting(self.db, "tracking_since", int(oldest or now))
        self.db.commit()
        self.active_names = names
        return total_rx, total_tx
