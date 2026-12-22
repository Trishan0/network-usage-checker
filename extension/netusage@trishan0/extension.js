import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Soup from 'gi://Soup?version=3.0';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const BASE = 'http://127.0.0.1:8765';
const MB = 1024 ** 2, GB = 1024 ** 3;
const WIDTH = 320;  // of the menu rows and the package bar

const short = name => name.length > 30 ? `${name.slice(0, 29)}…` : name;

function size(n) {
    if (n >= GB)
        return `${(n / GB).toFixed(2)} GB`;
    return `${(n / MB).toFixed(n >= 100 * MB ? 0 : 1)} MB`;
}

function row(name, value, style = '') {
    const item = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
    const box = new St.BoxLayout({style_class: 'netusage-row', x_expand: true});
    box.add_child(new St.Label({text: name, x_expand: true, style_class: style}));
    box.add_child(new St.Label({text: value, style_class: `netusage-value ${style}`}));
    item.add_child(box);
    return item;
}

const day = seconds => GLib.DateTime.new_from_unix_local(seconds).format('%e %b').trim();

function bar(share, style) {
    const item = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
    const track = new St.BoxLayout({style_class: 'netusage-track'});
    const fill = new St.Widget({style_class: `netusage-fill ${style}`});
    fill.style = `width: ${Math.round(WIDTH * Math.min(1, Math.max(0, share)))}px;`;
    track.add_child(fill);
    item.add_child(track);
    return item;
}

const Indicator = GObject.registerClass(
class Indicator extends PanelMenu.Button {
    _init() {
        super._init(0.5, 'Network Usage');
        const box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        box.add_child(new St.Icon({
            icon_name: 'network-transmit-receive-symbolic',
            style_class: 'system-status-icon',
        }));
        this._label = new St.Label({text: '…', y_align: Clutter.ActorAlign.CENTER});
        box.add_child(this._label);
        this._speed = new St.Label({
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'netusage-speed',
        });
        box.add_child(this._speed);
        this.add_child(box);

        this._list = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._list);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this.menu.addAction('Open dashboard',
            () => Gio.AppInfo.launch_default_for_uri(BASE, null));

        this._session = new Soup.Session({timeout: 5});
        this._cancel = new Gio.Cancellable();
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (open)
                this._refresh();
        });
        this._refresh();
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 3, () => {
            this._refresh();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _refresh() {
        const message = Soup.Message.new('GET', `${BASE}/api/today`);
        this._session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, this._cancel,
            (session, result) => {
                try {
                    const bytes = session.send_and_read_finish(result);
                    if (message.get_status() !== Soup.Status.OK)
                        throw new Error('bad response');
                    this._show(JSON.parse(new TextDecoder().decode(bytes.get_data())));
                } catch (error) {
                    if (error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        return;
                    this._label.text = '—';
                    this._speed.hide();
                    this._list.removeAll();
                    this._list.addMenuItem(row('Tracker is not running', ''));
                }
            });
    }

    _show(data) {
        this._label.text = size(data.rx + data.tx);
        this._speed.text = `↓ ${size(data.live.rx_rate)}/s`;
        this._speed.show();
        this._list.removeAll();
        const add = (...args) => this._list.addMenuItem(row(...args));
        add('Today', size(data.rx + data.tx), 'netusage-total');
        add('Download / Upload', `↓ ${size(data.rx)}  ↑ ${size(data.tx)}`);
        add('Speed', `↓ ${size(data.live.rx_rate)}/s  ↑ ${size(data.live.tx_rate)}/s`);
        if (data.package)
            this._showPackage(data.package);
        if (data.live.apps?.length) {
            this._list.addMenuItem(new PopupMenu.PopupSeparatorMenuItem('Using data now'));
            data.live.apps.slice(0, 4).forEach((a, i) =>
                add(a.name, `↓ ${size(a.rx_rate)}/s  ↑ ${size(a.tx_rate)}/s`,
                    i ? '' : 'netusage-total'));
        }
        this._list.addMenuItem(new PopupMenu.PopupSeparatorMenuItem('By network'));
        const active = new Set(data.live.networks);
        for (const n of data.networks)
            add(`${active.has(n.name) ? '● ' : ''}${short(n.name)}`, size(n.rx + n.tx));
        if (!data.networks.length)
            add('No usage yet today', '');
    }

    _showPackage(p) {
        const share = p.used / p.bytes;
        const state = p.left <= 0 ? 'netusage-over'
            : share >= 0.8 || p.short ? 'netusage-near' : '';
        const name = [short(p.network), p.name].filter(Boolean).join(', ');
        this._list.addMenuItem(new PopupMenu.PopupSeparatorMenuItem(name));
        this._list.addMenuItem(row(p.left < 0 ? 'Over the package' : 'Data left',
            `${size(Math.abs(p.left))} of ${size(p.bytes)}`, `netusage-total ${state}`));
        this._list.addMenuItem(bar(share, state));
        this._list.addMenuItem(p.short && p.left > 0
            ? row('Runs out at this rate', day(p.runs_out), state)
            : row('Expires', day(p.ends)));
    }

    destroy() {
        this._cancel.cancel();
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = null;
        super.destroy();
    }
});

export default class NetUsageExtension extends Extension {
    enable() {
        this._indicator = new Indicator();
        Main.panel.addToStatusArea(this.uuid, this._indicator);
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
