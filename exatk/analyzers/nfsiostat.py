"""Nfsiostat: operations, throughput, retransmissions and latency per NFS mount."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import Context, Result, SourceFile, each_text, num
from .limits import crit, warn

MOUNT = re.compile(r"^(\S+) mounted on (\S+?):\s*$", re.M)
METRICS = {
    "exec": ("Execution time", "ms", 2), "rtt": ("Round trip", "ms", 2), "queue": ("Client queue time", "ms", 2), "kbps": ("Throughput", "KB/s", 200), "ops": ("Operations", "/s", 5),
    "retrans": ("Retransmissions", "%", 0.1), "errors": ("Errors", "%", 0.1), "backlog": ("RPC backlog", "", 0.5),
}
NAMES = {"ops/s": "ops", "kb/s": "kbps", "avg rtt (ms)": "rtt", "avg exe (ms)": "exec", "avg queue (ms)": "queue", "retrans": "retrans", "errors": "errors"}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    data: dict[tuple[str, str, str], list[tuple[int, float]]] = {}
    servers: dict[tuple[str, str], str] = {}
    first_blocks = 0
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        interval = ew.header(text).get("sample interval(s)", "")
        step = int(float(interval) * 1000) if re.fullmatch(r"[\d.]+", interval) else 0
        for t0, block in ew.blocks(text):
            seen: dict[str, int] = {}
            parts = MOUNT.split(block)
            # one marker can be followed by several reports (nfsiostat <interval> <count>); each repeats the mounts
            repeats = len(parts) // 3 > len(set(parts[2::3]))
            for server, mount, body in zip(parts[1::3], parts[2::3], parts[3::3]):
                n = seen[mount] = seen.get(mount, 0) + 1
                if repeats and n == 1:             # the first report is the average since the mount
                    first_blocks += 1
                    continue
                t = t0 + (n - 1) * step
                servers[(host, mount)] = server
                lines = [x for x in body.split("\n") if x.strip()]
                if len(lines) > 1 and "bklog" in lines[0]:
                    vals = lines[1].split()
                    if len(vals) >= 2:
                        data.setdefault((host, mount, "all ops"), []).append((t, float(vals[0])))
                        data.setdefault((host, mount, "backlog"), []).append((t, float(vals[1])))
                for i, line in enumerate(lines[:-1]):
                    m = re.match(r"^(read|write):\s+(.*)$", line)
                    if not m:
                        continue
                    heads = re.split(r"\s{2,}", m.group(2).strip().lower())
                    vals = re.findall(r"\d+ \(([\d.]+)%\)|([\d.]+)", lines[i + 1])
                    got = dict(zip(heads, (float(a or b) for a, b in vals)))
                    ops = got.get("ops/s", 0)
                    for h, v in got.items():
                        key = NAMES.get(h)
                        if key:                    # no operation, no latency
                            data.setdefault((host, mount, f"{m.group(1)} {key}"), []).append((t, v if ops > 0 or key in ("ops", "kbps") else float("nan")))
    if not data:
        res.warn("No NFS mounts found.")
        return res
    for (host, mount, key), rows in data.items():
        t, v = (np.array(x) for x in zip(*rows))
        op, _, name = key.rpartition(" ")
        if name in ("ops", "kbps", "errors", "retrans", "backlog") and not np.nanmax(v, initial=0) > 0:
            continue
        label, unit, floor = METRICS[name]
        res.add(name, label, unit, t, v, f"{mount} {op}".strip(), host, floor=floor)
    rows = []
    for (host, mount), server in sorted(servers.items()):
        def peak(m: str, op: str) -> float | None:
            s = next((s for s in res.of(m, host) if s.entity == f"{mount} {op}"), None)
            return float(np.nanmax(s.v)) if s else None
        rows.append([host, mount, server, peak("ops", "read"), peak("ops", "write"), peak("kbps", "read"), peak("kbps", "write"), peak("exec", "read"), peak("exec", "write"), peak("retrans", "read"), peak("retrans", "write")])
    rows.sort(key=lambda r: -((r[5] or 0) + (r[6] or 0)))
    busy = sum(1 for r in rows if r[3] or r[4])
    res.kpi("Mounts", num(len(rows)), f"{busy} with reads or writes during the capture")
    worst = max(res.of("exec"), key=lambda s: float(np.nanmax(s.v)), default=None)
    if worst:
        res.kpi("Slowest operation", f"{num(float(np.nanmax(worst.v)), 3)} ms", worst.entity)
    res.check("exec", "NFS operations are slow", warn("nfs.exec"), crit("nfs.exec"),
              "Compare round trip with client queue time: a long round trip is the network or the server, a long queue is this client (few slots, or too much at once).", min_samples=2)
    res.check("retrans", "NFS requests are sent again", warn("nfs.retrans"), crit("nfs.retrans"), "Packets are lost between this host and the NFS server, or the server answers too late. See the Netstat page.", min_samples=1)
    res.check("errors", "NFS operations fail", 0.01, None, "Look in /var/log/messages for the mount and the error.", min_samples=1)
    res.check("backlog", "NFS requests wait for a slot", 1, 10, "The client has more requests than it may send at once. Consider nconnect or Direct NFS.", min_samples=2)
    res.card("chart", "Mounts compared", "A mount is only drawn while it does something.", metrics=["exec", "rtt", "queue", "kbps", "ops", "retrans", "errors", "backlog"])
    res.table("mounts", "Mounts", [("host", "Host"), ("mount", "Mount"), ("server", "Server path"), ("rops", "Reads/s max", "num"), ("wops", "Writes/s max", "num"), ("rkb", "Read KB/s max", "num"),
              ("wkb", "Write KB/s max", "num"), ("rex", "Read ms max", "num"), ("wex", "Write ms max", "num"), ("rre", "Read retrans % max", "num"), ("wre", "Write retrans % max", "num")], rows, fixed=True)
    return res
