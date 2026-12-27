"""ECStatJSON: what the flash and hard disks of a cell do, and for whom (the I/O reasons)."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Iterator

import numpy as np

from ..parsers import exawatcher as ew
from .base import INFO, WARNING, Context, Result, SourceFile, Span, clock, counter_rates, each_text, num, spans_where
from .limits import warn

TYPES = {"FD": "flash (MD)", "HD": "hard disk (SD)"}
MAINTENANCE = re.compile(r"scrub|rebalanc|resilver|resync", re.I)
JSON = json.JSONDecoder()


def documents(text: str) -> tuple[list[Any], int]:
    """Every JSON value in a piece of text, and how many were cut or broken."""
    out, bad, pos = [], 0, 0
    while True:
        m = re.compile(r"[{\[]").search(text, pos)
        if not m:
            return out, bad
        try:
            value, pos = JSON.raw_decode(text, m.start())
            out.append(value)
        except ValueError:
            return out, bad + 1


def devices(doc: Any) -> Iterator[dict[str, Any]]:
    if isinstance(doc, dict):
        doc = doc.get("celldisk stats", [doc])
    yield from (d for d in doc if isinstance(d, dict)) if isinstance(doc, list) else ()


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    # (host, type, category, name, device) -> time -> (requests, bytes)
    data: dict[tuple[str, str, str, str, str], dict[int, tuple[float, float]]] = defaultdict(dict)
    broken = 0
    for f, text in each_text(files, ctx, res):
        host, got = ew.host_of(f, text), 0
        pieces = list(ew.blocks(text)) or [(ew.start_of(f, text), text)]
        for mark, body in pieces:
            docs, bad = documents(body)
            broken += bad
            for doc in docs:
                nth: dict[str, int] = defaultdict(int)
                for d in devices(doc):
                    t = ew.stamp(str(d.get("timestampFormatted") or ""))
                    if t is None and d.get("timestamp"):
                        t = int(float(d["timestamp"]))
                    t = mark if t is None else t
                    if t is None:
                        continue
                    kind = str(d.get("intendedDeviceType") or "").upper()
                    kind = TYPES.get(kind, kind or "unknown disk")
                    nth[kind] += 1
                    dev = str(d.get("name") or d.get("celldisk") or d.get("cellDisk") or nth[kind])
                    reasons = d.get("IOReasons") or {}
                    for cat, part in (("stats", d.get("stats")), ("reads", reasons.get("readsIOReasons")), ("writes", reasons.get("writesIOReasons"))):
                        for name, v in (part or {}).items():
                            if isinstance(v, dict) and ("iops" in v or "bytes" in v):
                                data[host, kind, cat, name, dev][t] = tuple(np.nan if v.get(k) is None else float(v[k]) for k in ("iops", "bytes"))
                                got += 1
        if not got:
            res.warn(f"{f.name}: no cell disk statistics found.")
    if broken:
        res.warn(f"{num(broken)} samples were cut or are not valid JSON and were left out.")
    if not data:
        return res

    # counters since the start of the cell software, or already rates? Rates go down about as often as up
    ups = downs = 0
    arrays = {}
    for key, by_t in data.items():
        t = np.array(sorted(by_t), "int64")
        v = np.array([by_t[x] for x in t.tolist()], "float64")
        arrays[key] = (t, v)
        d = np.diff(v, axis=0)
        ups, downs = ups + int((d > 0).sum()), downs + int((d < 0).sum())
    mode = str(ctx.params.get("mode") or "")
    counters = mode == "counters" or (mode != "rates" and downs <= 0.35 * (ups + downs))
    if not counters and not mode:
        res.warn("The values go up and down, so they are taken as rates per second. Change this under Options if they are counters.")

    totals: dict[tuple[str, str, str, str], list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = defaultdict(list)
    restarts: dict[str, set[int]] = defaultdict(set)
    for (host, kind, cat, name, dev), (t, v) in arrays.items():
        if counters:
            if len(t) < 2:
                continue
            at, n, sec, r1 = counter_rates(t, v[:, 0])
            _, b, _, r2 = counter_rates(t, v[:, 1])
            if r1 or r2:
                restarts[host] |= {int(x) for x in t[1:][(np.diff(v[:, 0]) < 0) | (np.diff(v[:, 1]) < 0)]}
            with np.errstate(divide="ignore", invalid="ignore"):
                totals[host, kind, cat, name].append((at, n / sec, b / sec))
        else:
            totals[host, kind, cat, name].append((t, v[:, 0], v[:, 1]))
    if counters and not totals:
        res.warn("There is only one sample, and a rate needs two.")
        return res

    rate: dict[tuple[str, str, str, str], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for key, parts in totals.items():
        axis = np.unique(np.concatenate([p[0] for p in parts]))
        out = np.zeros((2, len(axis)))
        have = np.zeros(len(axis), int)
        for t, n, b in parts:
            i = np.searchsorted(axis, t)
            out[0, i] += n
            out[1, i] += b
            have[i] += 1
        out[:, have < len(parts)] = np.nan                    # a disk is missing in this sample: the sum would be too low
        rate[key] = (axis, out[0], out[1])
    reasons_of: dict[tuple[str, str], list[str]] = defaultdict(list)
    for (host, kind, cat, name), (t, n, b) in rate.items():
        if cat == "stats":
            head = name.lower() in ("reads", "writes")
            res.add(f"iops:{name}", f"{name}, requests", "/s", t, n, kind, host, floor=20)
            res.add(f"mb:{name}", f"{name}, throughput", "MB/s", t, b / 1048576, kind, host, headline=head, floor=5)
            with np.errstate(divide="ignore", invalid="ignore"):
                res.add(f"size:{name}", f"{name}, average size", "KB", t, np.where(n > 0, b / n / 1024, np.nan), kind, host, floor=8)
        elif np.nansum(n) or np.nansum(b):
            res.add(f"why:{cat}:{kind}:iops", f"{cat.title()} on {kind}, requests", "/s", t, n, name, host, floor=20)
            res.add(f"why:{cat}:{kind}:mb", f"{cat.title()} on {kind}, throughput", "MB/s", t, b / 1048576, name, host, floor=5)
            reasons_of[host, kind].append(name)

    # ---- findings
    for host, when in restarts.items():
        res.finding(WARNING, "Cell counters started again from zero", f"{num(len(when))} time{'s' if len(when) != 1 else ''}, last at {clock(max(when))}. The interval is left out of the charts.",
                    "The cell services were restarted. Check the alert history of the cell.", host, spans=[Span(x, x, 1, x) for x in when])
    hosts = sorted({k[0] for k in rate})
    for kind in sorted({k[1] for k in rate}):
        for cat in ("reads", "writes"):
            found: list[tuple[Span, str, str]] = []
            for host in hosts:
                mine = {k[3]: rate[k] for k in rate if k[:3] == (host, kind, cat)}
                work = [x for x in mine if MAINTENANCE.search(x)]
                if not work:
                    continue
                axis = next(iter(mine.values()))[0]
                whole = np.nansum([v[2] for v in mine.values() if len(v[0]) == len(axis)], axis=0)
                part = np.nansum([mine[x][2] for x in work if len(mine[x][0]) == len(axis)], axis=0)
                share = np.where(whole > 1048576, 100 * part / np.maximum(whole, 1), 0)
                found += [(s, host, max(work, key=lambda x: float(np.nansum(mine[x][2])))) for s in spans_where(axis, share, share >= warn("ecs.background"), 3)]
            if found:
                best, host, name = max(found, key=lambda x: x[0].peak)
                cells = sorted({h for _, h, _ in found if h})
                res.finding(WARNING, f"Maintenance work uses the {'hard disks' if 'hard' in kind else 'flash disks'}",
                            f"{name} was {num(best.peak, 3)}% of the {cat} on {kind} at {clock(best.peak_t)}" + (f" on {host}" if host else "") + (f", and high on {len(cells) - 1} more cell{'s' if len(cells) > 2 else ''}." if len(cells) > 1 else "."),
                            "Scrubbing, rebalance or resync runs. Move it away from the busy hours, or lower ASM_POWER_LIMIT or the scrub schedule.", host if len(cells) < 2 else "", kind, f"why:{cat}:{kind}:mb", [s for s, _, _ in found])
    if len(hosts) >= 3:
        uneven = []
        for kind in sorted({k[1] for k in rate}):
            load = {h: sum(float(np.nanmean(rate[k][1])) for k in rate if k[0] == h and k[1] == kind and k[2] == "stats" and k[3].lower() in ("reads", "writes")) for h in hosts}
            mid, worst = float(np.median(list(load.values()))), max(load, key=lambda h: load[h])
            if mid > 100 and load[worst] > mid * (1 + warn("ecs.skew") / 100):
                uneven.append((load[worst] / mid, worst, load[worst], mid, kind))
        if uneven:
            _, worst, most, mid, kind = max(uneven)
            res.finding(INFO, "One cell does more work than the others", f"{worst}: {num(most)} requests per second on {kind}, against {num(mid)} on a usual cell.",
                        "Check the balance of the disk groups and whether other cells were offline.", worst, kind, "iops:reads")

    # ---- page
    names = [k[3] for k in rate if k[2] == "stats"]
    order = list(dict.fromkeys([x for x in names if x.lower() in ("reads", "writes")] + names))
    for want in ("reads", "writes"):
        by = {kind: sum(float(np.nansum(v[2])) for k, v in rate.items() if k[1] == kind and k[2] == "stats" and k[3].lower() == want) for kind in TYPES.values()}
        if sum(by.values()):
            res.kpi(f"{want.title()} on flash", f"{num(100 * by[TYPES['FD']] / sum(by.values()), 3)}%", "of the bytes")
    for kind in sorted({k[1] for k in rate}):
        ss = [s for s in res.series if s.metric.lower() in ("mb:reads", "mb:writes") and s.entity == kind]
        if ss:
            s = max(ss, key=lambda x: float(np.nanmax(x.v)))
            k = int(np.nanargmax(s.v))
            res.kpi(f"Highest, {kind}", f"{num(float(s.v[k]))} MB/s", f"{s.label.split(',')[0]} at {clock(int(s.t[k]))}")
    if order:
        res.card("chart", "Flash and hard disk", "MD is flash, SD is hard disk.", metrics=[f"{u}:{x}" for x in order for u in ("mb", "iops", "size")])
    for cat in ("reads", "writes"):
        found = [f"why:{cat}:{kind}:{u}" for kind in TYPES.values() for u in ("mb", "iops")]
        found += [s.metric for s in res.series if s.metric.startswith(f"why:{cat}:") and s.metric not in found]
        res.card("chart", f"{cat.title()} by reason", "Who asked for the I/O.", metrics=list(dict.fromkeys(found)), pick="host", stack=True, top=8)
    rows = [[host, kind, cat, name, float(np.nanmean(n)), float(np.nanmax(n)), float(np.nanmean(b)) / 1048576, float(np.nanmax(b)) / 1048576, int(t[int(np.nanargmax(b))])]
            for (host, kind, cat, name), (t, n, b) in rate.items() if np.nansum(n) or np.nansum(b)]
    res.table("all", "Every counter", [("host", "Cell"), ("kind", "Disk type"), ("cat", "Group"), ("name", "Counter"), ("iops", "Requests/s", "num"), ("iopsmax", "Highest", "num"), ("mb", "MB/s", "num"), ("mbmax", "Highest MB/s", "num"), ("at", "At", "time")],
              sorted(rows, key=lambda r: -r[6]), fixed=True)
    return res
