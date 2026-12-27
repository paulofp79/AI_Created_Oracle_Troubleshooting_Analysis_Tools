"""Results on disk: one folder per run, cases/<case>/runs/<run>/.

  result.json        series index, tables index, cards, KPIs, warnings
  series.npz         t<n> (times, shared by series with the same clock) and v<n> (values)
  tables/<name>.gz   rows as JSON
  extra-<name>.json.gz  data of a special card

The browser never gets more points than it can draw. Reduction keeps the lowest and the highest value of every
bucket, so a one-sample spike in seven hours is still on the chart."""
from __future__ import annotations

import gzip
import json
import math
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

from .analyzers.base import Result


def _plain(value: Any) -> Any:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _default(value: Any) -> Any:
    if isinstance(value, np.generic):
        return _plain(value)
    raise TypeError(f"{type(value).__name__} is not JSON")


def write_result(folder: Path, res: Result) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    arrays: dict[str, np.ndarray] = {}
    clocks: dict[bytes, int] = {}
    index = []
    for i, s in enumerate(res.series):
        raw = s.t.tobytes()
        c = clocks.setdefault(raw, len(clocks))
        arrays[f"t{c}"] = s.t
        arrays[f"v{i}"] = s.v.astype("float32") if np.nanmax(np.abs(s.v)) < 1e30 else s.v
        ok = s.v[~np.isnan(s.v)]
        k = int(np.nanargmax(s.v))
        index.append({"id": i, "clock": c, "metric": s.metric, "label": s.label, "unit": s.unit, "entity": s.entity,
                      "host": s.host, "headline": s.headline, "floor": s.floor, "aside": s.aside, "n": len(s.t),
                      "min": float(ok.min()), "avg": float(ok.mean()), "p95": float(np.percentile(ok, 95)),
                      "max": float(ok.max()), "max_t": int(s.t[k])})
    np.savez_compressed(folder / "series.npz", **arrays)
    (folder / "tables").mkdir(exist_ok=True)
    tables = {}
    for name, tab in res.tables.items():
        rows = [[_plain(x) for x in row] for row in tab["rows"]]
        with gzip.open(folder / "tables" / f"{name}.gz", "wt", encoding="utf-8", compresslevel=4) as fh:
            json.dump(rows, fh, default=_default, allow_nan=False)
        tables[name] = {"title": tab["title"], "columns": tab["columns"], "rows": len(rows)}
    for name, value in res.extras.items():
        with gzip.open(folder / f"extra-{name}.json.gz", "wt", encoding="utf-8", compresslevel=5) as fh:
            json.dump(value, fh, default=_default, allow_nan=False, separators=(",", ":"))
    start, end = res.window()
    meta = {"series": index, "tables": tables, "cards": res.cards, "kpis": res.kpis, "warnings": res.warnings,
            "data": res.data, "start": start, "end": end, "hosts": sorted({s.host for s in res.series if s.host})}
    (folder / "result.json").write_text(json.dumps(meta, default=_default, allow_nan=False), encoding="utf-8")
    return meta


def reduce_minmax(t: np.ndarray, v: np.ndarray, points: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(t)
    if n <= points or points < 4:
        return t, v
    edges = np.linspace(0, n, points // 2 + 1).astype(int)[:-1]
    width = np.diff(np.append(edges, n))
    group = np.repeat(np.arange(len(edges)), width)
    # position of the lowest and highest value of each bucket; a bucket of gaps keeps its first (missing) sample
    order = np.lexsort((np.where(np.isnan(v), np.inf, v), group))
    low = order[edges]
    order = np.lexsort((np.where(np.isnan(v), np.inf, -v), group))
    high = order[edges]
    missing = np.isnan(v)
    holes = np.flatnonzero(missing & ~np.append(False, missing[:-1]))       # one point per hole keeps the line broken
    keep = np.unique(np.concatenate([low, high, [0, n - 1], holes if len(holes) <= points else []]).astype(int))
    return t[keep], v[keep]


def with_gaps(t: np.ndarray, v: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Put a missing value inside every hole in the data, so a chart line breaks instead of bridging it."""
    if len(t) < 3 or step <= 0:
        return t, v
    holes = np.flatnonzero(np.diff(t) > max(step * 3.5, step + 1000))
    if not len(holes):
        return t, v
    return np.insert(t, holes + 1, t[holes] + int(step)), np.insert(v, holes + 1, np.nan)


def rounded(v: np.ndarray, digits: int = 5) -> list[float | None]:
    out: list[float | None] = []
    for x in v.tolist():
        out.append(None if x != x else float(f"{x:.{digits}g}") if abs(x) < 1e15 else x)
    return out


class RunData:
    """One result folder, read on demand and kept for the next request."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.meta: dict[str, Any] = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        self._npz = np.load(folder / "series.npz")
        self._arrays: dict[str, np.ndarray] = {}
        self._rows: dict[str, list[list[Any]]] = {}
        self._lock = threading.Lock()

    def _array(self, name: str) -> np.ndarray:
        with self._lock:
            if name not in self._arrays:
                self._arrays[name] = self._npz[name]
            return self._arrays[name]

    def series(self, sid: int) -> tuple[np.ndarray, np.ndarray]:
        info = self.meta["series"][sid]
        return self._array(f"t{info['clock']}"), self._array(f"v{sid}")

    def points(self, sid: int, start: int | None, end: int | None, points: int) -> dict[str, Any]:
        t, v = self.series(sid)
        step = float(np.median(np.diff(t))) if len(t) > 1 else 0.0
        if start is not None or end is not None:           # one sample either side, so lines reach the edge
            a = max(int(np.searchsorted(t, start, "left")) - 1, 0) if start is not None else 0
            b = min(int(np.searchsorted(t, end, "right")) + 1, len(t)) if end is not None else len(t)
            t, v = t[a:b], v[a:b]
        t, v = with_gaps(t, v, step)
        t, v = reduce_minmax(t, v, points)
        return {"id": sid, "t": t.tolist(), "v": rounded(v)}

    def stacked(self, sids: list[int], start: int | None, end: int | None, points: int) -> list[dict[str, Any]]:
        """Series for a stacked chart: all at the same times, chosen where the total is lowest and highest."""
        if not sids:
            return []
        t = np.unique(np.concatenate([self.series(i)[0] for i in sids]))
        if start is not None:
            t = t[max(int(np.searchsorted(t, start, "left")) - 1, 0):]
        if end is not None:
            t = t[:int(np.searchsorted(t, end, "right")) + 1]
        step = float(np.median(np.diff(t))) if len(t) > 1 else 0.0
        cols = []
        for i in sids:
            st, sv = self.series(i)
            v = np.full(len(t), np.nan)
            at = np.searchsorted(t, st)
            ok = (at < len(t)) & (np.take(t, np.minimum(at, len(t) - 1)) == st) if len(t) else np.zeros(len(st), bool)
            v[at[ok]] = sv[ok]
            cols.append(v)
        total = np.nansum(cols, axis=0)
        total[np.isnan(cols).all(axis=0)] = np.nan
        gt, gtotal = with_gaps(t, total, step)
        keep, _ = reduce_minmax(gt, gtotal, points)
        out = []
        for i, v in zip(sids, cols):
            at = np.searchsorted(t, keep)
            hit = (at < len(t)) & (np.take(t, np.minimum(at, len(t) - 1)) == keep) if len(t) else np.zeros(len(keep), bool)
            r = np.full(len(keep), np.nan)
            r[hit] = v[at[hit]]
            out.append({"id": i, "t": keep.tolist(), "v": rounded(r)})
        return out

    def heat(self, metric: str, start: int | None, end: int | None, cols: int, rows: int, host: str = "") -> dict[str, Any]:
        """Highest value per entity and time bucket, hottest entities first."""
        chosen = [s for s in self.meta["series"] if s["metric"] == metric and (not host or s["host"] == host)]
        if not chosen:
            return {"x": [], "rows": [], "total": 0}
        t0 = start if start is not None else min(int(self.series(s["id"])[0][0]) for s in chosen)
        t1 = end if end is not None else max(int(self.series(s["id"])[0][-1]) for s in chosen)
        t0, t1 = int(t0), max(int(t1), int(t0) + 1)
        step = max(float(np.median(np.diff(self.series(s["id"])[0]))) if s["n"] > 1 else 1.0 for s in chosen[:20])
        cols = max(1, min(cols, int((t1 - t0) / max(step, 1)) + 1))
        out = []
        for s in chosen:
            t, v = self.series(s["id"])
            mask = (t >= t0) & (t <= t1) & ~np.isnan(v)
            cells = np.full(cols, -np.inf)
            np.maximum.at(cells, np.minimum(((t[mask] - t0) * cols // (t1 - t0 + 1)), cols - 1), v[mask])
            cells[np.isneginf(cells)] = np.nan
            if not np.isnan(cells).all():
                out.append((float(np.nanmax(cells)), float(np.nanmean(cells)), s, cells))
        out.sort(key=lambda r: (r[0], r[1]), reverse=True)
        # one outlier must not turn the rest of the picture into a single shade: the scale ends near the 99th percentile
        every = np.concatenate([c[~np.isnan(c)] for _, _, _, c in out]) if out else np.zeros(1)
        cap = float(np.percentile(every, 99))
        cap = None if every.max() <= 3 * cap or cap <= 0 else float(f"{2 * cap:.2g}")
        many = len({s["host"] for s in chosen}) > 1
        return {"x": [int(t0 + (t1 - t0) * i / cols) for i in range(cols)], "width": (t1 - t0) / cols, "total": len(out),
                "unit": chosen[0]["unit"], "label": chosen[0]["label"], "cap": cap,
                "rows": [{"id": s["id"], "name": (f"{s['host']} · " if many else "") + (s["entity"] or s["label"]),
                          "v": rounded(c, 4)} for _, _, s, c in out[:rows]]}

    def rows(self, table: str) -> list[list[Any]]:
        if table not in self.meta["tables"]:
            raise KeyError(table)
        with self._lock:
            if table not in self._rows:
                with gzip.open(self.folder / "tables" / f"{table}.gz", "rt", encoding="utf-8") as fh:
                    self._rows[table] = json.load(fh)
            return self._rows[table]

    def page(self, table: str, q: str = "", sort: str = "", desc: bool = False, limit: int = 100, offset: int = 0,
             start: int | None = None, end: int | None = None, only: dict[str, str] | None = None) -> dict[str, Any]:
        rows = self.rows(table)
        cols = [c["key"] for c in self.meta["tables"][table]["columns"]]
        types = [c["type"] for c in self.meta["tables"][table]["columns"]]
        for key, value in (only or {}).items():
            if key in cols:
                i = cols.index(key)
                rows = [r for r in rows if str(r[i]) == value]
        if (start is not None or end is not None) and "time" in types:
            i = types.index("time")
            rows = [r for r in rows if r[i] is not None and (start is None or r[i] >= start) and (end is None or r[i] <= end)]
        for word in q.lower().split()[:8]:
            rows = [r for r in rows if any(word in str(x).lower() for x in r if x is not None)]
        if sort in cols:
            i = cols.index(sort)
            have = [r for r in rows if r[i] is not None]
            mixed = len({isinstance(r[i], str) for r in have}) > 1
            have.sort(key=lambda r: str(r[i]) if mixed else r[i], reverse=desc)
            rows = have + [r for r in rows if r[i] is None]
        return {"columns": self.meta["tables"][table]["columns"], "total": len(rows), "rows": rows[offset:offset + limit]}

    def changes(self, start: int, end: int, limit: int = 40) -> list[dict[str, Any]]:
        """How far each metric moved inside [start, end] compared with the rest of the capture.

        score = |mean inside - mean outside| / (spread outside + 5% of the mean outside + the metric's floor)
        The spread is the robust one (median absolute deviation), so an earlier spike does not hide a change."""
        out = []
        for s in self.meta["series"]:
            if s.get("aside"):
                continue
            t, v = self.series(s["id"])
            ok = ~np.isnan(v)
            inside = ok & (t >= start) & (t <= end)
            outside = ok & ~inside
            if inside.sum() < 2 or outside.sum() < 5:
                continue
            a, b = v[inside].astype("float64"), v[outside].astype("float64")
            mean_in, mean_out = float(a.mean()), float(b.mean())
            if abs(mean_in - mean_out) <= s["floor"]:
                continue
            spread = 1.4826 * float(np.median(np.abs(b - np.median(b))))
            base = spread + 0.05 * abs(mean_out) + s["floor"]
            score = abs(mean_in - mean_out) / base if base > 0 else 99.0
            if score >= 1:
                out.append({"id": s["id"], "metric": s["metric"], "label": s["label"], "unit": s["unit"], "entity": s["entity"],
                            "host": s["host"], "inside": mean_in, "outside": mean_out, "peak": float(a.max()),
                            "score": min(round(score, 2), 99.0)})
        out.sort(key=lambda r: -r["score"])
        # an array of 40 disks that all moved is one change, not 40: keep the strongest three per metric and host
        seen: dict[tuple[str, str], int] = {}
        kept = []
        for r in out:
            key = (r["metric"], r["host"])
            seen[key] = seen.get(key, 0) + 1
            if seen[key] <= 3:
                kept.append(r)
        for r in kept:
            r["similar"] = max(seen[(r["metric"], r["host"])] - 3, 0)
        return kept[:limit]

    def close(self) -> None:
        self._npz.close()


class ResultCache:
    """The most recently used results stay open."""

    def __init__(self, size: int = 40):
        self.size = size
        self._items: OrderedDict[int, RunData] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, run_id: int, folder: Path) -> RunData:
        with self._lock:
            item = self._items.get(run_id)
            if item is None:
                item = self._items[run_id] = RunData(folder)
                while len(self._items) > self.size:
                    self._items.popitem(last=False)
            self._items.move_to_end(run_id)
            return item

    def drop(self, run_id: int) -> None:
        with self._lock:
            self._items.pop(run_id, None)
