# Network Usage

Data usage tracker for Ubuntu and Debian: usage per network (each Wi-Fi by name),
hourly to yearly and custom ranges, limits with notifications, a dashboard and a
GNOME top-bar widget.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/overview-dark.png">
  <img src="docs/screenshots/overview.png" alt="Overview: today's usage, data left in the current package, live speed, this month's chart, share per network and last week's summary">
</picture>

*All screenshots use made-up sample data.*

## Features

- Usage by day, week, month, year or any custom range, grouped from hours to years.
- Totals per network, with each Wi-Fi listed by name. Rename or tag networks.
- Usage per app, with optional per-app tracking.
- Data packages, limits and alerts for sudden heavy use.
- Speed test, outage log, weekly summary, CSV export, backup and restore.
- A top-bar widget with today's total and live speed.
- Light and dark themes. The dashboard follows the system unless you pick one
  in the sidebar; the choice is remembered in that browser.

Needs NetworkManager, Python 3.11+, and GNOME 46+ for the widget.

## Install

For your user only (no root):

    ./scripts/install.sh

Or as a package (needed for per-app tracking):

    ./packaging/build-deb.sh
    sudo apt install ./dist/netusage_0.14.0_all.deb
    systemctl --user daemon-reload && systemctl --user start netusage

After the first install, log out and in, then
`gnome-extensions enable netusage@trishan0`.

To update either kind, pull and run `./scripts/install.sh`. When the package is
installed it upgrades the package (asking for your password) and removes any
per-user copy, so only one version runs. Your history is kept.

Dashboard: <http://127.0.0.1:8765>. Terminal summary: `netusage status`
(package install only).

## History

<img src="docs/screenshots/history.png" alt="History for one month: totals, a daily chart and a heatmap of usage by weekday and hour">

Pick Day, Week, Month, Year or Custom and step back and forward with the arrows.
The list above the chart narrows it to one network. "Show as a table" gives the
exact figures and "Export CSV" downloads them.

## Apps

<img src="docs/screenshots/apps.png" alt="Apps ranked by data used this week, with download and upload for each">

This needs [per-app tracking](#per-app-tracking-optional-experimental). Click an
app to see it day by day and network by network.

## Data packages

<img src="docs/screenshots/packages.png" alt="Packages page: two data packages with the data left, the data saver switch and spike alerts">

On the Packages page, add a package for a network: its size, when it starts and
expires, and night data if your plan has it. You get a notification at 80%, at
100% and a day before unused data expires.

Only this computer's usage is counted. If phones or other devices share the
package, enter the "data left" figure from your provider's app to correct the
balance. A network holds one package at a time; for a top-up, edit its size.

## Limits and network names

Also on the Packages page: set a limit per day, week or month for all networks,
one network or a tag, with a notification at 80% and at 100%. Choose the day your
billing month starts. Give two networks the same name to combine them.

## Data saver

Off by default. When switched on (Packages page), the connected network is marked
as metered once its package is 80% used, so Ubuntu's automatic updates, security
updates included, wait. It is lifted when you renew or correct the package, switch
the saver off or stop the tracker. Browsing, streaming and your own downloads are
not blocked.

The mark is temporary (`nmcli --temporary`): your saved Wi-Fi settings are not
changed and a reboot clears it. A choice you made yourself is left alone. Snap
apps may still update; `sudo snap set system refresh.metered=hold` delays that,
for up to 60 days.

## Spike alerts

With per-app tracking installed, you get a notification when one app uses more
than 2 GB within half an hour, so you can stop it. Local traffic is not counted.
Change the size or switch it off on the Packages page.

## Top bar

<img src="docs/screenshots/widget.png" alt="Top-bar menu: today's usage, speed, data left in the package, apps using data now and usage per network" width="370">

The GNOME widget shows today's total and the download speed. Its menu adds the
connected network's package (data left, and when it runs out or expires), the
apps using data now and today's usage per network. After updating the widget,
log out and back in.

## Heatmap

History shows the average data used in each hour of each weekday, for ranges of a
week or longer. It uses hourly records only, so older daily imports are left out.

## Outage and quality log

<img src="docs/screenshots/quality.png" alt="Quality page: speed test results, delay and failures per network, and a list of outages">

Off by default; switch it on from the Quality page. About once a minute the
tracker asks `connectivity-check.ubuntu.com` for a short reply (and tries
`1.1.1.1` before counting a failure), using roughly 1 MB a day (an estimate).
Three failures in a row are logged as an outage. A dropped connection is logged
if the same network returns within half an hour, which includes one you
disconnected by hand. Suspend and switching Wi-Fi off are not outages.

## Speed test

Press "Run a test" on the Quality page. It uses up to 80 MB (60 down, 20 up)
against Cloudflare's [measurement endpoints](https://developers.cloudflare.com/network-quality/reference/measurement-endpoints/),
never runs by itself and keeps a history per network. Results are in Mbps and
include your VPN, if one is on.

## Weekly summary

Overview shows the last Monday-to-Sunday week: total, change from the week
before, the apps that used most and the main network. A notification with the
same figures arrives once, on Monday morning or when the computer is next on.
Weeks without complete records are labelled and not compared.

## Notifications

The Packages page switches each kind on or off: data limits, packages, the data
saver and the weekly summary, plus spike alerts. A warning that came due while
its kind was off is not sent later.

## Backup and restore

On the Packages page, download a backup: one file with your usage history,
network names, packages, limits and settings. Restoring replaces those with the
file's contents and first saves a dated `before-restore-….db` next to your database.
Networks you joined since the backup keep their names. Per-app records are not
in the backup. The file lists the networks you have used, so keep it private.

## Import earlier usage

If `vnstat` was already installed, bring in what it recorded before the tracker:

    python3 -m netusage import --dry-run    # preview
    python3 -m netusage import

- It stops where live tracking began, and running it again only adds newer time.
- Wi-Fi names come from the NetworkManager log, so they reach back only as far
  as that log. A switch inside a 5-minute step makes the split an estimate.
- Everything older is listed as "Earlier (network unknown)".
- Old data exists only per day or month. A month total is dated at the start of
  the month, so a custom range that begins later leaves it out.
- There is no per-app history to import.
- Only adapters present now are imported.

## Per-app tracking (optional, experimental)

It runs as root and uses eBPF. It has been run on Ubuntu 26.04 (kernel 7.0). A
30 MB TCP download was recorded as 30.05 MB, a 10 MB upload as 10.02 MB, and UDP
within one computer was exact to the byte. QUIC (HTTP/3) has not been measured.

To test the probes on your kernel without saving anything:

    sudo python3 appmon/netusage_apps.py --check

App totals are smaller than network totals, because the network also carries
packet headers, acknowledgements and any VPN wrapping. For a 10 MB download with
Cloudflare WARP on, the adapter received 12.1 MB and sent 1.2 MB. Small, chatty
traffic has a larger share of overhead than big downloads.

    sudo apt install python3-bpfcc linux-headers-$(uname -r)
    sudo systemctl enable --now netusage-apps
    journalctl -u netusage-apps -f     # check that it started

- Only TCP and UDP are counted, without packet headers. TCP data received by
  `splice`, zero-copy or kernel TLS is not counted.
- Before 0.14, UDP used without connecting first was recorded as internet
  traffic even when it stayed local.
- Each app is also split by network, and by local network versus internet.
  Containers and private addresses count as local.
- Records older than 90 days are kept as one per day.
- Version 0.1 overcounted TCP downloads, in some programs many times over.
  To discard app records: `sudo systemctl stop netusage-apps`,
  `sudo rm /var/lib/netusage/apps.db`, then start the service again.
- App names and byte counts in `/var/lib/netusage/apps.db` are readable by
  every user of the computer.

## Notes

- Only physical adapters are counted, so VPN and Docker traffic is not doubled.
- History starts when the tracker is installed.
- 1 GB = 1024 MB.
- Usage is read every 2 seconds. Bytes in that window during a network switch
  go to the previous network.
- Data is stored in `~/.local/share/netusage/usage.db`.

## Development

    python3 -m unittest
    python3 -m netusage run
