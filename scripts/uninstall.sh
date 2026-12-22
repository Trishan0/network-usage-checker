#!/bin/sh
# Removes the per-user install. Your usage history is kept.
set -u
systemctl --user disable --now netusage.service
gnome-extensions disable netusage@trishan0 2>/dev/null
rm -f "$HOME/.config/systemd/user/netusage.service"
rm -rf "$HOME/.local/share/netusage/app" \
       "$HOME/.local/share/gnome-shell/extensions/netusage@trishan0"
systemctl --user daemon-reload
echo "Removed. History remains in ~/.local/share/netusage/usage.db"
