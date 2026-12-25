"""Acfs: space, state and settings of ACFS file systems."""
from __future__ import annotations

import re

from ..parsers import exawatcher as ew
from .base import CRITICAL, WARNING, Context, Result, SourceFile, each_text, num
from .limits import crit, warn
from .changes import Tracker

FS = re.compile(r"^(/\S*)\s*$", re.M)
WATCH = ("flags", "number of nodes", "state", "ADVM redundancy", "number of snapshots", "replication status", "compression status", "on-disk version", "total size", "mount time")


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    used: dict[tuple[str, str], list[tuple[int, float, float]]] = {}
    track = Tracker()
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            m = re.search(r"=+ acfsutil info fs =+\n(.*?)(?=\n=====|\Z)", block, re.S)
            body = m.group(1) if m else block
            parts = FS.split(body)
            for mount, info in zip(parts[1::2], parts[2::2]):
                fields: dict[str, str] = {}
                for k, v in re.findall(r"^\s+([\w ,.\-]+?):\s+(.*?)\s*$", info, re.M):
                    fields.setdefault(k.strip(), v)
                size, free = (re.match(r"\d+", fields.get(k, "")) for k in ("total size", "total free"))
                if size and free:
                    used.setdefault((host, mount), []).append((t, float(size.group()), float(free.group())))
                for k in WATCH:
                    if k in fields:
                        track.see(host, mount, k, re.sub(r"\s+", " ", fields[k]), t)
    if not used:
        res.warn("No ACFS file system found.")
        return res
    for (host, mount), rows in used.items():
        t = [r[0] for r in rows]
        res.add("used", "Space used", "%", t, [100 * (1 - free / size) for _, size, free in rows], mount, host, headline=True, floor=0.5)
        res.add("free", "Free space", "GiB", t, [free / 1024 ** 3 for _, _, free in rows], mount, host, floor=1)
    res.check("used", "An ACFS file system is almost full", warn("acfs.used"), crit("acfs.used"), "Remove old files or snapshots, or resize with acfsutil size.", min_samples=1)
    for host, mount, key, values in track.changed():
        if key in ("total size", "number of snapshots"):
            continue
        a, b, t = values[-2][0], values[-1][0], values[-1][1]
        bad = key in ("flags", "state") and "Available" not in b
        res.finding(CRITICAL if bad else WARNING, "An ACFS file system changed", f"{mount}: {key} went from '{a}' to '{b}'.", "Check the clusterware alert log for the same time." if key in ("mount time", "number of nodes", "flags", "state") else "", host, mount, t=t)
    full = max(res.of("used"), key=lambda s: float(s.v[-1]))
    res.kpi("File systems", num(len(used)), "")
    res.kpi("Fullest", f"{num(float(full.v[-1]), 3)}%", full.entity)
    res.card("chart", "Space", "", metrics=["used", "free"])
    track.table(res, "File systems", "Mount")
    return res
