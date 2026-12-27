"""EdvStat: Exascale volumes: throughput, and which tier served the reads and writes."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import INFO, WARNING, Context, Result, SourceFile, clock, each_text, num

BLOCK = re.compile(r"^(\d\d/\d\d/\d{4} \d\d:\d\d:\d\d(?: [AP]M)?)\s*$", re.M)
COUNT = re.compile(r"(-?[\d.]+)%?\)?")
TIERS = (("RDMA", 4), ("XRMEMCache", 5), ("FlashCache", 5), ("Disk", 5))


def _values(text: str) -> list[float]:
    return [float(x) for x in COUNT.findall(text.replace("(", " "))]


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    rows: dict[tuple[str, str], dict[int, list[float]]] = {}
    cpu: dict[str, dict[int, list[float]]] = {}
    nodata: dict[str, list[int]] = {}
    samples: dict[str, set[int]] = {}
    guessed = False
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        m = re.search(r"-t (\d+)", ew.header(text).get("collection command", ""))
        step = (int(m.group(1)) if m else 60) * 1000
        start = ew.start_of(f, text)
        parts = BLOCK.split(text)
        for i, (when, body) in enumerate(zip(parts[1::2], parts[2::2])):
            t = ew.stamp(when)
            if t is None or t < 86_400_000 * 365:       # the cell gave no data, so edvstat prints the year 1969
                if start is None:
                    continue
                t, guessed = start + i * step, True
            samples.setdefault(host, set()).add(t)
            if "returned NULL data" in parts[2 * i]:
                nodata.setdefault(host, []).append(t)
            lines = body.split("\n")
            for j, line in enumerate(lines):
                if line.startswith("avg-cpu") and j + 1 < len(lines):
                    v = _values(lines[j + 1])
                    if len(v) == 6:
                        cpu.setdefault(host, {})[t] = v
                elif line.count("|") == 5 and not line.lstrip().startswith(("|", "Kernel_device")):
                    cells = line.split("|")
                    words = cells[0].split()
                    if len(words) == 2:
                        rows.setdefault((host, words[0]), {})[t] = _values(words[1]) + [x for c in cells[1:] for x in _values(c)]
    if not samples:
        res.warn("No edvstat samples found.")
        return res
    if guessed:
        res.warn("edvstat printed no usable time (12/31/1969). Times were set from the start of the file and the sample interval.")
    for host, ts in samples.items():
        bad = nodata.get(host, [])
        # without data every number is 0; drawing that would look like an idle system
        skip = set(bad)
        if bad:
            res.finding(INFO if len(bad) == len(ts) else WARNING, "The cells gave no data to edvstat", f"{num(len(bad))} of {num(len(ts))} samples say 'cellsrvstat returned NULL data'. Their zeros are not drawn.",
                        "Normal where no Exascale volume is in use. Otherwise run edvstat by hand as root and check the connection to the cells.", host, t=min(bad))
        for (h, dev), s in rows.items():
            if h != host:
                continue
            t = [x for x in sorted(s) if x not in skip]
            v = {x: s[x] for x in t}
            name = "all volumes" if dev == "Total" else dev

            def put(metric: str, label: str, unit: str, i: int, entity: str = name, headline: bool = False, floor: float = 1) -> None:
                res.add(metric, label, unit, t, [v[x][i] if len(v[x]) > i else np.nan for x in t], entity, host, headline, floor)
            put("iops", "Requests", "/s", 0, headline=dev == "Total", floor=20)
            put("read", "Read", "MB/s", 1, headline=dev == "Total", floor=5)
            put("write", "Written", "MB/s", 2, headline=dev == "Total", floor=5)
            if dev == "Total":
                at = 5
                for tier, n in TIERS:
                    put("tier", "Reads served by", "MB/s", at, tier, floor=5)
                    at += n
                put("hit", "RDMA hit rate", "%", 7, floor=5)
        c = cpu.get(host, {})
        t = sorted(c)
        for label, i in (("user", 0), ("system", 2), ("I/O wait", 3), ("steal", 4)):
            res.add("cpu", "Host CPU", "%", t, [c[x][i] for x in t], label, host, floor=5)
    total = [s for s in res.of("read") if s.entity == "all volumes"]
    for s in total:
        k = int(np.nanargmax(s.v))
        res.kpi(f"Highest read rate {s.host}".strip(), f"{num(float(s.v[k]))} MB/s", clock(int(s.t[k])))
    if res.of("iops"):
        res.card("chart", "Volumes", "", metrics=["read", "write", "iops"])
        res.card("chart", "Where reads were served", "", metrics=["tier", "hit"], pick="host", stack=True, height="h260")
    res.card("chart", "Host CPU", "As edvstat saw it.", metrics=["cpu"], pick="host", stack=True, height="h260")
    return res
