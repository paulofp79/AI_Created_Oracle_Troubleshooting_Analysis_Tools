"""Any CSV as a chart: dates on the axis, one line per column or per value of a group column."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

import numpy as np
import pandas as pd

from ..parsers import table
from .base import Context, Result, SourceFile, each_text, num

KEY = re.compile(r"(?:^|_)(?:inst(?:ance)?|node|thread|dbid|id|number|num|no)#?$|#$|_id$", re.I)
MAX_GROUPS, MAX_ROWS, MAX_SERIES = 60, 100_000, 400


def _wanted(ctx: Context, key: str, columns: list[str]) -> list[str]:
    low = {c.lower(): c for c in columns}
    return [low[x.strip().lower()] for x in str(ctx.params.get(key) or "").split(",") if x.strip().lower() in low]


def _group(df: pd.DataFrame, t: np.ndarray, texts: list[str], keys: list[str]) -> list[str]:
    """The fewest columns that make every time unique: the lines of the chart."""
    if not pd.Series(t).duplicated().any():
        return []
    pool = [c for c in [*texts, *keys] if 1 < df[c].nunique() <= MAX_GROUPS]
    best = None
    for combo in [[c] for c in pool] + [[a, b] for i, a in enumerate(pool) for b in pool[i + 1:]]:
        dup = df[combo].assign(t=t).duplicated().mean()
        if dup == 0:
            return combo
        if best is None or dup < best[0] - 0.01:
            best = (dup, combo)
    return best[1] if best else []


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    for f, text in each_text(files, ctx, res):
        got = table.read(text)
        if got is None or got[0].empty:
            res.warn(f"{f.name}: no table with a heading and at least one row was found.")
            continue
        df, lost = got
        if lost:
            res.warn(f"{f.name}: {num(lost)} lines with another number of fields were left out.")
        draw(res, ctx, f.name, PurePosixPath(f.name).name.split(".")[0], df, len(files))
    return res


def draw(res: Result, ctx: Context, source: str, name: str, df: pd.DataFrame, files: int) -> None:
    """Add one table of texts to the result: a chart when it has dates, bars when not, and its rows."""
    order, used = str(ctx.params.get("order") or ""), len(res.tables) + 1
    entity = name if files > 1 else ""
    cols = list(df.columns)
    dates = {}
    for c in _wanted(ctx, "time", cols) or cols:
        x = table.times(c, df[c], order)
        if x is not None:
            dates[c] = x
    clock = next(iter(dates), None)
    nums = {c: v for c in cols if c not in dates and (v := table.numbers(df[c])) is not None}
    want = _wanted(ctx, "values", cols)
    keys = [c for c in nums if KEY.search(c) and c not in want]
    measures = [c for c in (want or nums) if c in nums and c not in keys] or [c for c in nums if c not in want]
    texts = [c for c in cols if c not in nums and c not in dates]
    types = [("time" if c == clock else "num" if c in nums else "text") for c in cols]
    rows = [[(None if np.isnan(dates[c][0][i]) else int(dates[c][0][i])) if c == clock else (None if np.isnan(nums[c][i]) else float(nums[c][i])) if c in nums else df[c].iat[i] for c in cols] for i in range(min(len(df), MAX_ROWS))]
    if len(df) > MAX_ROWS:
        res.warn(f"{source}: the table shows the first {num(MAX_ROWS)} of {num(len(df))} rows. The chart uses all of them.")
    res.kpi(name, f"{num(len(df))} rows", f"{len(cols)} columns" + (f", time in {clock}" if clock else ", no dates"))
    prefix = f"{used}:"
    if clock and measures:
        t, unsure = dates[clock]
        if unsure:
            res.warn(f"{source}: dates such as {df[clock].iat[0]} can be read as day/month or month/day. They are read as {'day/month' if _dmy(df[clock].iat[0], t[0]) else 'month/day'}. Choose the order under Options.")
        ok = ~np.isnan(t)
        if (~ok).any():
            res.warn(f"{source}: {num(int((~ok).sum()))} rows without a readable date were left out.")
        by = _wanted(ctx, "group", cols) or _group(df[ok], t[ok], texts, keys)
        label = df[by].astype("str").agg(" / ".join, axis=1).where(lambda x: x != "", "(empty)") if by else pd.Series("", index=df.index)
        frame = pd.DataFrame({"t": t[ok].astype("int64"), "g": label[ok].to_numpy(), **{c: nums[c][ok] for c in measures}})
        size = frame.groupby("g")[measures].agg(lambda x: x.abs().sum()).sum(axis=1).sort_values(ascending=False)
        most = max(1, MAX_SERIES // max(len(measures), 1))
        if len(size) > most:
            res.warn(f"{source}: {num(len(size))} different values of {' and '.join(by)}; the {num(most)} largest are drawn.")
        if frame.duplicated(["t", "g"]).any():
            res.warn(f"{source}: several rows have the same time{' and ' + ' and '.join(by) if by else ''}; their average is drawn. Set 'One line per' under Options to split them.")
            frame = frame.groupby(["g", "t"], as_index=False)[measures].mean()
        for g in size.index[:most]:
            part = frame[frame["g"] == g]
            for c in measures:
                res.add(prefix + c, c, "", part["t"], part[c], " · ".join(x for x in (entity, str(g)) if x), headline=files <= 3 and c == measures[0] and g == size.index[0])
        res.card("chart", name, f"One line per {' and '.join(by)}." if by else "", metrics=[prefix + c for c in measures], pick="" if by or len(measures) == 1 else "entity")
        if by and len(measures) > 1:
            res.card("chart", f"{name}: columns together", "All columns of one line. Use it for columns with the same unit.", metrics=[prefix + c for c in measures], pick="entity", height="h260")
    elif measures:
        head = _wanted(ctx, "group", cols)[:1] or texts[:1] or keys[:1]
        for c in measures[:4]:
            v = pd.Series(nums[c])
            names = df[head[0]].astype("str") if head else pd.Series([f"row {i + 1}" for i in range(len(df))])
            top = v.dropna().sort_values(ascending=False).head(30)
            res.card("bars", f"{name}: {c}", f"The {len(top)} largest of {num(len(df))}.", rows=[[names.iat[i], float(x)] for i, x in top.items()], unit="")
        res.warn(f"{source}: no column with dates, so the largest values are drawn as bars.")
    else:
        res.warn(f"{source}: no numeric column to draw.")
    res.table(f"rows{used}", f"{name}: rows", [(f"c{i}", c, x) for i, (c, x) in enumerate(zip(cols, types))], rows, fixed=files > 1)


def _dmy(text: str, ms: float) -> bool:
    from .base import from_ms
    first = int(re.split(r"[/.]", str(text).strip())[0])
    return from_ms(ms).day == first and from_ms(ms).month != first
