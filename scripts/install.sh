#!/bin/sh
# Install for the current user only. No root needed; no per-app tracking.
set -eu
cd "$(dirname "$0")/.."
app="$HOME/.local/share/netusage/app"
ext="$HOME/.local/share/gnome-shell/extensions/netusage@trishan0"
unit="$HOME/.config/systemd/user/netusage.service"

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
