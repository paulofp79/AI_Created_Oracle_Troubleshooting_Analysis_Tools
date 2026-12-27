"""Vmstat: run queue, blocked processes, swapping, memory and CPU."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..parsers import exawatcher as ew
from .base import Context, Result, SourceFile, each_text, num
from .limits import crit, warn

# column -> (label, unit, floor for comparisons). si/so are KB per second and bi/bo blocks of 1 KB per second (man vmstat)
COLS = {
    "r": ("Run queue", "threads", 2), "b": ("Uninterruptible wait", "processes", 2), "swpd": ("Swap used", "KB", 10240),
    "free": ("Free memory", "KB", 1048576), "buff": ("Buffers", "KB", 102400), "cache": ("Page cache", "KB", 1048576),
    "si": ("Swap in", "KB/s", 50), "so": ("Swap out", "KB/s", 50), "bi": ("Blocks in", "KB/s", 1024), "bo": ("Blocks out", "KB/s", 1024),
    "in": ("Interrupts", "/s", 1000), "cs": ("Context switches", "/s", 1000), "us": ("User", "%", 2), "sy": ("System", "%", 2),
    "id": ("Idle", "%", 2), "wa": ("I/O wait", "%", 2), "st": ("Steal", "%", 1), "gu": ("Guest", "%", 1),
}
STAMPED = re.compile(r"^(?:(\d{4}-\d\d-\d\d|\d\d/\d\d/\d{4})[ T])?(\d\d?:\d\d:\d\d)(?:\s+([AP]M))?\s+([-\d].*)$")
TRAILING = re.compile(r"^\s*(\d[\d\s]*?)\s+(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)\s*$")          # vmstat -t


def parse(text: str, start: int | None, interval: float | None) -> pd.DataFrame | None:
    names, rows, times, dates, pms, zzz, mark, n = None, [], [], [], [], [], None, 0
    for line in text.splitlines():
        words = line.split()
        if "swpd" in words:
            names = [w for w in words if w in COLS]
            continue
        if line.lstrip().startswith("zzz"):
            m = ew.MARK.match(line)
            mark = ew.stamp(m.group(1)) if m else None
            continue
        if names is None or not words or not words[0][0].isdigit():
            continue
        m = STAMPED.match(line)
        if m:
            date, clock, pm, rest = m.groups()
        elif m := TRAILING.match(line):
            rest, date, clock = m.groups()
            pm = None
        else:
            date = clock = pm = None
            rest = line
        values = rest.split()
        if len(values) < len(names) or not all(v.lstrip("-").isdigit() for v in values[:len(names)]):
            continue
        rows.append([float(v) for v in values[:len(names)]])
        dates.append(date)
        times.append(clock)
        pms.append(pm)
        zzz.append(mark)
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=names)
    if all(times):
        if all(dates):
            df["t"] = [ew.stamp(f"{d} {c}{' ' + p if p else ''}") for d, c, p in zip(dates, times, pms)]
        elif start is not None:
            df["t"] = ew.clock_ms(times, start, pms if all(pms) else None)
    elif all(zzz):
        # the file ExaWatcher is still writing: `vmstat 5 2` after every marker. The first row of each run is the
        # average since boot, and the marker is the time of the row after it, as in the files it has closed
        run = pd.Series(zzz).ne(pd.Series(zzz).shift()).cumsum()
        nth = run.groupby(run).cumcount().to_numpy()
        df["t"] = np.array(zzz) + np.maximum(nth - 1, 0) * int((interval or 0) * 1000)
        df = df[nth > 0]
    elif start is not None and interval:                # plain `vmstat 5`: one row per interval from the start
        df["t"] = start + (np.arange(len(df)) * interval * 1000).astype("int64")
    return df.dropna(subset=["t"]).astype({"t": "int64"}) if "t" in df else None


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames = []
    for f, text in each_text(files, ctx, res):
        head = ew.header(text)
        m = re.search(r"(?:^|/)vmstat\s+(?:-\w+\s+)*([\d.]+)", head.get("collection command", ""))
        try:
            interval = float(head.get("sample interval(s)", "") or (m.group(1) if m else ""))
        except ValueError:
            interval = None
        df = parse(text, ew.start_of(f, text), interval)
        if df is None:
            res.warn(f"{f.name}: no rows with a time. Use `vmstat -t 5`, or a file with a 'Starting Time' header.")
            continue
        # without its own time stamps the first row is the average since boot
        if "# Collection Module" not in text[:4000] and len(df) > 2:
            df = df.iloc[1:]
        frames.append((ew.host_of(f, text), df))
    sizes = {}
    for host, df in ew.of_each_host(frames):
        t = df.t.to_numpy()
        cpus = int(ctx.number("cpus", 0)) or ctx.cpus.get(host, 0)
        sizes[host] = cpus
        for key, (label, unit, floor) in COLS.items():
            if key in df:
                res.add(key, label, unit, t, df[key], host=host, headline=key == "r", floor=floor)
        if "si" in df and "so" in df:
            res.add("swap", "Swap in + out", "KB/s", t, df.si + df.so, host=host, headline=bool((df.si + df.so).max() > 0), floor=50)
        if cpus and "r" in df:
            res.add("r_cpu", "Run queue per CPU", "× CPUs", t, df.r / cpus, host=host, floor=0.1)
        r = df.r if "r" in df else pd.Series(dtype=float)
        res.kpi(f"Run queue {host}".strip(), num(r.mean(), 3), f"highest {num(r.max())}" + (f", {cpus} CPUs" if cpus else ""))
        if not cpus:
            res.warn(f"The CPU count of {host or 'this host'} is not in the files, so the run queue is not judged. Set it under Options, or add an Mpstat or Iostat file.")
    res.check("r_cpu", "More runnable threads than CPUs", warn("vm.runq"), crit("vm.runq"),
              "Processes wait for a CPU. Look for a burst of sessions or parallel servers, and check instance caging.")
    res.check("b", "Processes stuck in uninterruptible wait", warn("vm.blocked"), crit("vm.blocked"),
              "The Processes page shows which processes and what they wait on. NFS and local disks are the usual reasons.")
    res.check("swap", "The host is swapping", warn("vm.swap"), crit("vm.swap"),
              "Look at the Memory page: page tables and huge pages first. Swapping on a RAC node can end in an eviction.")
    res.card("chart", "Run queue and blocked processes", "The limit is the CPU count of the host.", metrics=["r", "b"],
             refs=[{"v": c, "label": f"{c} CPUs", "metric": "r", "host": h} for h, c in sizes.items() if c])
    res.card("chart", "CPU", "", metrics=["us", "sy", "wa", "st", "gu"], pick="entity", stack=True)
    res.card("chart", "Swapping", "Kilobytes per second, not pages.", metrics=["si", "so"], pick="entity", height="h260")
    res.card("chart", "Memory", "", metrics=["free", "cache", "buff", "swpd"], pick="entity")
    res.card("chart", "Interrupts and context switches", "", metrics=["in", "cs", "bi", "bo"], height="h260")
    return res
