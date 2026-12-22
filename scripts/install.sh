#!/bin/sh
# Install or update. Run as yourself, not with sudo.
#
# Without the netusage package: a copy for this user only, no per-app tracking.
# With it: the package is rebuilt and upgraded, and any per-user copy removed,
# so there is only ever one version running.
set -eu
cd "$(dirname "$0")/.."
[ "$(id -u)" != 0 ] || { echo "Run this as yourself; it asks for a password when needed." >&2; exit 1; }
app="$HOME/.local/share/netusage/app"
ext="$HOME/.local/share/gnome-shell/extensions/netusage@trishan0"
unit="$HOME/.config/systemd/user/netusage.service"

if dpkg-query -W -f='${Status}' netusage 2>/dev/null | grep -q 'ok installed'; then
    if systemctl is-enabled --quiet netusage-apps.service 2>/dev/null; then
        echo "Testing per-app tracking on this kernel first..."
        sudo python3 -P -B appmon/netusage_apps.py --check ||
            { echo "The test failed, so nothing was changed." >&2; exit 1; }
    fi
    ./packaging/build-deb.sh
    version=$(python3 -B -c 'import netusage; print(netusage.__version__)')
    sudo apt install --reinstall "./dist/netusage_${version}_all.deb"

    # The per-user copy would take precedence over the package. History stays.
    if [ -e "$unit" ]; then
        systemctl --user disable netusage.service
        rm -f "$unit"
    fi
    rm -rf "$app" "$ext"
    systemctl --user daemon-reload
    systemctl --user enable netusage.service
    systemctl --user restart netusage.service
    echo "Updated to $version: http://127.0.0.1:8765"
    echo "Log out and back in to update the top-bar widget."
    exit 0
fi

mkdir -p "$app/netusage/web" "$ext" "$(dirname "$unit")"
cp netusage/*.py "$app/netusage/"
cp netusage/web/* "$app/netusage/web/"
cp extension/netusage@trishan0/* "$ext/"
sed "s|^ExecStart=.*|ExecStart=/usr/bin/env PYTHONPATH=%h/.local/share/netusage/app /usr/bin/python3 -P -m netusage run|" \
    systemd/netusage.service > "$unit"
systemctl --user daemon-reload
systemctl --user enable netusage.service
systemctl --user restart netusage.service

echo "Tracker is running: http://127.0.0.1:8765"
echo "Top-bar widget: log out and back in, then run"
echo "  gnome-extensions enable netusage@trishan0"
