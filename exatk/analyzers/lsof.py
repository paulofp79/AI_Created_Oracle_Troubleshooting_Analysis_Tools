"""Lsof: open descriptors per process, growth, and deleted files that still use space."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import WARNING, Context, Result, SourceFile, each_text, num

DB = re.compile(r"^oracle_\d+_")


def group(cmd: str) -> str:
    # lsof cuts the command to 15 characters, so the instance name is seldom complete
    return "database foreground" if DB.match(cmd) else ew.program(cmd)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    counts: dict[tuple[str, str, str], dict[int, int]] = {}
    pids: dict[tuple[str, str, str], dict[int, int]] = {}
    deleted: dict[tuple[str, str, str], list] = {}
    times: dict[str, set[int]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            by: dict[str, int] = {}
            types: dict[str, int] = {}
            per: dict[tuple[str, str], int] = {}
            names: dict[str, str] = {}
            for line in block.split("\n"):
                w = line.split(None, 9)
                if len(w) < 8 or not w[1].isdigit():
                    continue
                off = 1 if w[2].isdigit() else 0                   # the PPID column is optional
                cmd = names.get(w[0]) or names.setdefault(w[0], group(w[0]))
                kind = w[4 + off]
                by[cmd] = by.get(cmd, 0) + 1
                types[kind] = types.get(kind, 0) + 1
                key = (w[1], w[0])
                per[key] = per.get(key, 0) + 1
                if line.rstrip().endswith("(deleted)") and kind == "REG":
                    m = re.search(r"\s(\d+)\s+\d+\s+\d+\s+(/.*) \(deleted\)$", line.rstrip())
                    if m:
                        d = deleted.setdefault((host, w[1], m.group(2)), [w[0], 0, t, t])
                        d[1], d[3] = max(d[1], int(m.group(1))), t
            if not by:
                continue
            times.setdefault(host, set()).add(t)
            for k, n in by.items():
                counts.setdefault((host, "program", k), {})[t] = n
            for k, n in types.items():
                counts.setdefault((host, "type", k), {})[t] = n
            for (pid, cmd), n in per.items():
                pids.setdefault((host, pid, cmd), {})[t] = n
    if not times:
        res.warn("No lsof output found.")
        return res
    for host, ts in times.items():
        at = np.array(sorted(ts))
        for key, label, top in (("program", "Open files by program", 30), ("type", "Open files by type", 12)):
            for _, k, s in sorted(((max(s.values()), k, s) for (h, kk, k), s in counts.items() if h == host and kk == key), key=lambda x: -x[0])[:top]:
                res.add(key, label, "files", at, [s.get(int(t), 0) for t in at], k, host, floor=50)
        total = [sum(s.get(int(t), 0) for (h, kk, _), s in counts.items() if h == host and kk == "type") for t in at]
        res.add("total", "Open files", "files", at, total, host=host, headline=True, floor=500)
        res.kpi(f"Open files {host}".strip(), num(float(np.median(total))), f"highest {num(max(total))}")
        grown = []
        for (h, pid, cmd), s in pids.items():
            if h == host and len(s) >= 4:
                v = np.array([s[k] for k in sorted(s)])
                # a leak: grows in most samples, and ends far above where it began
                if v[-1] - v[0] > 500 and v[-1] > 2 * v[0] and (np.diff(v) >= 0).mean() > 0.8:
                    grown.append((int(v[-1] - v[0]), pid, cmd, int(v[0]), int(v[-1]), min(s), max(s)))
        for d, pid, cmd, a, b, t0, _ in sorted(grown, reverse=True)[:3]:
            res.finding(WARNING, "A process keeps opening files", f"{cmd} (PID {pid}) went from {num(a)} to {num(b)} open files and almost never closed any.", "A descriptor leak. It ends with 'Too many open files' at the limit of the process.", host, group(cmd), "program", t=t0)
        big = sorted(((x[1], pid, path, x[0], x[2]) for (h, pid, path), x in deleted.items() if h == host and x[1] > 1024 ** 3), reverse=True)
        inodes = {path: size for size, _, path, _, _ in big}
        if sum(inodes.values()) > 5 * 1024 ** 3:
            res.finding(WARNING, "Deleted files still use space", f"{len(inodes)} deleted file(s) of 1 GiB or more are still open, {num(sum(inodes.values()) / 1024 ** 3, 3)} GiB together. The largest is {big[0][2]}, held by {big[0][3]} (PID {big[0][1]}).",
                        "The space comes back when the process closes the file or ends.", host, t=big[0][4])
    res.card("chart", "Open files", "", metrics=["program", "type"])
    rows = [[h, pid, cmd, max(s.values()), s[min(s)], s[max(s)], len(s)] for (h, pid, cmd), s in pids.items()]
    rows.sort(key=lambda r: -r[3])
    res.table("processes", "Processes with most open files", [("host", "Host"), ("pid", "PID"), ("cmd", "Command", "code"), ("max", "Most", "int"), ("first", "First seen with", "int"), ("last", "Last seen with", "int"), ("n", "Samples", "int")], rows[:1000], fixed=True)
    gone = sorted(([h, x[0], pid, path, x[1], x[2], x[3]] for (h, pid, path), x in deleted.items()), key=lambda r: -r[4])
    if gone:
        res.table("deleted", "Deleted files still open", [("host", "Host"), ("cmd", "Command", "code"), ("pid", "PID"), ("path", "File", "code"), ("size", "Size", "bytes"), ("first", "First", "time"), ("last", "Last", "time")], gone[:1000], fixed=True)
    return res
