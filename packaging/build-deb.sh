#!/bin/sh
# Build dist/netusage_<version>_all.deb
set -eu
umask 022
cd "$(dirname "$0")/.."
version=$(python3 -c 'import netusage; print(netusage.__version__)')
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
ext="$root/usr/share/gnome-shell/extensions/netusage@trishan0"

install -d "$root/DEBIAN" "$root/usr/bin" "$root/usr/lib/netusage/netusage/web" "$ext"
install -m644 netusage/*.py "$root/usr/lib/netusage/netusage/"
install -m644 netusage/web/* "$root/usr/lib/netusage/netusage/web/"
install -m644 appmon/netusage_apps.py "$root/usr/lib/netusage/"
install -m644 extension/netusage@trishan0/* "$ext/"
install -Dm644 systemd/netusage.service "$root/usr/lib/systemd/user/netusage.service"
install -Dm644 systemd/netusage-apps.service "$root/usr/lib/systemd/system/netusage-apps.service"
printf '#!/bin/sh\nPYTHONPATH=/usr/lib/netusage exec python3 -P -m netusage "$@"\n' > "$root/usr/bin/netusage"
chmod 755 "$root/usr/bin/netusage"

cat > "$root/DEBIAN/control" <<CONTROL
Package: netusage
Version: $version
Architecture: all
Maintainer: trishan-dev
Depends: python3 (>= 3.11), python3-gi, gir1.2-nm-1.0, libnotify-bin
Recommends: gnome-shell, python3-bpfcc
Section: net
Priority: optional
Description: Network data usage tracker
 Records usage per network, with a dashboard, limits and a top-bar widget.
CONTROL
cat > "$root/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
    systemctl --global enable netusage.service || true
    systemctl daemon-reload || true
    systemctl try-restart netusage-apps.service || true
fi
POST
cat > "$root/DEBIAN/prerm" <<'PRERM'
#!/bin/sh
set -e
if [ "$1" = remove ]; then
    systemctl --global disable netusage.service || true
    systemctl disable --now netusage-apps.service || true
fi
PRERM
chmod 755 "$root/DEBIAN/postinst" "$root/DEBIAN/prerm"
chmod 755 "$root"
mkdir -p dist
dpkg-deb --root-owner-group --build "$root" "dist/netusage_${version}_all.deb"
