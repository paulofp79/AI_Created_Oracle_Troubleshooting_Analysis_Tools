"""IBCardInfo: RDMA objects per adapter. A number that only grows is a leak or a connection storm."""
from __future__ import annotations

import re

import numpy as np

from ..parsers import exawatcher as ew
from .base import WARNING, Context, Result, SourceFile, clock, each_text, num

LINE = re.compile(r"^\d+:\s+(\S+?):((?:\s+\w+ \d+)+)\s*$", re.M)
LABELS = {"qp": "Queue pairs", "cq": "Completion queues", "pd": "Protection domains", "cm_id": "Connections", "mr": "Memory regions", "ctx": "User contexts", "srq": "Shared receive queues"}


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    got: dict[tuple[str, str, str], dict[int, int]] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            for dev, rest in LINE.findall(block):
                for k, v in re.findall(r"(\w+) (\d+)", rest):
                    got.setdefault((host, dev, k), {})[t] = int(v)
    if not got:
        res.warn("No RDMA resources found.")
        return res
    rows = []
    for k in [*LABELS, *sorted({x[2] for x in got} - set(LABELS))]:
        for (host, dev, key), s in got.items():
            if key != k:
                continue
            t = sorted(s)
            v = np.array([s[x] for x in t], dtype=float)
            res.add(k, LABELS.get(k, k), "", t, v, dev, host, headline=k == "qp", floor=max(20, float(v.mean()) * 0.1))
            i = int(v.argmax())
            rows.append([host, dev, LABELS.get(k, k), v[0], v[-1], v.min(), v.max(), t[i]])
            # doubled, still near its top at the end, and rising in most thirds of the capture
            if len(v) >= 9 and v[0] > 0:
                a, b, c = (float(np.median(x)) for x in np.array_split(v, 3))
                if c > 2 * a and a < b < c and c - a > 200:
                    res.finding(WARNING, f"{LABELS.get(k, k)} keep growing", f"{dev}: from {num(a)} to {num(c)} over the capture, highest {num(float(v.max()))} at {clock(t[i])}.", "Compare with the number of sessions. If sessions did not grow, a process does not release them.", host, dev, k, t=t[0])
    qp = max(res.of("qp") or res.series, key=lambda s: float(np.nanmax(s.v)))
    k = int(np.nanargmax(qp.v))
    res.kpi(f"Highest {qp.label.lower()}", num(float(qp.v[k])), f"{qp.entity}, {clock(int(qp.t[k]))}")
    res.card("chart", "RDMA resources", "", metrics=[k for k in dict.fromkeys(s.metric for s in res.series)])
    res.table("resources", "Range of every resource", [("host", "Host"), ("dev", "Adapter"), ("what", "Resource"), ("first", "First", "int"), ("last", "Last", "int"), ("min", "Lowest", "int"), ("max", "Highest", "int"), ("t", "Highest at", "time")], rows, fixed=True)
    return res
