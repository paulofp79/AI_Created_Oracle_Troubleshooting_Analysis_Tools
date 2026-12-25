"""What fills the flash cache: the CSV of scripts/extract_flashcache.sh, or an export of the view fc_by_object."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..parsers import table
from .base import INFO, WARNING, Context, Result, SourceFile, clock, each_text, num
from .limits import warn

MB = 1048576
SUMS = ["cached_mb", "keep_mb", "write_mb", "columnar_mb", "hits", "misses"]
RAW = {"cached_bytes": "cached_mb", "cached_keep_bytes": "keep_mb", "cached_write_bytes": "write_mb", "columnar_cache_bytes": "columnar_mb"}


def ratio(hits: float, misses: float) -> float | None:
    return 100 * hits / (hits + misses) if hits + misses > 0 else None


def _col(df: pd.DataFrame, *names: str) -> pd.Series:
    """The first of these columns that exists, as text."""
    for n in names:
        if n in df:
            return df[n].astype("str").str.strip()
    return pd.Series("", index=df.index)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    frames = []
    for f, text in each_text(files, ctx, res):
        got = table.read(text)
        if got is None:
            res.warn(f"{f.name}: not a table.")
            continue
        df, lost = got
        df.columns = [c.lower().replace(" ", "_") for c in df.columns]
        if lost:
            res.warn(f"{f.name}: {num(lost)} lines with another number of fields were left out.")

        def values(name: str) -> np.ndarray:
            return pd.to_numeric(df[name], errors="coerce").fillna(0).to_numpy("float64") if name in df else np.zeros(len(df))
        out = pd.DataFrame(index=df.index)
        out["db"] = _col(df, "database_name", "db_name").replace("", "(no name)")
        out["cell"] = _col(df, "cell_name")
        if "cached_bytes" in df:
            for src, dst in RAW.items():
                out[dst] = values(src) / MB
            out["hits"], out["misses"] = values("hit_count"), values("miss_count")
            out["object"] = "(obj#" + _col(df, "object_id").replace("", "?") + ")"
            out["owner"], out["type"], out["ts"] = "", "", "ts#" + _col(df, "tablespace_id")
        elif "cached_mb" in df or "tot_mb" in df:
            for name in SUMS:
                out[name] = values("tot_mb" if name == "cached_mb" and name not in df else name)
            out["object"], out["owner"], out["type"], out["ts"] = _col(df, "object_name").replace("", "(no name)"), _col(df, "owner"), _col(df, "object_type"), _col(df, "tablespace_name")
        else:
            res.warn(f"{f.name}: neither cached_bytes nor cached_mb is a column of it.")
            continue
        when = table.times("run_ts", df["run_ts"], "") if "run_ts" in df else None
        out["t"] = when[0] if when is not None else np.nan
        frames.append(out)
    if not frames:
        return res
    df = pd.concat(frames, ignore_index=True)
    runs = np.sort(df["t"].dropna().unique())
    now = df[df["t"] == runs[-1]] if len(runs) else df
    if len(runs) > 1:
        res.warn(f"{len(runs)} collections were found. Tables and tiles show the last one, {clock(runs[-1])}.")
        by = df.groupby(["t", "db"])[SUMS].sum()
        for name, g in by.groupby(level="db"):
            res.add("cached", "Cached data", "MB", g.index.get_level_values("t").to_numpy("int64"), g["cached_mb"], name, floor=100)
        whole = df.groupby("t")[SUMS].sum()
        t = whole.index.to_numpy("int64")
        res.add("cached_all", "Cached data, all databases", "MB", t, whole["cached_mb"], headline=True, floor=100)
        # hit counts add up while an object stays cached, so the ratio of a period comes from their increase
        dh, dm = np.diff(whole["hits"]), np.diff(whole["misses"])
        with np.errstate(divide="ignore", invalid="ignore"):
            res.add("ratio", "Hit ratio since the collection before", "%", t[1:], np.where((dh >= 0) & (dm >= 0) & (dh + dm > 0), 100 * dh / (dh + dm), np.nan), floor=2)

    cold_mb = ctx.number("cold_mb", 50)
    obj = now.groupby(["db", "owner", "object", "type", "ts"], sort=False).agg({**{c: "sum" for c in SUMS}, "cell": lambda c: c[c != ""].nunique()}).reset_index()
    obj["ratio"] = [ratio(h, m) for h, m in zip(obj["hits"], obj["misses"])]
    cold = obj[(obj["cached_mb"] > cold_mb) & (obj["ratio"].astype("float64") < warn("fc.cold"))].sort_values("cached_mb", ascending=False)
    if len(cold):
        worst = cold.iloc[0]
        res.finding(INFO if cold["cached_mb"].sum() < 0.1 * obj["cached_mb"].sum() else WARNING, "Large objects in flash cache that are rarely read from it",
                    f"{num(len(cold))} objects above {num(cold_mb)} MB have a hit ratio below {num(warn('fc.cold'))}%. Together they take {num(cold['cached_mb'].sum())} MB. Largest: {worst['db']} {worst['owner']}{'.' if worst['owner'] else ''}{worst['object']}, {num(worst['cached_mb'])} MB, {num(worst['ratio'], 3)}% hits.",
                    "Look at how the object is read. CELL_FLASH_CACHE NONE keeps it out of the cache; test it first.", entity=str(worst["object"]), t=int(runs[-1]) if len(runs) else None)
    cells = now[now["cell"] != ""].groupby("cell")["cached_mb"].sum().sort_values(ascending=False)
    if len(cells) > 1:
        mean = cells.mean()
        off = (100 * (cells - mean) / mean).round(1)
        far = off[off.abs() >= warn("fc.skew")]
        if len(far):
            k = far.abs().idxmax()
            res.finding(WARNING, "Cells do not cache the same amount", f"{k} holds {num(cells[k])} MB, {num(abs(off[k]), 3)}% {'more' if off[k] > 0 else 'less'} than the average of {len(cells)} cells ({num(mean)} MB).",
                        "Check that the cell has all its flash disks, that flash cache has the same size everywhere, and whether the cell was restarted a short time ago.", k, t=int(runs[-1]) if len(runs) else None)
    total, hits, misses = obj["cached_mb"].sum(), obj["hits"].sum(), obj["misses"].sum()
    r = ratio(hits, misses)
    res.kpi("Cached", f"{num(total / 1024, 3)} GB" if total >= 1024 else f"{num(total, 3)} MB", f"{num(len(obj))} objects of {obj['db'].nunique()} databases")
    res.kpi("Hit ratio", "n/a" if r is None else f"{num(r, 3)}%", "all hits against all reads")
    res.kpi("Kept", f"{num(obj['keep_mb'].sum(), 3)} MB", "CELL_FLASH_CACHE KEEP")
    res.kpi("Cold objects", num(len(cold)), f"above {num(cold_mb)} MB, below {num(warn('fc.cold'))}% hits")
    if len(runs) > 1:
        res.card("chart", "Cached data over time", "", metrics=["cached", "ratio"])

    def bars(key: str) -> list[list]:
        g = obj.groupby(key)["cached_mb"].sum().sort_values(ascending=False)
        return [[str(k) or "(unknown)", float(v)] for k, v in g.head(12).items()]
    res.card("bars", "By database", "Cached MB.", rows=bars("db"), unit="MB")
    if (obj["type"] != "").any():
        res.card("bars", "By object type", "Cached MB.", rows=bars("type"), unit="MB")
    if len(cells) > 1:
        res.card("bars", "By cell", f"Average {num(cells.mean())} MB.", rows=[[f"{k} ({off[k]:+.0f}%)", float(v)] for k, v in cells.items()], unit="MB")
    marks = np.where(obj.index.isin(cold.index), "cold", np.where(obj["ratio"].astype("float64") >= 90, "hot", ""))
    res.table("objects", "Objects", [("db", "Database"), ("owner", "Owner"), ("object", "Object"), ("type", "Type"), ("ts", "Tablespace"), ("mb", "Cached MB", "num"), ("keep", "Kept MB", "num"), ("write", "Dirty MB", "num"), ("col", "Columnar MB", "num"),
              ("hits", "Hits", "int"), ("misses", "Misses", "int"), ("ratio", "Hit ratio", "pct"), ("cells", "Cells", "int"), ("mark", "")],
              [[x.db, x.owner, x.object, x.type, x.ts, x.cached_mb, x.keep_mb, x.write_mb, x.columnar_mb, x.hits, x.misses, None if x.ratio is None or np.isnan(x.ratio) else float(x.ratio), x.cell, m]
               for x, m in sorted(zip(obj.itertuples(), marks), key=lambda p: -p[0].cached_mb)], "Largest first. 'cold' objects take room and are rarely read from the cache.", limit=50)
    return res
