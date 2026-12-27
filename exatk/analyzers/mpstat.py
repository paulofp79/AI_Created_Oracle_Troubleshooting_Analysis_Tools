"""Mpstat: CPU use of the host and of every CPU."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..parsers import exawatcher as ew
from .base import Context, Result, SourceFile, each_text, num
from .limits import crit, warn

ROW = re.compile(r"^\d\d?:\d\d:\d\d[ \t].*$", re.M)
PARTS = [("usr", "User"), ("sys", "System"), ("iowait", "I/O wait"), ("irq", "Interrupts"), ("soft", "Soft interrupts"),
         ("steal", "Steal"), ("nice", "Nice"), ("guest", "Guest")]


def parse(text: str, start: int) -> pd.DataFrame | None:
    """One row per CPU and sample: t, cpu, usr, nice, sys, ... , idle, busy."""
    rows, head = [], None
    for line in ROW.findall(text):
        if "%" in line:
            head = head or line
        else:
            rows.append(line)
    if head is None or not rows:
        return None
    pm = head.split()[1] in ("AM", "PM")
    names = ["time", *(["pm"] if pm else []), *(x.strip("%").lower() for x in head.split()[2 if pm else 1:])]
    df = ew.read_table(rows, names)
    cols = [c for c in names if c not in ("time", "pm", "cpu")]
    df = ew.numbers(df, cols).dropna(subset=["idle"])
    if df.empty:
        return None
    change = df["time"].ne(df["time"].shift()) | (df["cpu"].astype("str").eq("all") & df["cpu"].astype("str").shift().ne("all"))
    first = df[change]
    ms = ew.clock_ms(first["time"].tolist(), start, first["pm"].tolist() if pm else None)
    df["t"] = np.repeat(ms, np.diff(np.append(np.flatnonzero(change.to_numpy()), len(df))))
    df["cpu"] = df["cpu"].astype("str")
    df["busy"] = (100 - df["idle"] - df.get("iowait", 0.0)).clip(0, 100)
    return df[["t", "cpu", *cols, "busy"]]


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames, cpus = [], dict(ctx.cpus)
    for f, text in each_text(files, ctx, res):
        host, start = ew.host_of(f, text), ew.start_of(f, text)
        df = parse(text, start) if start is not None else None
        if df is None:
            res.warn(f"{f.name}: no CPU samples found.")
            continue
        cpus[host] = ew.cpus_of(text) or cpus.get(host, 0)
        whole = df[df.cpu == "all"].drop(columns="cpu")
        core = df[df.cpu != "all"]
        frames.append((host, whole, core.pivot_table(index="t", columns="cpu", values=["busy", "soft"], aggfunc="last").astype("float32")))
    for host in sorted({h for h, _, _ in frames}):
        whole = pd.concat([w for h, w, _ in frames if h == host]).sort_values("t", kind="stable")
        t = whole.t.to_numpy()
        res.add("busy", "Host CPU busy", "%", t, whole.busy, host=host, headline=True, floor=3)
        for key, label in PARTS:
            if key in whole and whole[key].max() > 0:
                res.add(key, label, "%", t, whole[key], host=host, floor=1)
        cores = [c for h, _, c in frames if h == host and len(c)]
        if cores:
            c = pd.concat(cores).sort_index(kind="stable")
            ids = sorted(c["busy"].columns, key=lambda x: int(x) if x.isdigit() else 9999)
            ct = c.index.to_numpy()
            for i in ids:
                res.add("core_busy", "CPU busy", "%", ct, c["busy"][i], f"cpu{i}", host, floor=10)
            if "soft" in c:
                for i in ids:
                    if np.nanmax(c["soft"][i].to_numpy(), initial=0) >= 1:
                        res.add("core_soft", "Soft interrupts per CPU", "%", ct, c["soft"][i], f"cpu{i}", host, floor=5)
            busy = c["busy"].to_numpy()
            res.add("hot", "CPUs above 95%", "CPUs", ct, np.where(np.isnan(busy).all(axis=1), np.nan, (busy >= 95).sum(axis=1)), host=host, floor=1)

    res.check("busy", "Host CPU is saturated", warn("cpu.busy"), crit("cpu.busy"),
              "Find the processes behind it on the Processes and Top pages, and the SQL in AWR for the same minutes. Check that instance caging (cpu_count) of all databases fits the host.")
    res.check("steal", "CPU stolen by the hypervisor", warn("cpu.steal"), crit("cpu.steal"),
              "Other virtual machines on the same server used the physical CPUs. Compare their load, and check the CPU over-provisioning of the server.")
    res.check("iowait", "CPUs idle while waiting for local I/O", warn("cpu.iowait"), crit("cpu.iowait"),
              "This is local or NFS I/O, not cell I/O. See the Iostat and NFS pages.")
    res.check("core_soft", "Network interrupts load single CPUs", warn("cpu.soft"), crit("cpu.soft"),
              "Check the interrupt affinity and queue count of the network adapters. LMS and clusterware processes on these CPUs are slowed down.", min_samples=6)
    # single CPUs at their ceiling matter only while the host has room; otherwise the finding above says it
    for host in res_hosts(res):
        whole = res.of("busy", host)
        if whole and np.nanpercentile(whole[0].v, 95) < warn("cpu.busy"):
            res.check("core_busy", "Single CPUs stay at 100%", warn("cpu.core"), None,
                      "A single-threaded process or an interrupt queue is at its limit although the host is not. The Top page shows which process runs near 100%.",
                      min_samples=12, series=res.of("core_busy", host))
    for host in res_hosts(res):
        s = res.of("busy", host)[0]
        res.kpi(f"CPU busy {host}".strip(), f"{num(np.nanmean(s.v), 3)}%", f"95th percentile {num(np.nanpercentile(s.v, 95), 3)}%, highest {num(np.nanmax(s.v), 3)}%"
                + (f", {cpus[host]} CPUs" if cpus.get(host) else ""))
    res.card("chart", "Host CPU by type", "Share of all CPUs. Everything that is not drawn was idle.", metrics=[k for k, _ in PARTS], pick="entity", stack=True)
    if len(res_hosts(res)) > 1:
        res.card("chart", "CPU busy per host", "", metrics=["busy"], refs=[{"v": warn("cpu.busy"), "label": "warning"}])
    res.card("heat", "Every CPU", "The hottest CPUs first. Each step shows its highest sample. Click a row to see it as a line.", metrics=["core_busy", "core_soft"], rows=32)
    res.card("chart", "CPUs above 95%", "How many CPUs were at their ceiling at the same time.", metrics=["hot"], height="h260")
    return res


def res_hosts(res: Result) -> list[str]:
    return list(dict.fromkeys(s.host for s in res.series if s.metric == "busy"))
