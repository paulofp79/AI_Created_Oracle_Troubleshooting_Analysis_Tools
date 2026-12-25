"""Cell metrics from `list metrichistory` (ExaCC, Exadata Cloud or on-premises), judged by one table of limits.

The status of a metric comes from its worst object, not from the average of all: twelve idle disks must not hide a busy one."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from .base import INFO, Context, Result, SourceFile, clock, each_text, num
from .limits import LIMITS

# [row number or cell] metric object value [unit] time       separated by tabs or spaces
LINE = re.compile(
    r"^[ \t]*(?:([^\s:]+):?[ \t]+)??([A-Z][A-Z0-9]*_[A-Z0-9_]+)[ \t]+(\S+)[ \t]+(-?[\d.,]+(?:[eE][-+]?\d+)?)[ \t]*([^\d\s][^\s]*)?[ \t]+\"?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)\S*[ \t]*$", re.M)
FACTOR = {                                                      # unit in the file -> (unit on the page, factor)
    "io/sec": ("IO/s", 1), "io requests/sec": ("IO/s", 1), "mb/sec": ("MB/s", 1), "kb/sec": ("MB/s", 1 / 1024), "gb/sec": ("MB/s", 1024), "bytes/sec": ("MB/s", 1 / 1048576),
    "us/request": ("µs", 1), "ms/request": ("µs", 1000), "us": ("µs", 1), "ms": ("µs", 1000), "us/rpc": ("µs", 1), "ms/rpc": ("µs", 1000),
    "mb": ("MB", 1), "kb": ("MB", 1 / 1024), "gb": ("MB", 1024), "tb": ("MB", 1048576), "%": ("%", 1)}
GUESS = ((re.compile(r"_TM_.*_RQ$|_TM_.*RQ"), "µs"), (re.compile(r"_UTIL|_PCT"), "%"), (re.compile(r"_RQ(_.*)?_SEC$|_RQ_.*_SEC$"), "IO/s"),
         (re.compile(r"_BY(_.*)?_SEC$|SIO_IO_.*_SEC$"), "MB/s"), (re.compile(r"_BY(_|$)"), "MB"))
DISK = re.compile(r"^(CD|FD)_\d+_(.+)$")
MEANING = {k[6:]: v for k, v in LIMITS.items() if k.startswith("cellm.")}
LOW = {k for k, v in MEANING.items() if v.crit is not None and v.warn is not None and v.crit < v.warn}
ADVICE = {
    "FC": "Look at the Flash cache content page and at large full scans, and check the flash cache mode and size.",
    "SIO": "Smart scans read from hard disk. Check whether the segments fit into flash cache and which statements scan them.",
    "CD": "Compare with the other disks of the cell. One slow disk points at the disk; all of them at the load (IORM, scans, backup).",
}
MAX_SERIES = 3000


def parse(text: str) -> pd.DataFrame:
    df = pd.DataFrame(LINE.findall(text), columns=["lead", "metric", "object", "value", "unit", "t"])
    if df.empty:
        return df
    df["value"] = pd.to_numeric(df["value"].str.replace(",", "", regex=False), errors="coerce")
    df["t"] = df["t"].str.replace(" ", "T", regex=False).to_numpy(dtype="datetime64[s]").astype("int64") * 1000
    return df.dropna(subset=["value"])


def unit_of(metric: str) -> str:
    return next((u for rx, u in GUESS if rx.search(metric)), "")


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames, strange = [], set()
    for f, text in each_text(files, ctx, res):
        df = parse(text)
        if df.empty:
            res.warn(f"{f.name}: no metric lines found. Expected: metric, object, value, time.")
            continue
        lines = sum(1 for x in text.splitlines() if x.strip())
        if len(df) < 0.9 * lines:
            res.warn(f"{f.name}: {num(lines - len(df))} of {num(lines)} lines are not metric values and were left out.")
        # the first field is a cell name (dcli) or only a row number
        df["cell"] = np.where(df["lead"].str.isdigit(), "", df["lead"].str.split(".").str[0])
        df["cell"] = np.where(df["cell"] != "", df["cell"], f.host)
        frames.append(df.drop(columns="lead"))
    if not frames:
        return res
    df = pd.concat(frames, ignore_index=True)
    units = {u: FACTOR.get(u.lower()) for u in df["unit"].unique() if u}
    strange = sorted(u for u, x in units.items() if x is None)
    df["value"] *= df["unit"].map(lambda u: units[u][1] if u and units[u] else 1.0)
    shown = df["unit"].map(lambda u: (units[u][0] if units[u] else u) if u else "")
    unit = {m: (g[g != ""].iloc[0] if (g != "").any() else unit_of(m)) for m, g in shown.groupby(df["metric"])}
    if strange:
        res.warn(f"Units shown as they are in the file: {', '.join(strange[:6])}.")
    disk = df["object"].str.extract(DISK)
    df["cell"] = np.where((df["cell"] == "") & disk[1].notna(), disk[1].fillna("").str.split(".").str[0], df["cell"])
    again = df.duplicated(["metric", "object", "cell", "t"]).sum()
    clash = again - df.duplicated(["metric", "object", "cell", "t", "value"]).sum()
    if clash > 0.05 * len(df):
        res.warn("Many lines have the same metric, object and time but another value: the file mixes several cells without naming them. Collect with dcli, so that every line starts with the cell.")
    df = df.sort_values("t", kind="stable")

    rows = []
    made = 0
    rated = lambda m: m in MEANING  # noqa: E731
    keys = sorted(df.groupby(["metric", "cell", "object"], sort=False), key=lambda kv: (not rated(kv[0][0]), kv[0]))
    for (metric, cell, obj), g in keys:
        v = g["value"].to_numpy()
        k = int(np.argmax(v))
        rows.append([metric, cell, obj, unit[metric], len(v), float(v.mean()), float(np.percentile(v, 95)), float(v[k]), int(g["t"].iloc[k])])
        if made < MAX_SERIES:
            made += 1
            res.add(metric, metric, unit[metric], g["t"], v, obj, cell, headline=metric in ("SIO_IO_RD_HD_SEC", "CD_IO_TM_R_LG_RQ") and made <= 6, floor=1)
    if len(rows) > MAX_SERIES:
        res.warn(f"Only {num(MAX_SERIES)} of {num(len(rows))} metric and object pairs can be drawn; metrics with a limit come first. The table holds all of them.")

    # ---- one status per metric, from its worst object
    status = []
    for metric, lim in MEANING.items():
        low = metric in LOW
        base = metric.removesuffix(".hd")
        chosen = [s for s in res.of(base) if _applies(metric, s.entity)]
        if not chosen:
            continue
        if low:
            # low is bad only while smart scans read from hard disk at the same time; an idle system is not a problem
            busy = [s for s in res.of("SIO_IO_RD_HD_SEC")]
            judged = [x for x in (_while_scanning(s, busy) for s in chosen) if x is not None]
            level, worst = "ok", min(chosen, key=lambda s: float(np.percentile(s.v, 5)))
            if judged:
                worst = min(judged, key=lambda s: float(np.nanmedian(s.v)))
                mid = float(np.nanmedian(worst.v))
                level = "critical" if mid <= lim.crit else "warning" if mid <= lim.warn else "ok"
                if level != "ok":
                    level = "warning" if level == "critical" else INFO          # a sign of poor offload, not a fault of the cell
                    res.finding(level, f"{base} is low while smart scans read from hard disk",
                                f"{worst.host or worst.entity}: {num(mid)} {lim.unit.split(' (')[0]} is the usual value then (limit {num(lim.warn)}). {lim.why}", "Storage indexes and flash cache help little for these scans. " + ADVICE["SIO"], "", " ".join(x for x in (worst.host, worst.entity) if x), base)
        else:
            few = min(len(s.t) for s in chosen)
            res.check(base, f"{base} is high", lim.warn, lim.crit, f"{lim.why} {ADVICE.get(base.split('_')[0], '')}", min_samples=3 if few >= 10 else 1, series=chosen, together=True)
            worst = max(chosen, key=lambda s: float(np.percentile(s.v, 95)))
            p95, top = float(np.percentile(worst.v, 95)), max(float(np.max(s.v)) for s in chosen)
            level = "critical" if p95 >= (lim.crit or np.inf) else "warning" if p95 >= lim.warn else "info" if top >= (lim.crit or lim.warn) else "ok"
        v = worst.v[~np.isnan(worst.v)]
        k = int(np.nanargmin(worst.v) if low else np.nanargmax(worst.v))
        everyone = np.concatenate([s.v for s in chosen])
        status.append([level, lim.metric, " ".join(x for x in (worst.host, worst.entity) if x), float(np.percentile(v, 5 if low else 95)), float(worst.v[k]), int(worst.t[k]), float(np.nanmean(everyone)), lim.unit.split(" (")[0],
                       lim.warn, lim.crit, lim.why])
    rank = {"critical": 0, "warning": 1, "info": 2, "ok": 3}
    status.sort(key=lambda r: rank[r[0]])
    n = {x: sum(1 for r in status if r[0] == x) for x in rank}
    if status:
        res.kpi("Metrics past a limit", num(n["critical"] + n["warning"]), f"{n['critical']} critical, {n['warning']} warning, of {len(status)} judged", "critical" if n["critical"] else "")
        res.table("status", "Against the limits", [("severity", "Status", "sev"), ("metric", "Metric"), ("where", "Worst"), ("p95", "95th pct. there", "num"), ("peak", "Peak there", "num"), ("at", "At", "time"), ("avg", "Average of all", "num"),
                  ("unit", "Unit"), ("warn", "Warning at", "num"), ("crit", "Critical at", "num"), ("why", "Meaning", "wrap")], status,
                  "The status is that of the worst cell or disk. 'Info' means short peaks only. For metrics where low is bad, the 5th percentile and the lowest value are shown.", fixed=True)
    else:
        res.warn("None of the metrics in this file has a limit. They can still be drawn.")
    res.kpi("Values", num(len(df)), f"{df['metric'].nunique()} metrics, {df['object'].nunique()} objects")
    res.kpi("Period", clock(int(df['t'].min())), f"to {clock(int(df['t'].max()))}")
    names = list(dict.fromkeys(s.metric for s in res.series))
    names.sort(key=lambda m: next((rank[r[0]] for r in status if r[1].split(",")[0] == m), 4))
    refs = [{"v": lim.warn, "label": "warning", "metric": m} for m, lim in MEANING.items() if m in LIMITS_ONE]
    res.card("chart", "Metric over time", "Metrics past a limit come first in the list.", metrics=names, refs=refs, height="h380")
    res.card("heat", "Every object", "The highest first. Click a row to see it as a line.", metrics=names)
    res.table("all", "All metrics", [("metric", "Metric"), ("host", "Cell"), ("object", "Object"), ("unit", "Unit"), ("n", "Values", "int"), ("avg", "Average", "num"), ("p95", "95th pct.", "num"), ("max", "Highest", "num"), ("at", "At", "time")],
              rows, "Type a part of a metric name to filter.", fixed=True)
    return res


LIMITS_ONE = {m for m in MEANING if m not in LOW and not m.startswith("CD_")}


def _applies(metric: str, obj: str) -> bool:
    """Limits for hard disks do not fit flash disks and the other way round."""
    if not metric.startswith("CD_"):
        return True
    flash = obj.startswith("FD_")
    if metric.startswith("CD_IO_TM"):
        return flash != metric.endswith(".hd") if DISK.match(obj) else not metric.endswith(".hd")
    return not flash


def _while_scanning(s, busy):
    """The values of `s` at the times when the same cell read smart scan data from hard disk, or None."""
    mine = [b for b in busy if b.host == s.host and (b.entity == s.entity or b.host)] or [b for b in busy if b.entity == s.entity]
    if not mine:
        return None
    b = mine[0]
    at = b.t[b.v >= MEANING["SIO_IO_RD_HD_SEC"].warn]
    keep = np.isin(s.t, at)
    if keep.sum() < 3:
        return None
    from dataclasses import replace
    return replace(s, t=s.t[keep], v=s.v[keep])
