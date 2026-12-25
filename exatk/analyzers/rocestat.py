"""Rocestat: traffic, congestion and error counters of every RoCE port."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, clock, counter_rates, each_text, num, spans_where
from .limits import crit, warn

VALUE = re.compile(r"(\d+)\(([-\d.]+)\)")
TIME = re.compile(r"^time:\s*(.+?)\s*$", re.M)
LANE = re.compile(r"^(\S+)\s+(\S.*?)\s+-\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+(\d+)\s+(-?\d+)\s*$", re.M)
TRAFFIC = {"port_rcv_packets", "port_xmit_packets", "unicast_rcv_packets", "unicast_xmit_packets", "multicast_rcv_packets", "multicast_xmit_packets",
           "rx_read_requests", "rx_write_requests", "rx_atomic_requests", "rx_dct_connect", "lifespan"}
# counter -> (weight, how many per hour make it worth a finding, what it says, what to do)
MEANING = {
    "out_of_sequence": (WARNING, 1000, "Packets arrived out of order, which means that packets were lost or delayed on the way in.", "Look for drops or congestion on the RoCE switches and at the sender; compare the ports, because one bad path shows on one port."),
    "packet_seq_err": (WARNING, 1000, "The other side reported a missing packet, so this port sent again.", "Packets from this port were lost. Check the switch ports for drops and pause frames."),
    "local_ack_timeout_err": (WARNING, 10, "An answer did not come in time and the request was sent again.", "The peer was down or the path was cut for a moment. Compare with Link state and RDS."),
    "implied_nak_seq_err": (WARNING, 100, "An answer was missing in the sequence.", "Packets were lost on the way back."),
    "duplicate_request": (INFO, 10_000, "The other side repeated requests.", "The peer did not get the answers in time."),
    "out_of_buffer": (WARNING, 100, "Messages arrived and no receive buffer was ready.", "The receiving process was too slow, usually for lack of CPU. Compare with CPU per core."),
    "rnr_nak_retry_err": (WARNING, 10, "The other side was not ready to receive after all retries.", "The peer was overloaded or its process ended."),
    "link_downed": (CRITICAL, 0, "The link went down.", "Check cable, transceiver and switch port."),
    "link_error_recovery": (CRITICAL, 0, "The link recovered from an error.", "Check cable, transceiver and switch port."),
    "symbol_error": (WARNING, 0, "The line had bit errors.", "Check cable and transceiver."),
    "local_link_integrity_errors": (WARNING, 0, "The line had more errors than allowed.", "Check cable and transceiver."),
    "excessive_buffer_overrun_errors": (WARNING, 0, "Port buffers overflowed.", "Check flow control (PFC) on the switch and on the host."),
    "port_rcv_errors": (WARNING, 0, "Damaged packets were received.", "Check cable, transceiver and switch port."),
    "port_rcv_remote_physical_errors": (WARNING, 0, "Damaged packets came from further away in the network.", "Check the links between the switches."),
    "port_xmit_discards": (WARNING, 0, "Packets were thrown away before they were sent.", "The port was congested or down."),
    "port_rcv_constraint_errors": (WARNING, 0, "Packets were refused by a rule of the port.", "Check partition keys and VLANs."),
    "port_xmit_constraint_errors": (WARNING, 0, "Packets were refused by a rule of the port.", "Check partition keys and VLANs."),
    "req_remote_access_errors": (INFO, 100, "A remote memory access was refused by the peer.", "Normal when a database process ends in the middle of a request."),
    "resp_remote_access_errors": (INFO, 100, "A remote memory access from a peer was refused.", "Normal when a database process ends in the middle of a request."),
}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    totals: dict[tuple[str, str, str], tuple[list[int], list[int]]] = {}
    gbps: dict[tuple[str, str, str], dict[int, float]] = {}
    lanes: dict[tuple[str, str, str, str], tuple[list[int], list[float]]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for block in text.split("RoCE HW counter stats")[1:]:
            m = TIME.search(block)
            t = ew.stamp(m.group(1)) if m else None
            if t is None:
                continue
            counters, _, lane = block.partition("==Per Lane Stat Start==")
            ports: list[str] = []
            for line in counters.split("\n"):
                words = line.split()
                if len(words) < 2:
                    continue
                if "(" not in line and words[0][:4] in ("mlx5", "mlx4", "roce", "bnxt"):
                    ports = words
                    continue
                values = VALUE.findall(line)
                if not ports or len(values) != len(ports):
                    continue
                for port, (total, per_s) in zip(ports, values):
                    if words[0] in ("port_rcv_data", "port_xmit_data"):
                        gbps.setdefault((host, port, words[0]), {})[t] = float(per_s)
                    else:
                        ts, vs = totals.setdefault((host, port, words[0]), ([], []))
                        ts.append(t)
                        vs.append(int(total))
            for dev, queue, no, _, _, tx, rx, pause, _ in LANE.findall(lane):
                for key, v in (("lane_tx", float(tx)), ("lane_rx", float(rx)), ("pause", float(pause))):
                    ts2, vs2 = lanes.setdefault((host, dev, f"{no} {queue}", key), ([], []))
                    ts2.append(t)
                    vs2.append(v)
    if not gbps and not totals:
        res.warn("No RoCE counters found.")
        return res
    speed = ctx.number("port_gbps", 100) or 100
    for (host, port, name), s in sorted(gbps.items()):
        t = np.array(sorted(s))
        v = np.array([s[x] for x in t])
        rcv = name == "port_rcv_data"
        res.add("rx" if rcv else "tx", "Received" if rcv else "Sent", "Gbps", t, v, port, host, headline=True, floor=1)
        res.add("util", "Port utilisation", "%", t, 100 * v / speed, f"{port} {'in' if rcv else 'out'}", host, floor=3)
    rows, resets = [], 0
    events: dict[tuple[str, str], list[tuple[float, float, str, np.ndarray, np.ndarray]]] = {}
    for (host, port, name), (ts, vs) in sorted(totals.items()):
        order = np.argsort(ts, kind="stable")
        rt, d, dt, n = counter_rates(np.array(ts)[order], np.array(vs, dtype=float)[order])
        resets += n
        total = float(np.nansum(d))
        if total <= 0:
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            per_s = d / dt
        if name in TRAFFIC:
            res.add("traffic", "Packets and requests", "/s", rt, per_s, f"{port} {name}", host, floor=1000)
            continue
        hours = max(float(np.nansum(dt)) / 3600, 0.01)
        res.add("event", "Errors and retries", "/s", rt, per_s, f"{port} {name}", host, floor=0.5)
        k = int(np.nanargmax(d))
        rows.append([host, port, name, total, total / hours, float(d[k]), int(rt[k]), MEANING.get(name, ("", 0, "", ""))[2]])
        if name in MEANING:
            events.setdefault((host, name), []).append((total, total / hours, port, rt, d))
    if resets:
        res.warn(f"{resets} port counter(s) went back to a lower value. Those intervals are left out.")
    for (host, name), hits in events.items():
        sev, many, what, todo = MEANING[name]
        hits.sort(key=lambda h: -h[0])
        total, per_hour, port, rt, d = hits[0]
        if per_hour < many:
            continue
        k = int(np.nanargmax(d))
        others = ", ".join(f"{h[2]} +{num(h[0])}" for h in hits[1:4])
        res.finding(sev, f"{name} increased", f"{what} On {port} it rose by {num(total)} ({num(per_hour, 3)} per hour), most at {clock(int(rt[k]))} (+{num(float(d[k]))})." + (f" Also: {others}." if others else ""),
                    todo, host, f"{port} {name}", "event", spans=spans_where(rt, d, d > max(3 * float(np.nanmedian(d)), 0)))
    for (host, dev, queue, key), (ts2, vs2) in sorted(lanes.items()):
        if max(vs2) <= 0:
            continue
        if key == "pause":
            order = np.argsort(ts2, kind="stable")
            rt, d, dt, _ = counter_rates(np.array(ts2)[order], np.array(vs2)[order])
            if np.nansum(d) > 0:
                res.add("pause", "Pause frames", "/s", rt, d / dt, f"{dev} queue {queue}", host, floor=1)
        else:
            res.add(key, "Sent per queue" if key == "lane_tx" else "Received per queue", "Gbps", ts2, vs2, f"{dev} queue {queue}", host, floor=1)
    res.check("util", "A RoCE port is close to its speed", warn("roce.util"), crit("roce.util"), f"Counted against {num(speed)} Gbps; change the port speed under Options if that is wrong. Find the scans or the redistribution that move the data.", min_samples=6)
    _balance(res)
    for host in dict.fromkeys(s.host for s in res.of("rx")):
        both = res.of("rx", host) + res.of("tx", host)
        s = max(both, key=lambda x: float(np.nanmax(x.v)))
        k = int(np.nanargmax(s.v))
        res.kpi(f"Highest port rate {host}".strip(), f"{num(float(s.v[k]), 3)} Gbps", f"{s.entity} {s.label.lower()}, {clock(int(s.t[k]))}")
    res.card("chart", "Traffic per port", "", metrics=["rx", "tx", "util"], refs=[{"v": warn("roce.util"), "label": "warning", "metric": "util"}])
    res.card("chart", "Errors and retries", "Per second, from the increase of each counter.", metrics=["event", "pause"], top=6)
    res.card("chart", "Packets, requests and queues", "", metrics=["traffic", "lane_tx", "lane_rx"], top=4, height="h260")
    rows.sort(key=lambda r: -r[3])
    if rows:
        res.table("events", "Counters that increased", [("host", "Host"), ("port", "Port"), ("name", "Counter", "code"), ("n", "Increase", "int"), ("hour", "Per hour", "num"), ("max", "Most in one interval", "int"), ("t", "At", "time"), ("what", "Meaning", "wrap")], rows, fixed=True)
    return res


def _balance(res: Result) -> None:
    """The two ports of an adapter carry the same kind of traffic; one that stays idle has a problem or is not used."""
    for host in dict.fromkeys(s.host for s in res.of("rx")):
        cards: dict[str, list] = {}
        for s in res.of("rx", host):
            cards.setdefault(s.entity.rsplit("_", 1)[0], []).append((float(np.nanmean(s.v)), s))
        for card, ports in cards.items():
            if len(ports) == 2:
                (low, a), (high, b) = sorted(ports, key=lambda p: p[0])
                if high > 1 and low < high * 0.1:
                    res.finding(WARNING, "One port of an adapter carries almost no traffic", f"{a.entity} received {num(low, 3)} Gbps on average, {b.entity} {num(high, 3)} Gbps.", "Check that both links are up and that the instances use both interfaces.", host, a.entity, "rx", t=int(a.t[0]))
