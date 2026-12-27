"""Numa: numastat -m -n. Memory per node, and allocations that had to go to the other node."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import WARNING, Context, Result, SourceFile, counter_rates, each_text, num

GAUGES = {"MemFree": "Free memory", "MemUsed": "Used memory", "AnonPages": "Process memory", "FilePages": "Page cache", "PageTables": "Page tables",
          "Slab": "Kernel slab", "Shmem": "Shared memory"}
COUNTERS = {"numa_hit": "Allocated on the wanted node", "numa_miss": "Allocated here, wanted elsewhere", "numa_foreign": "Wanted here, allocated elsewhere", "other_node": "Used by processes of another node"}
ROW = re.compile(r"^(\w[\w()]*)\s+([\d.]+(?:\s+[\d.]+)+)\s*$", re.M)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    data: dict[tuple[str, str, int], list[tuple[int, float]]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            m = re.search(r"^((?:\s+Node \d+)+)", block, re.M)
            nodes = re.findall(r"Node (\d+)", m.group(1)) if m else []
            for key, rest in ROW.findall(block):
                vals = rest.split()
                if key in GAUGES or key.lower() in COUNTERS or key in ("HugePages_Total", "HugePages_Free", "MemTotal"):
                    for n, v in zip(nodes, vals):
                        data.setdefault((host, key, int(n)), []).append((t, float(v)))
    if not data:
        res.warn("No numastat output found.")
        return res
    hosts = sorted({h for h, _, _ in data})
    for (host, key, node), rows in sorted(data.items()):
        t, v = (np.array(x) for x in zip(*sorted(rows)))
        name = f"node {node}"
        if key in GAUGES:
            res.add(key.lower(), GAUGES[key], "GiB", t, v / 1024, name, host, headline=key == "MemFree" and len(hosts) < 5, floor=1)
        elif key == "HugePages_Free":
            res.add("huge_free", "Free huge pages", "GiB", t, v / 1024, name, host, floor=1)
        elif key.lower() in COUNTERS:
            rt, d, dt, _ = counter_rates(t, v)
            if len(rt):
                res.add(key.lower(), COUNTERS[key.lower()], "MiB/s", rt, d / dt, name, host, floor=1)
    for host in hosts:
        free = res.of("memfree", host)
        if len(free) > 1:
            low = min(free, key=lambda s: float(np.nanmin(s.v)))
            other = max(free, key=lambda s: float(np.nanmedian(s.v)))
            total = data.get((host, "MemTotal", int(low.entity.split()[1])))
            size = total[-1][1] / 1024 if total else None
            lowest, k = float(np.nanmin(low.v)), int(np.nanargmin(low.v))
            if size and lowest < 0.05 * size and np.nanmedian(other.v) > 4 * max(lowest, 0.1):
                res.finding(WARNING, "One NUMA node is out of memory while the other has room",
                            f"{low.entity} had {num(lowest, 3)} GiB free of {num(size)} GiB; {other.entity} usually had {num(float(np.nanmedian(other.v)))} GiB free.",
                            "Processes bound to the full node swap or fail although the host has free memory. Check cgroup and numactl bindings, and huge pages per node.", host, low.entity, "memfree", t=int(low.t[k]))
        miss = res.of("numa_miss", host)
        top = max((float(np.nanmax(s.v)) for s in miss), default=0)
        res.kpi(f"Remote allocations {host}".strip(), f"{num(top, 3)} MiB/s", "highest rate of memory taken from the wrong node", "warning" if top > 100 else "")
    res.check("numa_miss", "Memory is allocated on the wrong node", 100, None, "The wanted node had no free memory. Access to the other node is slower.", min_samples=2)
    res.card("chart", "Memory per node", "", metrics=[k.lower() for k in GAUGES] + ["huge_free"])
    res.card("chart", "Allocations", "From the cumulative numastat counters. An interval with a counter reset is left out.", metrics=["numa_miss", "numa_foreign", "other_node", "numa_hit"], height="h260")
    return res
