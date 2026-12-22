"""Physical interfaces, their byte counters and the active NetworkManager profile."""
import subprocess
import time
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
        self._nm = NM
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

    def metered(self, uuid):
        """(profile setting "yes"/"no"/"unknown", whether it counts as metered now).

        The first is None when there is no such profile.
        """
        profile = self._client.get_connection_by_uuid(uuid)
        if profile is None:
            return None, False
        nm = self._nm
        value = {nm.Metered.YES: "yes", nm.Metered.NO: "no"}.get(
            profile.get_setting_connection().get_metered(), "unknown")
        yes = (nm.Metered.YES, nm.Metered.GUESS_YES)
        now = any(d.get_metered() in yes
                  for ac in self._client.get_active_connections() if ac.get_uuid() == uuid
                  for d in ac.get_devices())
        return value, now

    def set_metered(self, uuid, value):
        """Change it until the next reboot. Returns an error message or None."""
        try:
            done = subprocess.run(
                ["nmcli", "connection", "modify", "--temporary", "uuid", uuid,
                 "connection.metered", value],
                capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as error:
            return str(error)
        if done.returncode:
            return done.stderr.strip() or "nmcli failed"
        # libnm learns of the change a moment later; wait, so it is not read stale.
        deadline = time.monotonic() + 3
        while self.metered(uuid)[0] != value and time.monotonic() < deadline:
            if not self._context.iteration(False):
                time.sleep(0.05)
        return None

    def wifi_enabled(self):
        return self._client.wireless_get_enabled()

    def primary(self):
        connection = self._client.get_primary_connection()
        return connection.get_uuid() if connection else None
