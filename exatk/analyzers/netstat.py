"""Netstat: host throughput, TCP health, protocol and interface errors."""
from __future__ import annotations

import re
from collections import Counter

import numpy as np

from ..parsers import exawatcher as ew
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, clock, counter_rates, duration, each_text, num, spans_where
from .limits import crit, warn

# text after the number in `netstat -s` -> counter. The first match wins, so longer texts come first
TEXTS = {
    "total packets received": "ip_in", "requests sent out": "ip_out", "with invalid addresses": "ip_invalid", "incoming packets discarded": "ip_discarded",
    "dropped because of missing route": "ip_noroute", "fragments received ok": "frag_in", "fragments created": "frag_out", "packet reassembles failed": "frag_failed",
    "packet reassembly failed": "frag_failed", "segments retransmit": "retrans", "segments received": "seg_in", "segments sen": "seg_out", "bad segments received": "seg_bad",
    "failed connection": "conn_failed", "connection resets received": "resets_in", "active connection openings": "conn_out", "passive connection openings": "conn_in",
    "packet receive errors": "udp_errors", "receive buffer errors": "udp_rcvbuf", "send buffer errors": "udp_sndbuf", "fast retransmits": "fast_retrans",
    "times the listen queue of a socket overflowed": "listen_overflow", "syns to listen sockets dropped": "listen_drop", "connections aborted due to timeout": "abort_timeout",
}
NAMES = {
    "inoctets": "in_octets", "outoctets": "out_octets", "tcptimeouts": "timeouts", "tcpsynretrans": "syn_retrans", "tcpbacklogdrop": "backlog_drop",
    "tcplostretransmit": "lost_retrans", "tcprcvqdrop": "rcvq_drop", "tcpabortontimeout": "abort_timeout", "tcptozerowindowadv": "zero_window",
}
LABELS = {
    "ip_discarded": "IP packets discarded", "ip_noroute": "Packets without a route", "ip_invalid": "Packets with invalid addresses", "frag_in": "Fragments received",
    "frag_out": "Fragments created", "frag_failed": "Failed reassemblies", "retrans": "TCP segments sent again", "seg_bad": "Bad TCP segments", "conn_failed": "Failed connection attempts",
    "resets_in": "Connection resets received", "conn_out": "Connections opened", "conn_in": "Connections accepted", "udp_errors": "UDP receive errors", "udp_rcvbuf": "UDP receive buffer errors",
    "udp_sndbuf": "UDP send buffer errors", "fast_retrans": "TCP fast retransmits", "listen_overflow": "Listen queue overflows", "listen_drop": "Connections dropped by a full listen queue",
    "abort_timeout": "Connections given up after timeouts", "timeouts": "TCP timeouts", "syn_retrans": "Connection requests sent again", "backlog_drop": "TCP backlog drops",
    "lost_retrans": "Retransmitted segments lost again", "rcvq_drop": "TCP receive queue drops", "zero_window": "Receive windows closed",
}
# any growth is worth telling; from `many` per hour it is a warning
EVENTS = {
    "frag_failed": (10, "Interconnect packets were lost while they were put together again. Check net.ipv4.ipfrag_high_thresh, MTU and drops on the private interfaces: this causes 'gc blocks lost'."),
    "udp_errors": (100, "Received UDP packets were thrown away. Compare with UDP receive buffer errors, and size net.core.rmem_max."),
    "udp_rcvbuf": (100, "Processes did not read their UDP sockets in time. Check net.core.rmem_max and CPU load."),
    "listen_overflow": (10, "A server did not accept connections fast enough. For the Oracle listener raise QUEUESIZE and net.core.somaxconn, and look for a connection storm."),
    "ip_discarded": (100, "The kernel dropped packets it had received, usually for lack of memory or CPU."),
    "ip_noroute": (100, "Packets had no route. Compare the routing table with the other nodes."),
    "backlog_drop": (100, "A process was too busy to take data from its connection."),
    "timeouts": (1000, "The other side did not answer in time. See the retransmission rate and the interface errors at the same time."),
    "abort_timeout": (100, "Connections were given up because the other side did not answer. Look for a firewall or a host that went away."),
}
IFACE = ("rx_ok", "rx_err", "rx_drp", "rx_ovr", "tx_ok", "tx_err", "tx_drp", "tx_ovr")
ERRORS = ("rx_err", "rx_drp", "rx_ovr", "tx_err", "tx_drp", "tx_ovr")
SOCKET = re.compile(r"^(tcp|udp)6?[ \t]+(\d+)[ \t]+(\d+)[ \t]+\S+[ \t]+\S+(?:[ \t]+([A-Z_0-9]+))?.*$", re.M)


def counters(block: str) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    got: dict[str, int] = {}
    ifaces: dict[str, dict[str, int]] = {}
    cols: list[str] | None = None
    for line in block.split("\n"):
        text = line.strip()
        if not text:
            continue
        if text[0].isdigit():
            n, _, rest = text.partition(" ")
            if n.isdigit():
                rest = rest.lower()
                for k, key in TEXTS.items():
                    if rest.startswith(k):
                        got.setdefault(key, int(n))
                        break
            continue
        if line[:1] != " " and text.endswith(":") or text.startswith(("Active ", "Proto ")):
            cols = None                                          # the interface table is over
            continue
        words = text.split()
        if words[0].lower() in ("iface", "interface") and len(words) > 4:
            cols = [w.lower().replace("-", "_") for w in words]
            continue
        if len(words) == 2 and words[0].endswith(":") and words[1].isdigit():
            key = NAMES.get(words[0][:-1].lower())
            if key:
                got[key] = int(words[1])
        elif line[:1] != " " and cols and len(words) >= len(cols) - 1 and words[1].isdigit():
            row = {c: int(w) for c, w in zip(cols, words) if c in IFACE and w.isdigit()}
            if row:
                ifaces[words[0]] = row
    return got, ifaces


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    samples: dict[str, dict[int, tuple[dict, dict]]] = {}
    sockets: dict[str, dict[int, tuple[Counter, int, int]]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            states, recvq, sendq = Counter(), 0, 0
            for proto, r, s, state in SOCKET.findall(block):         # by far most of the file
                if proto == "tcp":
                    states[state or "?"] += 1
                recvq += r != "0"
                sendq += s != "0"
            rest = SOCKET.sub("", block) if states else block
            got, ifaces = counters(rest)
            if got or ifaces:
                samples.setdefault(host, {})[t] = (got, ifaces)
            if states:
                sockets.setdefault(host, {})[t] = (states, recvq, sendq)
    if not samples:
        res.warn("No netstat counters found.")
        return res
    resets = 0
    capacity = ctx.number("capacity_gbps", 0)
    for host, by_time in samples.items():
        ts = np.array(sorted(by_time))

        def rate(key: str, iface: str | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            nonlocal resets
            pick = [(t, (by_time[t][1].get(iface, {}) if iface else by_time[t][0]).get(key)) for t in ts]
            pick = [(t, v) for t, v in pick if v is not None]
            if len(pick) < 2:
                return np.array([]), np.array([]), np.array([])
            t, v = np.array([p[0] for p in pick]), np.array([p[1] for p in pick], dtype=float)
            rt, d, dt, n = counter_rates(t, v)
            resets += n
            return rt, d, dt
        rt, din, dt = rate("in_octets")
        _, dout, _ = rate("out_octets")
        if len(din) and len(din) == len(dout):
            mbps_in, mbps_out = din * 8 / dt / 1e6, dout * 8 / dt / 1e6
            res.add("in", "Received", "Mbps", rt, mbps_in, host=host, floor=20)
            res.add("out", "Sent", "Mbps", rt, mbps_out, host=host, floor=20)
            both = mbps_in + mbps_out
            res.add("total", "Host network throughput", "Mbps", rt, both, host=host, headline=True, floor=20)
            if not np.isnan(both).all():
                k = int(np.nanargmax(both))
                res.kpi(f"Throughput {host}".strip(), f"{num(float(np.nanmean(both)) / 1000, 3)} Gbps", f"highest {num(float(both[k]) / 1000, 3)} Gbps, both directions together")
            if capacity > 0:
                res.add("util", "Share of the network capacity", "%", rt, both / (capacity * 10), host=host, floor=3)
        rt, again, dt = rate("retrans")
        st, sent, _ = rate("seg_out")
        if len(again) and len(again) == len(sent):
            with np.errstate(divide="ignore", invalid="ignore"):
                pct = np.where(sent > 0, 100 * again / sent, np.nan)
            res.add("retrans_pct", "TCP segments sent again", "%", rt, pct, host=host, headline=True, floor=0.05)
            whole = 100 * np.nansum(again) / max(np.nansum(sent), 1)
            res.kpi(f"Retransmitted {host}".strip(), f"{num(float(whole), 3)}%", f"{num(float(np.nansum(again)))} of {num(float(np.nansum(sent)))} segments", "warning" if whole >= warn("net.retrans") else "")
        for key, label in LABELS.items():
            rt, d, dt = rate(key)
            if len(d) and np.nansum(d) > 0:
                res.add(key, label, "/s", rt, d / dt, host=host, floor=0.5)
                if key in EVENTS:
                    many, advice = EVENTS[key]
                    n, hours = float(np.nansum(d)), max(float(np.nansum(dt)) / 3600, 0.05)
                    k = int(np.nanargmax(d))
                    res.finding(WARNING if n / hours >= many else INFO, f"{label} increased", f"{num(n)} in {duration(hours * 3600_000)}, most at the sample of {clock(int(rt[k]))} (+{num(float(d[k]))}).",
                                advice, host, metric=key, spans=spans_where(rt, d, d > float(np.nanmedian(d)) * 3))
        names = sorted({i for _, ifs in by_time.values() for i in ifs})
        for i in names:
            for key, label in (("rx_ok", "Packets received"), ("tx_ok", "Packets sent")):
                rt, d, dt = rate(key, i)
                if len(d) and np.nansum(d) > 0:
                    res.add(key, label, "/s", rt, d / dt, i, host, floor=100)
            bad = {}
            for key in ERRORS:
                rt, d, dt = rate(key, i)
                if len(d) and np.nansum(d) > 0:
                    bad[key] = (rt, d)
            if bad:
                rt = next(iter(bad.values()))[0]
                total = sum(np.nan_to_num(d) for _, d in bad.values() if len(d) == len(rt))
                res.add("if_errors", "Interface errors and drops", "per interval", rt, total, i, host, headline=True, floor=1)
        for t_metric, label, idx in (("recvq", "Sockets with unread data", 1), ("sendq", "Sockets with unsent data", 2)):
            s = sockets.get(host, {})
            if s:
                res.add(t_metric, label, "sockets", sorted(s), [s[t][idx] for t in sorted(s)], host=host, floor=10)
        s = sockets.get(host, {})
        for state in sorted({k for st, _, _ in s.values() for k in st}):
            res.add("tcp_state", "TCP connections by state", "connections", sorted(s), [s[t][0].get(state, 0) for t in sorted(s)], state, host, floor=20)
    if resets:
        res.warn(f"{resets} counter(s) went back to a lower value (restart or driver reload). Those intervals are left out.")
    res.check("retrans_pct", "TCP segments are sent again", warn("net.retrans"), crit("net.retrans"), "Packets are lost on the way. Compare with the interface errors below, and find the peer with `ss -ti` while it happens.", min_samples=2)
    res.check("util", "The network is close to its capacity", 80, 95, "Find what moves the data: backup, Data Guard, GoldenGate or application traffic.", min_samples=2)
    res.increased("if_errors", "Interface errors or drops", WARNING, "Check cable, switch port and bond state for errors, ring buffers (ethtool -S, ethtool -g) for drops.", what="Errors and drops")
    for f in res.findings:
        if f["metric"] == "if_errors":
            total = sum(float(np.nansum(s.v)) for s in res.of("if_errors", f["host"]))
            f["severity"] = INFO if total < 10 else CRITICAL if total > 100_000 else WARNING
    res.card("chart", "Throughput of the host", "All interfaces together, from the IP octet counters.", metrics=["in", "out"], pick="entity", stack=True)
    res.card("chart", "TCP and protocol events", "Per second, from the increase between two samples.", metrics=["retrans_pct", *LABELS],
             refs=[{"v": warn("net.retrans"), "label": "warning", "metric": "retrans_pct"}])
    res.card("chart", "Interfaces", "", metrics=["rx_ok", "tx_ok", "if_errors"])
    res.card("chart", "Connections", "", metrics=["tcp_state", "recvq", "sendq"], height="h260")
    rows = [[s.host, s.entity, s.label, float(np.nansum(s.v)), int(s.t[int(np.nanargmax(s.v))])] for s in res.of("if_errors")]
    if rows:
        res.table("errors", "Interfaces with errors or drops", [("host", "Host"), ("if", "Interface"), ("what", "Counter"), ("n", "Increase", "int"), ("t", "Most at", "time")], rows, fixed=True)
    return res
