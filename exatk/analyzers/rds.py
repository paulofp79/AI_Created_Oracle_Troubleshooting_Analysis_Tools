"""RDSinfo: RDS counters per host with an explanation for each, and probe latency to every storage cell and node."""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from ..parsers import exawatcher as ew
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, clock, counter_rates, duration, each_text, num, spans_where
from .limits import crit, warn

KNOWN: dict[str, dict[str, str]] = json.loads((Path(__file__).parent / "rds_counters.json").read_text(encoding="utf-8"))
COUNTER = re.compile(r"^\s+([a-z][a-z0-9_]+)\s+(\d+)\s*$", re.M)
SECTION = re.compile(r"^===(.+?)===\s*$", re.M)
PROBE = re.compile(r"^(?:\[INFO:(\d{4}-\d\d-\d\d)[-T ](\d\d:\d\d:\d\d)\])?.*?\brds-ping\b.*?-Q (\d+) .*?-I (\S+) (\S+?):[ \t]+(?:\d+: )?([\d.]+) usec", re.M)
LOST = re.compile(r"^.*\brds-ping\b.*?-Q (\d+) .*?-I (\S+) (\S+?):(?!.*usec)(.*)$", re.M)
PING = re.compile(r"^.*(?<!rds-)\bping -W.*?-I (\S+) (\S+?):[ \t]*(?:([\d.]+) ms|(.*))$", re.M)
# more than this many per hour is a problem; below it is a race that happens on every busy system
PER_HOUR = {"recv_drop_no_sock": 100_000, "recv_drop_dead_sock": 1000, "recv_drop_old_seq": 1000, "conn_reset": 20, "ib_rx_ring_empty": 100, "ib_tx_ring_full": 10_000, "ib_tx_stalled": 10,
            "send_queue_full": 1000, "cong_send_blocked": 1000, "cong_send_error": 1000}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    counters: dict[tuple[str, str], dict[int, int]] = {}
    probes: dict[tuple[str, str, str, str], dict[int, list[float]]] = {}
    pings: dict[tuple[str, str, str], dict[int, list[float]]] = {}
    lost: dict[tuple[str, str, str], list[int]] = {}
    retrans: dict[str, dict[int, int]] = {}
    seen: set[tuple] = set()
    frames: dict[int, list[tuple[str, str, str, float]]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            parts = SECTION.split(block)
            for name, body in zip(parts[1::2], parts[2::2]):
                if "rds-info -c" in name:
                    # each host has its own counters: they never mix, whatever the order of the files
                    for k, v in COUNTER.findall(body):
                        counters.setdefault((host, k), {})[t] = int(v)
                elif "rds-info -st" in name or "rds-info -t" in name:
                    m = body.find("Retransmit Message Queue")
                    if m >= 0:
                        retrans.setdefault(host, {})[t] = sum(1 for x in body[m:].split("\n")[2:] if x.strip()[:1].isdigit())
            if "ping" not in block:
                continue
            for day, hms, q, src, dst, usec in PROBE.findall(block):
                # the same probe can be in two overlapping files
                key = (host, day, hms, q, src, dst, usec, t)
                if key in seen:
                    continue
                seen.add(key)
                probes.setdefault((host, src, dst, q), {}).setdefault(t, []).append(float(usec))
                frames.setdefault(t, []).append((src, dst, q, float(usec)))
            for q, src, dst, _ in LOST.findall(block):
                lost.setdefault((host, src, dst), []).append(t)
            for src, dst, ms, bad in PING.findall(block):
                if ms:
                    pings.setdefault((host, src, dst), {}).setdefault(t, []).append(float(ms) * 1000)
                else:
                    lost.setdefault((host, src, dst), []).append(t)
    if not counters and not probes:
        res.warn("No RDS counters or probes found.")
        return res
    _counters(res, counters)
    _probes(res, probes, pings, lost)
    for host, s in retrans.items():
        ts = sorted(s)
        res.add("retrans_queue", "Messages waiting for an acknowledgement", "messages", ts, [s[t] for t in ts], host=host, floor=20)
    if frames:
        routes = sorted({(s, d) for rows in frames.values() for s, d, _, _ in rows}, key=lambda r: [int(x) if x.isdigit() else x for x in re.split(r"\D+", r[0] + "." + r[1])])
        queues = sorted({q for rows in frames.values() for _, _, q, _ in rows}, key=int)
        ri, qi, times = {r: i for i, r in enumerate(routes)}, {q: i for i, q in enumerate(queues)}, sorted(frames)
        res.extras["probes"] = {"times": times, "routes": routes, "queues": queues, "rows": [[[ri[(s, d)], qi[q], u] for s, d, q, u in frames[t]] for t in times]}
        res.card("rdsnet", "Probe network", "Every rds-ping between this host and the other nodes and cells. Width and colour show latency, not traffic.")
    res.card("heat", "Probe latency per route", "The slowest routes first. Highest of all queues in each sample.", metrics=["probe", "ping"], rows=30, limits=[warn("rds.ping")])
    res.card("chart", "Probe latency", "", metrics=["probe_all"], refs=[{"v": warn("rds.ping"), "label": "warning"}], height="h260")
    res.card("chart", "Counters", "Counters: per second, from the increase between two samples of the same host. Levels: values that go up and down, such as buffers in use.", metrics=["counter", "level"], top=4)
    for name in ("known", "counters", "routes"):
        if name in res.tables:
            tab = res.tables[name]
            res.card("table", tab["title"], {"known": "Counters that increased and have a known meaning.", "counters": "Increase over the capture.", "routes": "Slowest first."}[name], table=name, fixed=True)
    return res


def _counters(res: Result, counters: dict[tuple[str, str], dict[int, int]]) -> None:
    rows, known, resets = [], [], 0
    for (host, name), s in counters.items():
        t = np.array(sorted(s))
        if len(t) < 2:
            continue
        v = np.array([s[x] for x in t], dtype=float)
        rt, d, dt, n = counter_rates(t, v)
        if n > max(2, len(rt) * 0.05):                    # goes up and down: a level such as ib_rx_total_frags, not a counter
            res.add("level", "Level", "", t, v, name, host, floor=1000)
            continue
        resets += n
        total = float(np.nansum(d))
        if total <= 0:
            continue
        hours = max(float(np.nansum(dt)) / 3600, 0.01)
        k = int(np.nanargmax(d / dt))
        res.add("counter", "Counter increase", "/s", rt, d / dt, name, host, floor=1)
        rows.append([host, name, total, total / hours, float(d[k] / dt[k]), int(rt[k]), s[int(t[-1])]])
        if name in KNOWN:
            info = KNOWN[name]
            many = total / hours >= PER_HOUR.get(name, 0)
            sev = {"critical": CRITICAL, "warning": WARNING}.get(info["severity"], INFO)
            if not many:
                sev = INFO
            known.append([sev, host, name, total, total / hours, info["explanation"], info["implication"]])
            if sev != INFO:
                high = d / dt > max(3 * float(np.nanmedian(d / dt)), 0)
                res.finding(sev, f"{name} increased", f"{info['explanation']} It rose by {num(total)} in {duration(hours * 3600_000)} ({num(total / hours, 3)} per hour), fastest at {clock(int(rt[k]))}.",
                            info["implication"], host, name, "counter", spans=spans_where(rt, d, high))
    if resets:
        res.warn(f"RDS counters were reset {resets} time(s), by a restart or a driver reload. Those intervals are left out.")
    order = {CRITICAL: 0, WARNING: 1, INFO: 2}
    known.sort(key=lambda r: (order[r[0]], -r[3]))
    rows.sort(key=lambda r: -r[2])
    if known:
        res.table("known", "What the counters mean", [("sev", "Weight", "sev"), ("host", "Host"), ("name", "Counter", "code"), ("n", "Increase", "int"), ("hour", "Per hour", "num"), ("what", "Meaning", "wrap"), ("do", "What it implies", "wrap")], known, card=False)
    res.table("counters", "All counters that increased", [("host", "Host"), ("name", "Counter", "code"), ("n", "Increase", "int"), ("hour", "Per hour", "num"), ("max", "Highest per second", "num"), ("t", "At", "time"), ("last", "Last value", "int")], rows, card=False)


def _probes(res: Result, probes: dict, pings: dict, lost: dict) -> None:
    routes: dict[tuple[str, str, str], dict[int, list[float]]] = {}
    for (host, src, dst, q), s in probes.items():
        r = routes.setdefault((host, src, dst), {})
        for t, v in s.items():
            r.setdefault(t, []).extend(v)
    rows, by_host = [], {}
    for metric, label, group in (("probe", "RDS probe latency", routes), ("ping", "ICMP ping latency", pings)):
        for (host, src, dst), s in group.items():
            t = sorted(s)
            res.add(metric, label, "µs", t, [max(s[x]) for x in t], f"{src} → {dst}", host, floor=100)
            if metric == "probe":
                values = np.array([v for x in t for v in s[x]])
                rows.append([host, src, dst, len(values), float(values.mean()), float(np.percentile(values, 95)), float(values.max()), t[int(np.argmax([max(s[x]) for x in t]))], len(lost.get((host, src, dst), []))])
                h = by_host.setdefault(host, {})
                for x in t:
                    h.setdefault(x, []).extend(s[x])
    for host, s in by_host.items():
        t = sorted(s)
        for name, fn in (("median", np.median), ("95th percentile", lambda v: np.percentile(v, 95)), ("highest", np.max)):
            res.add("probe_all", "RDS probe latency, all routes", "µs", t, [float(fn(s[x])) for x in t], name, host, headline=name == "95th percentile", floor=50)
        every = np.array([v for x in t for v in s[x]])
        res.kpi(f"Probe latency {host}".strip(), f"{num(float(np.median(every)))} µs", f"95th percentile {num(float(np.percentile(every, 95)))} µs, highest {num(float(every.max()))} µs")
    # one slow answer is normal; a route that is slow again and again, or all routes slow at once, is not
    for host in by_host:
        all95 = [s for s in res.of("probe_all", host) if s.entity == "95th percentile"]
        res.check("probe_all", "RDS probes are slow on many routes at once", warn("rds.ping"), crit("rds.ping"), "This host was busy (CPU, interrupts) or its RoCE ports were. Compare with CPU per core and RoCE ports.", min_samples=2, series=all95)
        slow = [r for r in rows if r[0] == host and r[5] >= warn("rds.ping")]
        usual = float(np.median([r[5] for r in rows if r[0] == host]))
        slow = sorted((r for r in slow if r[5] > 2 * usual), key=lambda r: -r[5])
        if slow:
            r = slow[0]
            res.finding(CRITICAL if r[5] >= crit("rds.ping") else WARNING, "Some routes are slower than the others", f"{r[1]} → {r[2]}: 95th percentile {num(r[5])} µs, against {num(usual)} µs on a usual route."
                        + (f" {len(slow) - 1} more route(s) are slow too." if len(slow) > 1 else ""), "Look at the target of these routes: its load, its RoCE ports and its cable.", host, f"{r[1]} → {r[2]}", "probe", t=r[7])
        gone = {k: v for k, v in lost.items() if k[0] == host}
        n = sum(len(v) for v in gone.values())
        if n:
            (_, src, dst), at = max(gone.items(), key=lambda kv: len(kv[1]))
            res.finding(CRITICAL if n >= 10 else WARNING, "Probes got no answer", f"{num(n)} probe(s) failed on {len(gone)} route(s), most on {src} → {dst} ({len(at)}).", "The target was down, or the path to it was. Compare with Link state and the clusterware log.", host, f"{src} → {dst}", "probe", t=min(at))
    if rows:
        rows.sort(key=lambda r: -r[5])
        res.table("routes", "Routes", [("host", "Host"), ("src", "From", "code"), ("dst", "To", "code"), ("n", "Probes", "int"), ("avg", "Average µs", "num"), ("p95", "p95 µs", "num"), ("max", "Highest µs", "num"), ("t", "At", "time"), ("lost", "No answer", "int")], rows, card=False)
