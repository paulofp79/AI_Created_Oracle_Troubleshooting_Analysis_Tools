"""Top and TopPid: load, task states, and what used the CPU."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import CRITICAL, WARNING, Context, Result, SourceFile, each_text, num
from .limits import crit, warn

LOAD = re.compile(r"load average: ([\d.]+), ([\d.]+), ([\d.]+)")
TASKS = re.compile(r"^(?:Tasks|Threads):(.*)$", re.M)
CPU = re.compile(r"^%?Cpu\(s\):(.*)$", re.M)
MEM = re.compile(r"^([KMGTPE])iB (Mem|Swap)\s*:(.*)$", re.M)
STATES = {"running": "Running", "sleeping": "Sleeping", "stopped": "Stopped", "zombie": "Zombie"}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    gauges: dict[tuple[str, str], list[tuple[int, float]]] = {}
    groups: dict[tuple[str, str], dict[int, float]] = {}
    procs: dict[tuple[str, str, str], list] = {}
    threads = False
    sizes = {}
    samples: dict[str, set[int]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        threads = threads or "\nThreads:" in text[:20000]
        sizes[host] = int(ctx.number("cpus", 0)) or ctx.cpus.get(host, 0)
        for t, block in ew.blocks(text):
            head, _, body = block.partition("PID USER")
            m = LOAD.search(head)
            if not m:
                continue
            samples.setdefault(host, set()).add(t)
            gauges.setdefault((host, "load"), []).append((t, float(m.group(1))))
            if m := TASKS.search(head):
                for n, state in re.findall(r"(\d+)\s+(\w+)", m.group(1)):
                    if state in ("total", *STATES):
                        gauges.setdefault((host, state), []).append((t, float(n)))
            if m := CPU.search(head):
                got = {k: float(v) for v, k in re.findall(r"([\d.]+)\s*(\w\w)", m.group(1))}
                for k in ("us", "sy", "wa", "si", "st"):
                    if k in got:
                        gauges.setdefault((host, "cpu_" + k), []).append((t, got[k]))
            names = body.split("\n", 1)[0].split()       # after "PID USER": PR NI VIRT RES SHR S %CPU %MEM TIME+ COMMAND
            if "%CPU" not in names:
                continue
            c, r = names.index("%CPU") + 2, names.index("RES") + 2
            last = len(names) + 1
            for line in body.split("\n")[1:]:
                w = line.split(None, last)
                if len(w) <= last or not w[0].isdigit():
                    continue
                try:
                    cpu = float(w[c].replace(",", "."))
                except ValueError:
                    continue
                if cpu <= 0:
                    continue
                cmd = w[last]
                g = groups.setdefault((host, ew.program(cmd)), {})
                g[t] = g.get(t, 0.0) + cpu
                p = procs.setdefault((host, w[0], cmd[:200]), [w[1], 0, 0.0, 0.0, t, 0.0])
                p[1] += 1
                p[2] += cpu
                if cpu > p[3]:
                    p[3], p[4] = cpu, t
                p[5] = max(p[5], ew.size_bytes(w[r], "k") or 0)
    if not gauges:
        res.warn("No top output found.")
        return res
    labels = {"load": ("Load average (1 min)", "threads", 5), "total": ("Threads" if threads else "Processes", "", 50), "running": ("Running", "", 5), "sleeping": ("Sleeping", "", 100),
              "stopped": ("Stopped", "", 1), "zombie": ("Zombie", "", 5), "cpu_us": ("User", "%", 2), "cpu_sy": ("System", "%", 2), "cpu_wa": ("I/O wait", "%", 2), "cpu_si": ("Soft interrupts", "%", 2), "cpu_st": ("Steal", "%", 1)}
    for (host, key), rows in gauges.items():
        t, v = zip(*rows)
        label, unit, floor = labels[key]
        res.add(key, label, unit, t, v, host=host, headline=key == "load" and not (threads and "toppid" in ctx.kinds), floor=floor)
        if key == "load" and sizes.get(host):
            res.add("load_cpu", "Load per CPU", "× CPUs", t, np.array(v) / sizes[host], host=host, floor=0.1)
    for host in samples:
        at = np.array(sorted(samples[host]))
        top = sorted(((sum(g.values()), k, g) for (h, k), g in groups.items() if h == host), key=lambda x: -x[0])[:60]
        for _, name, g in top:                          # top only lists the busiest: not listed means it used little
            res.add("cpu", "CPU by program (100% = one CPU)", "%", at, [g.get(int(t), 0.0) for t in at], name, host, floor=20)
    n = {h: len(s) for h, s in samples.items()}
    rows = [[h, pid, p[0], cmd, p[2] / n[h], p[3], p[4], 100 * p[1] / n[h], p[5]] for (h, pid, cmd), p in procs.items()]
    rows.sort(key=lambda r: -r[4])
    for host in samples:
        s = res.of("load", host)[0]
        res.kpi(f"Load {host}".strip(), num(float(np.nanmean(s.v)), 3), f"highest {num(float(np.nanmax(s.v)), 4)}" + (f", {sizes[host]} CPUs" if sizes[host] else ""))
        if not sizes[host]:
            res.warn(f"The CPU count of {host or 'this host'} is not in the files, so the load is not judged. Set it under Options, or add an Mpstat or Iostat file.")
        lead = max(res.of("cpu", host), key=lambda x: float(np.nanmean(x.v)), default=None)
        if lead:
            res.kpi(f"Most CPU {host}".strip(), lead.entity, f"{num(float(np.nanmean(lead.v)) / 100, 3)} CPUs on average")
    # one thread cannot use more than one CPU, so near 100% it is the bottleneck; for a whole process that is not so
    if threads:
        hot = [r for r in rows if r[4] >= 90 and r[7] >= 50]
        for r in hot[:5]:
            res.finding(CRITICAL if re.search(r"_(lms|lgwr|lg\d|lmd|ckpt|dbw)", r[3]) else WARNING, "A thread is at the limit of one CPU",
                        f"{r[3][:80]} (PID {r[1]}) used {num(r[4], 3)}% of one CPU on average and was listed in {num(r[7], 3)}% of the samples.",
                        "This work cannot run faster on this host. For LMS, LGWR or LMD the whole database waits: look at the AWR waits of the same time.", r[0], ew.program(r[3]), "cpu", t=r[6])
    if threads or "top" not in ctx.kinds:                 # both files show the same load: judge it once
        res.check("load_cpu", "Load is higher than the CPU count", warn("load.per_cpu"), crit("load.per_cpu"), "Threads wait for a CPU, or many wait uninterruptibly. VMStat separates the two.")
    res.check("zombie", "Many zombie processes", warn("ps.zombie"), None, "Their parent process does not collect them. The Processes page shows the parent.")
    res.card("chart", "Load average", "", metrics=["load", "running", "zombie", "total"], refs=[{"v": c, "label": f"{c} CPUs", "metric": "load", "host": h} for h, c in sizes.items() if c])
    res.card("chart", "CPU by program", "Processes that do the same work are added up (all foregrounds of an instance, all LMS). 100% is one CPU.", metrics=["cpu"])
    res.card("heat", "CPU by program over time", "", metrics=["cpu"], rows=25)
    res.table("processes", "Threads" if threads else "Processes", [("host", "Host"), ("pid", "PID"), ("user", "User"), ("cmd", "Command", "code"), ("avg", "CPU % average", "num"), ("max", "CPU % max", "num"), ("at", "Highest at", "time"),
              ("seen", "Listed in", "pct"), ("res", "Memory (RES) max", "bytes")], rows[:3000], "Average over the whole capture; a process that was not listed counts as zero.", fixed=True)
    return res
