#!/usr/bin/python3
"""Optional root service: counts TCP and UDP bytes per application with eBPF.

Kept separate from the main tracker so that only this small program needs root.
Traffic is measured at the socket, so it is credited to the app that sent it,
not to the VPN that carries it. Loopback traffic is ignored.
"""
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import sqlite3
import struct
import sys
import threading
import time
from datetime import datetime

DB_PATH = "/var/lib/netusage/apps.db"
LIVE_PATH = "/run/netusage/live.json"
KEEP_DETAIL_DAYS = 90
# Calls that can be blocked inside a hooked function at once. Every idle TCP
# connection waiting for data holds one; past the limit its bytes are missed.
WAITING_CALLS = 4096
BUCKET = 900
INTERVAL = 5
# Cloudflare WARP re-sends everything the apps already sent.
CARRIERS = {"warp-svc"}

# Decides what a remote address is. Plain C, so the tests can compile it too.
# Words are in network byte order, as they sit in the socket.
SCOPE_C = r"""
static inline int scope_v4(unsigned int addr) {
    unsigned int a = addr & 0xff, b = (addr >> 8) & 0xff;
    if (a == 127)
        return -1;  /* this computer talking to itself */
    if (a == 10 || (a == 172 && b >= 16 && b <= 31) || (a == 192 && b == 168) ||
        (a == 169 && b == 254) || (a >= 224 && a <= 239) || addr == 0xffffffff)
        return 1;   /* local network */
    return 0;       /* internet */
}

static inline int scope_v6(unsigned int w0, unsigned int w1, unsigned int w2,
                           unsigned int w3) {
    unsigned int a = w0 & 0xff, b = (w0 >> 8) & 0xff;
    if (w0 == 0 && w1 == 0) {
        if (w2 == 0 && w3 == 0x01000000)
            return -1;  /* ::1 */
        if (w2 == 0xffff0000)
            return scope_v4(w3);
    }
    if ((a & 0xfe) == 0xfc || (a == 0xfe && (b & 0xc0) == 0x80) || a == 0xff)
        return 1;
    return 0;
}

/* The address of a sockaddr (at least 24 bytes), as given to sendto. */
static inline int scope_sockaddr(const unsigned char *sa) {
    unsigned short family;
    unsigned int w[4] = {0, 0, 0, 0};
    __builtin_memcpy(&family, sa, sizeof(family));
    if (family == 2) {
        __builtin_memcpy(w, sa + 4, 4);
        return w[0] ? scope_v4(w[0]) : -1;  /* 0.0.0.0 is this computer */
    }
    if (family == 10) {
        __builtin_memcpy(w, sa + 8, 16);
        return (w[0] | w[1] | w[2] | w[3]) ? scope_v6(w[0], w[1], w[2], w[3]) : -1;
    }
    return -1;
}

/* Where a received packet came from, read from its IP header (24 bytes). */
static inline int scope_source(const unsigned char *ip) {
    unsigned int w[4] = {0, 0, 0, 0};
    if (ip[0] >> 4 == 4) {
        __builtin_memcpy(w, ip + 12, 4);
        return scope_v4(w[0]);
    }
    if (ip[0] >> 4 == 6) {
        __builtin_memcpy(w, ip + 8, 16);
        return scope_v6(w[0], w[1], w[2], w[3]);
    }
    return -1;
}
"""

# No kernel headers beyond ptrace: bcc's copies lag behind new kernels. The few
# socket fields needed are read at offsets taken from the running kernel's BTF.
BPF_TEXT = r"""
#include <uapi/linux/ptrace.h>

struct sock;
struct key_t { u32 pid; u32 lan; };
struct val_t { u64 rx; u64 tx; char comm[16]; };
struct send_t { struct sock *sk; int scope; };
BPF_HASH(traffic, struct key_t, struct val_t, 10240);
BPF_HASH(sending, u64, struct send_t);
BPF_HASH(receiving, u64, struct sock *);
""" + SCOPE_C + r"""
static int scope_of(struct sock *sk) {
    char *base = (char *)sk;
    u16 family = 0;
    u32 a[4] = {};
    bpf_probe_read_kernel(&family, sizeof(family), base + OFF_FAMILY);
    if (family == 2) {  /* AF_INET */
        bpf_probe_read_kernel(&a[0], sizeof(a[0]), base + OFF_DADDR);
        return scope_v4(a[0]);
    }
    if (family == 10) {  /* AF_INET6 */
        bpf_probe_read_kernel(&a, sizeof(a), base + OFF_V6_DADDR);
        return scope_v6(a[0], a[1], a[2], a[3]);
    }
    return -1;  /* not an internet socket */
}

static void count(int scope, u64 rx, u64 tx) {
    if (scope < 0)
        return;
    struct key_t key = {};
    key.pid = bpf_get_current_pid_tgid() >> 32;
    key.lan = scope;
    struct val_t zero = {}, *val;
    val = traffic.lookup(&key);
    if (!val) {
        bpf_get_current_comm(&zero.comm, sizeof(zero.comm));
        val = traffic.lookup_or_try_init(&key, &zero);
    }
    if (val) {
        __sync_fetch_and_add(&val->rx, rx);
        __sync_fetch_and_add(&val->tx, tx);
    }
}

int send_entry(struct pt_regs *ctx, struct sock *sk) {
    u64 id = bpf_get_current_pid_tgid();
    struct send_t send = {};
    send.sk = sk;
    send.scope = scope_of(sk);
    sending.update(&id, &send);
    return 0;
}

/* UDP can name the destination in each call, with no address on the socket. */
int udp_send_entry(struct pt_regs *ctx, struct sock *sk, void *msg) {
    u64 id = bpf_get_current_pid_tgid();
    struct send_t send = {};
    void *name = 0;
    send.sk = sk;
    bpf_probe_read_kernel(&name, sizeof(name), msg);  /* msg_name comes first */
    if (name) {
        unsigned char address[24] = {};
        bpf_probe_read_kernel(&address, sizeof(address), name);
        send.scope = scope_sockaddr(address);
    } else {
        send.scope = scope_of(sk);
    }
    sending.update(&id, &send);
    return 0;
}

int send_return(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    struct send_t *send = sending.lookup(&id);
    int sent = PT_REGS_RC(ctx);
    if (send) {
        /* udpv6 can call udp; deleting here counts that only once. */
        if (sent > 0)
            count(send->scope, 0, sent);
        sending.delete(&id);
    }
    return 0;
}

/* TCP downloads: only what recvmsg hands to the program. tcp_cleanup_rbuf is
   not usable, as it repeats a running total while a large read is waiting. */
int recv_entry(struct pt_regs *ctx, struct sock *sk, void *msg, size_t len,
               int flags) {
    u64 id = bpf_get_current_pid_tgid();
    if (flags & 2)  /* MSG_PEEK: the same bytes are read again later */
        receiving.delete(&id);
    else
        receiving.update(&id, &sk);
    return 0;
}

int recv_return(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    struct sock **sk = receiving.lookup(&id);
    int got = PT_REGS_RC(ctx);
    if (sk) {
        if (got > 0)
            count(scope_of(*sk), got, 0);
        receiving.delete(&id);
    }
    return 0;
}

int kprobe__skb_consume_udp(struct pt_regs *ctx, struct sock *sk,
                            struct sk_buff *skb, int len) {
    if (len > 0) {
        char *base = (char *)skb;
        unsigned char *head = 0;
        u16 offset = 0;
        unsigned char ip[24] = {};
        bpf_probe_read_kernel(&head, sizeof(head), base + OFF_HEAD);
        bpf_probe_read_kernel(&offset, sizeof(offset), base + OFF_NETWORK_HEADER);
        bpf_probe_read_kernel(&ip, sizeof(ip), head + offset);
        count(scope_source(ip), len, 0);
    }
    return 0;
}
"""


def member_offsets(btf, struct_name):
    """Byte offset of every field of a kernel struct, from raw BTF data."""
    hdr_len, type_off, type_len, str_off = struct.unpack_from("<IIII", btf, 4)
    strings = hdr_len + str_off

    def name(offset):
        start = strings + offset
        return btf[start:btf.index(b"\0", start)].decode()

    types, target = [None], None
    pos = hdr_len + type_off
    end = pos + type_len
    while pos < end:
        name_off, info, _ = struct.unpack_from("<III", btf, pos)
        pos += 12
        vlen, kind, kflag = info & 0xffff, info >> 24 & 0x1f, info >> 31
        members = []
        if kind in (4, 5):  # struct, union
            for i in range(vlen):
                m_name, m_type, bits = struct.unpack_from("<III", btf, pos + 12 * i)
                members.append((name(m_name), m_type,
                                (bits & 0xffffff if kflag else bits) // 8))
            if kind == 4 and name(name_off) == struct_name:
                target = len(types)
        types.append(members)
        pos += {1: 4, 3: 12, 4: 12 * vlen, 5: 12 * vlen, 6: 8 * vlen, 13: 8 * vlen,
                14: 4, 15: 12 * vlen, 17: 4, 19: 12 * vlen}.get(kind, 0)

    found = {}

    def walk(type_id, base):
        for field, field_type, offset in types[type_id]:
            if field:
                found[field] = base + offset
            else:  # anonymous union or struct
                walk(field_type, base + offset)

    walk(target, 0)
    return found


def offset_flags():
    with open("/sys/kernel/btf/vmlinux", "rb") as f:
        btf = f.read()
    sock = member_offsets(btf, "sock_common")
    skb = member_offsets(btf, "sk_buff")
    offsets = {"FAMILY": sock["skc_family"], "DADDR": sock["skc_daddr"],
               "V6_DADDR": sock["skc_v6_daddr"], "HEAD": skb["head"],
               "NETWORK_HEADER": skb["network_header"]}
    return [f"-DOFF_{flag}={offset}" for flag, offset in offsets.items()]


def process_name(pid, comm):
    """The program's own name, since traffic is often sent from a named thread."""
    try:
        with open(f"/proc/{pid}/comm") as f:
            name = f.read().strip()
    except OSError:
        return comm
    try:  # the kernel cuts names at 15 characters
        exe = os.path.basename(os.readlink(f"/proc/{pid}/exe")).split(" ")[0]
    except OSError:
        return name
    return exe if len(name) == 15 and exe.startswith(name) else name


def unescape(text):
    return re.sub(r"\\x([0-9a-f]{2})", lambda m: chr(int(m[1], 16)), text)


def app_name(cgroup, comm):
    """Prefer the desktop's or snap's name for an app over the process name."""
    snap = re.search(r"/snap\.([^./]+)\.", cgroup)
    if snap:
        return snap[1]
    scope = re.search(r"/app-(?:gnome|flatpak)-([^/]+?)-\d+\.scope", cgroup)
    return unescape(scope[1]) if scope else comm


def lookup(pid, comm):
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            return app_name(f.read(), comm)
    except OSError:
        return comm  # the process has already exited


def open_db(path=DB_PATH):
    db = sqlite3.connect(path, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS app_traffic(bucket INTEGER, app TEXT, "
               "conn TEXT, lan INTEGER, rx INTEGER, tx INTEGER, "
               "PRIMARY KEY(bucket, app, conn, lan))")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='app_usage'").fetchone():
        with db:  # records from version 0.1, which had no network or scope
            db.execute("INSERT OR IGNORE INTO app_traffic "
                       "SELECT bucket, app, '', 0, rx, tx FROM app_usage")
            db.execute("DROP TABLE app_usage")
    db.commit()
    return db


def add(db, bucket, app, conn, lan, rx, tx):
    db.execute(
        "INSERT INTO app_traffic VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(bucket, app, conn, lan) "
        "DO UPDATE SET rx = rx + excluded.rx, tx = tx + excluded.tx",
        (bucket, app, conn, lan, rx, tx))


def store(db, now, samples, conn=""):
    """samples: iterable of (app, lan, rx, tx)."""
    for app, lan, rx, tx in samples:
        add(db, int(now) // BUCKET * BUCKET, app, conn, lan, rx, tx)
    db.commit()


def midnight(ts):
    day = datetime.fromtimestamp(ts)
    return int(datetime(day.year, day.month, day.day).timestamp())


def compact(db, now, keep_days=KEEP_DETAIL_DAYS):
    """Fold records older than keep_days into one per day, to save space."""
    cutoff = midnight(now - keep_days * 86400)
    old = [r for r in db.execute(
        "SELECT bucket, app, conn, lan, rx, tx FROM app_traffic WHERE bucket < ?",
        (cutoff,)) if r[0] != midnight(r[0])]
    with db:
        for bucket, app, conn, lan, rx, tx in old:
            db.execute("DELETE FROM app_traffic WHERE bucket=? AND app=? AND "
                       "conn=? AND lan=?", (bucket, app, conn, lan))
            add(db, midnight(bucket), app, conn, lan, rx, tx)


def write_live(samples, seconds, now, path=LIVE_PATH):
    """Current speed of each app, for the dashboard and the top bar."""
    rates = {}
    for app, _, rx, tx in samples:
        item = rates.setdefault(app, {"app": app, "rx_rate": 0, "tx_rate": 0})
        item["rx_rate"] += int(rx / seconds)
        item["tx_rate"] += int(tx / seconds)
    try:
        with open(path + ".new", "w") as f:
            json.dump({"time": now, "apps": list(rates.values())}, f)
        os.replace(path + ".new", path)
    except OSError:
        pass  # run by hand, without the runtime directory


def network_finder():
    """A function giving the current network's profile id, or "" if unknown."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from netusage import net
        manager = net.NetworkManager()
    except Exception:
        logging.warning("cannot ask NetworkManager; apps will not be split by network")
        return lambda: ""

    def current():
        try:
            active = manager.active()
            return next((active[i][0] for i in net.physical_interfaces()
                         if i in active), "")
        except Exception:
            return ""
    return current


def load():
    """Compile the probes and attach them to the kernel."""
    from bcc import BPF
    bpf = BPF(text=BPF_TEXT, cflags=offset_flags())
    for function, entry in (("tcp_sendmsg", "send_entry"),
                            ("udp_sendmsg", "udp_send_entry"),
                            ("udpv6_sendmsg", "udp_send_entry")):
        bpf.attach_kprobe(event=function, fn_name=entry)
        bpf.attach_kretprobe(event=function, fn_name="send_return",
                             maxactive=WAITING_CALLS)
    bpf.attach_kprobe(event="tcp_recvmsg", fn_name="recv_entry")
    bpf.attach_kretprobe(event="tcp_recvmsg", fn_name="recv_return",
                         maxactive=WAITING_CALLS)
    return bpf


def drain(traffic):
    """Take the counters, deleting each as it is read so little is lost."""
    taken = []
    for key, value in list(traffic.items()):
        taken.append((key, value))
        del traffic[key]
    return taken


def udp_transfer(ip, connected, count=1000):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
        rx.bind((ip, 0))
        rx.settimeout(2)
        if connected:
            tx.connect(rx.getsockname())
        for _ in range(count):
            if connected:
                tx.send(bytes(1000))
            else:
                tx.sendto(bytes(1000), rx.getsockname())
            rx.recv(2000)


def tcp_transfer(ip, size=1_000_000):
    with socket.create_server((ip, 0)) as server, \
            socket.create_connection(server.getsockname(), 5) as tx:
        rx = server.accept()[0]
        sender = threading.Thread(target=tx.sendall, args=(bytes(size),))
        sender.start()
        left = size
        with rx:
            rx.settimeout(5)
            while left:
                left -= len(rx.recv(65536)) or left
        sender.join()


def check():
    """Load the probes, send known amounts and compare. Saves nothing."""
    bpf = load()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing; picks our own address
        ip = probe.getsockname()[0]
    lan = int(ipaddress.ip_address(ip).is_private)
    both = {lan: (1_000_000, 1_000_000)}
    cases = (("UDP, connected", lambda: udp_transfer(ip, True), both),
             ("UDP, not connected", lambda: udp_transfer(ip, False), both),
             ("UDP inside this computer", lambda: udp_transfer("127.0.0.1", False), {}),
             ("TCP", lambda: tcp_transfer(ip), both))
    failed = 0
    for name, run, expected in cases:
        drain(bpf["traffic"])
        run()
        time.sleep(0.2)
        got = {key.lan: (value.rx, value.tx) for key, value in drain(bpf["traffic"])
               if key.pid == os.getpid()}
        failed += got != expected
        print(f"{'ok  ' if got == expected else 'FAIL'} {name}: {got}")
    return 1 if failed else 0


def main():
    if "--check" in sys.argv:
        return check()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    os.umask(0o022)  # the unprivileged dashboard has to read the database
    bpf = load()
    db = open_db()
    traffic = bpf["traffic"]
    current_network = network_finder()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logging.info("recording per-app usage")
    last, compacted = time.monotonic(), None
    while not stop.wait(INTERVAL):
        samples = []
        for key, value in drain(traffic):
            comm = process_name(key.pid, value.comm.decode(errors="replace"))
            if comm not in CARRIERS:
                samples.append((lookup(key.pid, comm), key.lan, value.rx, value.tx))
        now, mono = time.time(), time.monotonic()
        write_live(samples, max(mono - last, 1), now)
        last = mono
        try:
            store(db, now, samples, current_network())
            if compacted != datetime.fromtimestamp(now).date():
                compact(db, now)
                compacted = datetime.fromtimestamp(now).date()
        except sqlite3.Error:
            logging.exception("could not save; this interval is lost")


if __name__ == "__main__":
    sys.exit(main())
