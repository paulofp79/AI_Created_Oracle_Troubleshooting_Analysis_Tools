"""Meminfo: /proc/meminfo over time."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..parsers import exawatcher as ew
from .base import CRITICAL, WARNING, Context, Result, SourceFile, each_text, num
from .limits import crit, warn

LINE = re.compile(r"^([\w()]+):\s+(\d+)(?: kB)?\s*$", re.M)
SHOWN = ["MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "SwapTotal", "SwapFree", "SwapCached", "Active", "Inactive", "Dirty",
         "Writeback", "AnonPages", "Mapped", "Shmem", "Slab", "SReclaimable", "SUnreclaim", "KernelStack", "PageTables", "Committed_AS",
         "CommitLimit", "AnonHugePages", "HugePages_Total", "HugePages_Free", "HugePages_Rsvd", "HugePages_Surp", "Hugepagesize", "Percpu", "Unevictable"]
GB = 1024 ** 2                                     # KB in a GiB


def parse(text: str) -> pd.DataFrame:
    keep = set(SHOWN)
    rows = []
    for t, block in ew.blocks(text):
        row = {k: float(v) for k, v in LINE.findall(block) if k in keep}
        if "MemTotal" in row:
            rows.append({"t": t, **row})
    return pd.DataFrame(rows)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames = [(ew.host_of(f, text), parse(text)) for f, text in each_text(files, ctx, res)]
    for host, df in ew.of_each_host(frames):
        t = df.t.to_numpy()
        have = lambda *c: all(x in df for x in c)  # noqa: E731
        page = df["Hugepagesize"] if have("Hugepagesize") else 2048
        parts = {}
        if have("HugePages_Total"):
            parts["huge"] = ("Huge pages", df.HugePages_Total * page / GB)
        parts |= {k: (label, df[c] / GB) for k, label, c in (
            ("anon", "Process memory", "AnonPages"), ("tables", "Page tables", "PageTables"), ("slab", "Kernel slab", "Slab"),
            ("cached", "Page cache", "Cached"), ("free", "Free", "MemFree")) if c in df}
        for k, (label, v) in parts.items():
            res.add(k, label, "GiB", t, v, host=host, floor=0.5)
        total = df.MemTotal / GB
        if have("MemAvailable"):
            res.add("available", "Available memory", "GiB", t, df.MemAvailable / GB, host=host, headline=True, floor=1)
            res.add("available_pct", "Available memory", "% left", t, 100 * df.MemAvailable / df.MemTotal, host=host, floor=2)
        if have("PageTables"):
            res.add("tables_pct", "Page tables", "% of memory", t, 100 * df.PageTables / df.MemTotal, host=host, floor=0.5)
        if have("SwapTotal", "SwapFree"):
            used = (df.SwapTotal - df.SwapFree) / GB
            res.add("swap_used", "Swap used", "GiB", t, used, host=host, headline=bool(used.max() > 0.1), floor=0.1)
        for k, label, c in (("dirty", "Dirty pages", "Dirty"), ("writeback", "Writeback", "Writeback"), ("shmem", "Shared memory outside huge pages", "Shmem"),
                            ("committed", "Committed memory", "Committed_AS"), ("kstack", "Kernel stacks", "KernelStack"), ("unreclaim", "Slab that cannot be reclaimed", "SUnreclaim")):
            if c in df:
                res.add(k, label, "GiB", t, df[c] / GB, host=host, floor=0.5)
        if have("HugePages_Total", "HugePages_Free"):
            free = (df.HugePages_Free - (df.HugePages_Rsvd if have("HugePages_Rsvd") else 0)) * page / GB
            res.add("huge_free", "Huge pages not in use", "GiB", t, free, host=host, floor=0.5)
            idle = float(np.nanmedian(free))
            if idle > max(0.10 * float(total.iloc[-1]), 16):
                res.finding(WARNING, "Huge pages are reserved but not used", f"About {num(idle, 3)} GiB of huge pages were free during the whole capture. Nothing else can use this memory.",
                            "Check that every SGA started with huge pages (alert log: 'Large Pages Information'), or lower vm.nr_hugepages.", host, metric="huge_free", t=int(t[0]))
        lost = (total.iloc[0] - total.iloc[-1])
        if abs(lost) > 1:
            res.finding(WARNING, "The memory size of the host changed", f"MemTotal went from {num(total.iloc[0])} to {num(total.iloc[-1])} GiB.", "", host, t=int(t[-1]))
        low = float((df.MemAvailable / df.MemTotal).min() * 100) if have("MemAvailable") else None
        res.kpi(f"Memory {host}".strip(), f"{num(total.iloc[-1])} GiB", f"lowest available {num(low, 3)}%" if low is not None else "", "critical" if low is not None and low <= crit("mem.available") else "")
        if have("SwapTotal", "SwapFree"):
            grew = float(used.max() - used.iloc[0])
            if grew > 0.5:
                k = int(used.to_numpy().argmax())
                res.finding(CRITICAL if used.max() > 0.5 * df.SwapTotal.max() / GB else WARNING, "Swap use grew", f"Swap use rose by {num(grew, 3)} GiB, to {num(used.max(), 3)} of {num(df.SwapTotal.max() / GB, 3)} GiB at its highest.",
                            "Memory ran short at that time. Compare process memory and page tables, then size the PGA or the SGA.", host, metric="swap_used", t=int(t[k]))
    res.check("available_pct", "Memory is running out", warn("mem.available"), crit("mem.available"),
              "See which part grew below: process memory (PGA, sessions), page tables (SGA without huge pages) or page cache that cannot be freed.", below=True, min_samples=2)
    res.check("tables_pct", "Page tables take a large part of memory", warn("mem.pagetables"), crit("mem.pagetables"),
              "The usual cause is an SGA that does not use huge pages with many sessions attached. Set use_large_pages=only and size vm.nr_hugepages.")
    res.card("chart", "Where memory goes", "Shared memory is part of the page cache, unless it uses huge pages.", metrics=["huge", "anon", "tables", "slab", "cached", "free"], pick="entity", stack=True)
    res.card("chart", "Available memory", "What a new process could still get without swapping.", metrics=["available_pct", "available"],
             refs=[{"v": warn("mem.available"), "label": "warning", "metric": "available_pct"}, {"v": crit("mem.available"), "label": "critical", "metric": "available_pct"}])
    res.card("chart", "More memory metrics", "", metrics=["swap_used", "dirty", "tables", "shmem", "huge_free", "committed", "unreclaim", "kstack", "writeback"], height="h260")
    return res
