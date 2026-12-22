#!/usr/bin/python3
"""Optional root service: counts TCP and UDP bytes per application with eBPF.

Kept separate from the main tracker so that only this small program needs root.
Traffic is measured at the socket, so it is credited to the app that sent it,
not to the VPN that carries it. Loopback traffic is ignored.
"""
import logging
import os
import re
import signal
import sqlite3
import struct
import threading
import time

DB_PATH = "/var/lib/netusage/apps.db"
BUCKET = 900
INTERVAL = 5
# Cloudflare WARP re-sends everything the apps already sent.
CARRIERS = {"warp-svc"}

# No kernel headers beyond ptrace: bcc's copies lag behind new kernels. The few
# socket fields needed are read at offsets taken from the running kernel's BTF.
BPF_TEXT = r"""
#include <uapi/linux/ptrace.h>

struct sock;
struct val_t { u64 rx; u64 tx; char comm[16]; };
BPF_HASH(traffic, u32, struct val_t, 10240);
BPF_HASH(sending, u64, struct sock *);
BPF_HASH(receiving, u64, struct sock *);

static int is_local(struct sock *sk) {
    char *base = (char *)sk;
    u16 family = 0;
    u32 a[4] = {};
    bpf_probe_read_kernel(&family, sizeof(family), base + OFF_FAMILY);
    if (family == 2) {  /* AF_INET */
        bpf_probe_read_kernel(&a[0], sizeof(a[0]), base + OFF_DADDR);
        return (a[0] & 0xff) == 127;
    }
    if (family == 10) {  /* AF_INET6 */
        bpf_probe_read_kernel(&a, sizeof(a), base + OFF_V6_DADDR);
        if (a[0] == 0 && a[1] == 0 && a[2] == 0 && a[3] == __builtin_bswap32(1))
            return 1;
        return a[0] == 0 && a[1] == 0 && a[2] == __builtin_bswap32(0xffff) &&
               (a[3] & 0xff) == 127;
    }
    return 1;  /* not an internet socket */
}

static void count(struct sock *sk, u64 rx, u64 tx) {
    if (is_local(sk))
        return;
    u32 pid = bpf_get_current_pid_tgid() >> 32;
    struct val_t zero = {}, *val;
    val = traffic.lookup(&pid);
    if (!val) {
        bpf_get_current_comm(&zero.comm, sizeof(zero.comm));
        val = traffic.lookup_or_try_init(&pid, &zero);
    }
    if (val) {
        __sync_fetch_and_add(&val->rx, rx);
        __sync_fetch_and_add(&val->tx, tx);
    }
}

int send_entry(struct pt_regs *ctx, struct sock *sk) {
    u64 id = bpf_get_current_pid_tgid();
    sending.update(&id, &sk);
    return 0;
}

int send_return(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    struct sock **sk = sending.lookup(&id);
    int sent = PT_REGS_RC(ctx);
    if (sk) {
        /* udpv6 can call udp; deleting here counts that only once. */
        if (sent > 0)
            count(*sk, 0, sent);
        sending.delete(&id);
    }
    return 0;
}

/* TCP downloads: only what recvmsg hands to the program. tcp_cleanup_rbuf is
   not usable, as it repeats a running total while a large read is waiting. */
int recv_entry(struct pt_regs *ctx, struct sock *sk, void *msg, size_t len,
               int flags) {
    u64 id = bpf_get_current_pid_tgid();
    if (!(flags & 2))  /* MSG_PEEK: the same bytes are read again later */
        receiving.update(&id, &sk);
    return 0;
}

int recv_return(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    struct sock **sk = receiving.lookup(&id);
    int got = PT_REGS_RC(ctx);
    if (sk) {
        if (got > 0)
            count(*sk, got, 0);
        receiving.delete(&id);
    }
    return 0;
}

int kprobe__skb_consume_udp(struct pt_regs *ctx, struct sock *sk,
                            struct sk_buff *skb, int len) {
    if (len > 0)
        count(sk, len, 0);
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
        fields = member_offsets(f.read(), "sock_common")
    return [f"-DOFF_{flag}={fields['skc_' + field]}" for flag, field in
            (("FAMILY", "family"), ("DADDR", "daddr"), ("V6_DADDR", "v6_daddr"))]


def process_name(pid, comm):
    """The process's own name, since traffic is often sent from a named thread."""
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return comm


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
    db.execute("CREATE TABLE IF NOT EXISTS app_usage(bucket INTEGER, app TEXT, "
               "rx INTEGER, tx INTEGER, PRIMARY KEY(bucket, app))")
    db.commit()
    return db


def store(db, now, samples):
    """samples: iterable of (pid, comm, rx, tx)."""
    for pid, comm, rx, tx in samples:
        if comm in CARRIERS:
            continue
        db.execute(
            "INSERT INTO app_usage VALUES(?,?,?,?) ON CONFLICT(bucket, app) "
            "DO UPDATE SET rx = rx + excluded.rx, tx = tx + excluded.tx",
            (int(now) // BUCKET * BUCKET, lookup(pid, comm), rx, tx))
    db.commit()


def main():
    from bcc import BPF
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    os.umask(0o022)  # the unprivileged dashboard has to read the database
    bpf = BPF(text=BPF_TEXT, cflags=offset_flags())
    for function in ("tcp_sendmsg", "udp_sendmsg", "udpv6_sendmsg"):
        bpf.attach_kprobe(event=function, fn_name="send_entry")
        bpf.attach_kretprobe(event=function, fn_name="send_return")
    bpf.attach_kprobe(event="tcp_recvmsg", fn_name="recv_entry")
    bpf.attach_kretprobe(event="tcp_recvmsg", fn_name="recv_return")
    db = open_db()
    traffic = bpf["traffic"]
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logging.info("recording per-app usage")
    while not stop.wait(INTERVAL):
        samples = []
        for key, value in list(traffic.items()):
            comm = process_name(key.value, value.comm.decode(errors="replace"))
            samples.append((key.value, comm, value.rx, value.tx))
            del traffic[key]
        try:
            store(db, time.time(), samples)
        except sqlite3.Error:
            logging.exception("could not save; this interval is lost")


if __name__ == "__main__":
    main()
