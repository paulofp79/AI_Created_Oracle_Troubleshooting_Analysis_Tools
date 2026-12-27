"""CPUManager_*.json of an Autonomous Database: CPU split, one line per node."""
from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

import numpy as np
import pandas as pd

from .base import Context, Result, SourceFile, clock, each_text, num
from .limits import crit, warn

PARTS = [("usr", "User"), ("sys", "System"), ("wio", "I/O wait"), ("irq", "Interrupts"), ("softirq", "Soft interrupts"), ("steal", "Steal"), ("nice", "Nice")]
DATES = re.compile(r"\d{4}[-_]?\d\d[-_]?\d\d(?:[-_T ]?\d\d[-_:]?\d\d(?:[-_:]?\d\d)?)?|\d{9,}")


def loads(text: str) -> Any:
    """These files write .5 and -.5, which JSON does not allow."""
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(re.sub(r"(?<![\d.])(-?)\.(?=\d)", r"\g<1>0.", text))


def node_of(f: SourceFile, doc: dict[str, Any]) -> str:
    """The node from the content, the file name, its folder or its archive, whichever names one."""
    for k in ("hostName", "hostname", "host", "nodeName", "node", "instance"):
        if isinstance(doc.get(k), (str, int)) and str(doc[k]):
            return str(doc[k]).split(".")[0]
    path = PurePosixPath(f.name)
    for part in (path.stem, path.parent.name, PurePosixPath(str(f.meta.get("archive") or "")).stem):
        left = re.sub(r"[-_. ]{2,}", "_", DATES.sub("", re.sub("cpumanager", "", part, flags=re.I))).strip("-_. ")
        if left and not left.isdigit():
            return left
    return f.host


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames: list[tuple[str, str, pd.DataFrame]] = []
    for f, text in each_text(files, ctx, res):
        try:
            doc = loads(text)
        except ValueError as exc:
            res.warn(f"{f.name}: not valid JSON ({exc}).")
            continue
        for d in doc if isinstance(doc, list) else [doc]:
            names, values = (d.get("statNames"), d.get("values")) if isinstance(d, dict) else (None, None)
            if not isinstance(names, list) or not isinstance(values, list):
                res.warn(f"{f.name}: no statNames and values in it.")
                continue
            rows = [v for v in values if isinstance(v, list) and len(v) == len(names)]
            if len(rows) < len(values):
                res.warn(f"{f.name}: {num(len(values) - len(rows))} samples with missing fields were left out.")
            df = pd.DataFrame(rows, columns=[str(n).lstrip("%").lower() for n in names])
            if "timestamp" not in df or df.empty:
                res.warn(f"{f.name}: no timestamps.")
                continue
            df = df.apply(pd.to_numeric, errors="coerce").dropna(subset=["timestamp"])      # a missing value stays missing, it is not 0
            df["t"] = np.where(df["timestamp"] >= 1e12, df["timestamp"], df["timestamp"] * 1000).astype("int64")
            frames.append((node_of(f, d), f.name, df.drop(columns="timestamp")))
    if not frames:
        return res
    res.warn("The times in these files are UTC. Use 'Clock shift' under Options to line them up with logs in local time.")

    # two files with the same minutes but other values come from two nodes, even when nothing names them
    nodes: dict[str, list[pd.DataFrame]] = {}
    first: dict[str, tuple[str, pd.DataFrame]] = {}
    for node, name, df in frames:
        old = first.get(node)
        if old is not None and "idle" in df and "idle" in old[1]:
            both = old[1].merge(df, on="t", suffixes=("", "_2"))
            if len(both) >= 3 and (both["idle"] - both["idle_2"]).abs().gt(0.01).mean() > 0.2:
                node = PurePosixPath(name).stem
                res.warn(f"{name}: same times as {old[0]} but other values, so it is shown as a node of its own.")
        first.setdefault(node, (name, df))
        nodes.setdefault(node, []).append(df)
    for node in sorted(nodes):
        df = pd.concat(nodes[node]).sort_values("t", kind="stable").drop_duplicates("t", keep="last")
        t = df["t"].to_numpy()
        if "idle" in df:
            busy = 100 - df["idle"] - (df["wio"].fillna(0) if "wio" in df else 0)
        else:
            busy = df[[c for c in ("usr", "sys", "nice", "irq", "softirq", "steal") if c in df]].sum(axis=1, min_count=1)
        s = res.add("busy", "Host CPU busy", "%", t, busy.clip(0, 100), host=node, headline=True, floor=3)
        for key, label in PARTS:
            if key in df and df[key].max() > 0:
                res.add(key, label, "%", t, df[key], host=node, floor=1)
        if s is not None:
            k = int(np.nanargmax(s.v))
            res.kpi(f"CPU busy {node}".strip(), f"{num(float(np.nanmean(s.v)), 3)}%", f"95th percentile {num(float(np.nanpercentile(s.v, 95)), 3)}%, highest {num(float(s.v[k]), 3)}% at {clock(int(s.t[k]))}")
    res.check("busy", "Host CPU is saturated", warn("cpu.busy"), crit("cpu.busy"), "Find the statements behind it in AWR or ASH for the same minutes, and check the ECPU or OCPU limit and auto scaling of the database.")
    res.check("steal", "CPU stolen by the hypervisor", warn("cpu.steal"), crit("cpu.steal"), "Other virtual machines on the same server used the physical CPUs.")
    res.check("wio", "CPUs idle while waiting for I/O", warn("cpu.iowait"), crit("cpu.iowait"), "This is local or NFS I/O, not cell I/O.")
    res.card("chart", "CPU busy", "One line per node: everything except idle and I/O wait.", metrics=["busy"], zero=True)
    res.card("chart", "CPU split", "Everything that is not drawn was idle.", metrics=[k for k, _ in PARTS], pick="entity", stack=True)
    rows = []
    for node in sorted(nodes):
        have = {s.metric: s for s in res.series if s.host == node}
        rows.append([node or "(no name)", len(have["busy"].t) if "busy" in have else 0, *(float(np.nanmean(have[m].v)) if m in have else 0.0 for m in ("busy", "usr", "sys", "wio", "steal")),
                     float(np.nanpercentile(have["busy"].v, 95)) if "busy" in have else None, float(np.nanmax(have["busy"].v)) if "busy" in have else None])
    res.table("nodes", "Nodes", [("host", "Node"), ("n", "Samples", "int"), ("busy", "Busy", "pct"), ("usr", "User", "pct"), ("sys", "System", "pct"), ("wio", "I/O wait", "pct"), ("steal", "Steal", "pct"), ("p95", "95th pct. busy", "pct"), ("max", "Highest busy", "pct")], rows)
    return res
