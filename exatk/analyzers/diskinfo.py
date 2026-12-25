"""Diskinfo: /proc/diskstats counters turned into rates. Used when a host has no Iostat files."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..parsers import exawatcher as ew
from .base import Context, Result, SourceFile, counter_rates, each_text
from .iostat import PARTITION, build, cards, device_class, findings

# /proc/diskstats: 3 name, then reads, merged, sectors, ms, writes, merged, sectors, ms, in flight, busy ms, weighted ms
NAMES = ["major", "minor", "device", "r", "rm", "rs", "rms", "w", "wm", "ws", "wms", "now", "busy", "weighted"]


def parse(text: str) -> pd.DataFrame:
    times, lines, at = [], [], None
    for line in text.split("\n"):
        if line.startswith("zzz"):
            m = ew.MARK.match(line)
            at = ew.stamp(m.group(1)) if m else None
        elif at is not None and line[:1] == " ":
            words = line.split(None, 14)
            if len(words) >= 14 and words[0].isdigit():
                times.append(at)
                lines.append(words[:14])
    df = pd.DataFrame(lines, columns=NAMES)
    df["t"] = times
    df = df.drop(columns=["major", "minor", "rm", "wm", "now"])
    cols = [c for c in df if c not in ("t", "device")]
    df[cols] = df[cols].apply(pd.to_numeric, errors="coerce")
    return df


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    raw, kinds, resets = [], {}, 0
    for f, text in each_text(files, ctx, res):
        df = parse(text)
        if df.empty:
            res.warn(f"{f.name}: no disk counters found.")
        raw.append((ew.host_of(f, text), df))
    frames = []
    for host, df in ew.of_each_host(raw):
        for name, g in df.drop_duplicates(["t", "device"], keep="last").groupby("device", sort=False):
            if PARTITION.match(name) or len(g) < 2 or g[["r", "w"]].iloc[-1].sum() == g[["r", "w"]].iloc[0].sum():
                continue
            t = g.t.to_numpy()
            rate = {}
            for c in ("r", "w", "rs", "ws", "rms", "wms", "busy", "weighted"):
                rt, d, dt, n = counter_rates(t, g[c].to_numpy(dtype=float))
                rate[c] = d
                resets += n if c == "r" else 0
            with np.errstate(divide="ignore", invalid="ignore"):
                r, w = rate["r"] / dt, rate["w"] / dt
                frames.append((host, pd.DataFrame({
                    "t": rt, "device": name, "riops": r, "wiops": w, "iops": r + w, "rmb": rate["rs"] / 2048 / dt, "wmb": rate["ws"] / 2048 / dt,
                    "mbps": (rate["rs"] + rate["ws"]) / 2048 / dt, "r_await": np.where(r >= 1, rate["rms"] / rate["r"], np.nan),
                    "w_await": np.where(w >= 1, rate["wms"] / rate["w"], np.nan), "queue": rate["weighted"] / 1000 / dt, "util": np.minimum(rate["busy"] / 10 / dt, 100)})))
            kinds[(host, name)] = device_class(name, set(), set())
    if resets:
        res.warn(f"Disk counters went back {resets} time(s), after a restart or a device change. Those intervals are left out.")
    build(res, frames, kinds)
    if "iostat" in ctx.kinds:
        res.warn("The case also has Iostat files, which show the same devices. Findings are only on the Iostat page.")
        for s in res.series:
            s.headline = False
    else:
        findings(res, kinds, ctx)
    cards(res)
    return res
