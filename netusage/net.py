"""Physical interfaces, their byte counters and the active NetworkManager profile."""
from pathlib import Path

SYS_NET = Path("/sys/class/net")
UNKNOWN = "unknown"


def physical_interfaces(root=SYS_NET):
    """Real adapters only. VPN tunnels, bridges and veths have no `device` link,
    and counting them would count the same bytes twice."""
    return sorted(p.name for p in root.iterdir()
                  if (p / "device").exists() or p.name.startswith("bnep"))


def read_counters(iface, root=SYS_NET):
    """Return (ifindex, rx_bytes, tx_bytes), or None if the adapter vanished."""
    base = root / iface
    try:
        return tuple(int((base / f).read_text()) for f in
                     ("ifindex", "statistics/rx_bytes", "statistics/tx_bytes"))
    except OSError:
        return None


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


class NetworkManager:
    def __init__(self):
        import gi
        gi.require_version("NM", "1.0")
        from gi.repository import GLib, NM
        self._context = GLib.MainContext.default()
        self._client = NM.Client.new(None)

    def wifi_profiles(self):
        """Map SSID -> (profile uuid, profile name, type) for saved Wi-Fi."""
        found = {}
        for profile in self._client.get_connections():
            wireless = profile.get_setting_wireless()
            if wireless and wireless.get_ssid():
                ssid = wireless.get_ssid().get_data().decode(errors="replace")
                found[ssid] = (profile.get_uuid(), profile.get_id(),
                               profile.get_connection_type())
        return found

    def active(self):
        """Map interface name -> (profile uuid, profile name, type)."""
        while self._context.iteration(False):
            pass
        found = {}
        for ac in self._client.get_active_connections():
            if ac.get_vpn():  # it may list the Wi-Fi adapter as its device
                continue
            kind = ac.get_connection_type()
            for device in ac.get_devices():
                for name in (device.get_iface(), device.get_ip_iface()):
                    if name:
                        found[name] = (ac.get_uuid(), ac.get_id(), kind)
        return found
