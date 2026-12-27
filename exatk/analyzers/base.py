"""What an analyzer produces, and the helpers every analyzer shares.

An analyzer is a module with one function:

    def analyze(files: list[SourceFile], ctx: Context) -> Result

It reads the files one at a time (`ctx.progress(i)` after each), keeps only reduced data, and returns
  series    metrics over time (one per metric, host and entity)
  tables    rows with typed columns
  cards     how the page shows them: the browser draws any analyzer from this description
  findings  what a person should look at, with evidence, time and advice
  warnings  what could not be read or was left out

Times are epoch milliseconds of the *source clock*: the wall time written in the file, with no time zone
conversion. The browser shows them the same way, so 10:42 on screen is 10:42 in the log.
"""
from __future__ import annotations

import bz2
import lzma
import math
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np

CRITICAL, WARNING, INFO = "critical", "warning", "info"
MAX_TEXT = 1024 ** 3                     # largest decompressed text file


def to_ms(value: datetime) -> int:
    """Wall time to epoch ms. An offset is dropped, not applied: the source clock is what people compare."""
    return int((value.replace(tzinfo=None) - datetime(1970, 1, 1)) / timedelta(milliseconds=1))


def from_ms(ms: float) -> datetime:
    return datetime(1970, 1, 1) + timedelta(milliseconds=float(ms))


def clock(ms: float | None, date: bool = True) -> str:
    return "?" if ms is None else from_ms(ms).strftime("%Y-%m-%d %H:%M:%S" if date else "%H:%M:%S")


def ms_array(values: Any) -> np.ndarray:
    """A pandas datetime column (any resolution) as epoch ms."""
    return np.asarray(values, dtype="datetime64[ms]").astype("int64")


def num(value: float | None, digits: int = 4) -> str:
    """A number for a sentence: 1234567 -> 1,234,567; 0.012345 -> 0.01235."""
    if value is None or not math.isfinite(value):
        return "n/a"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    text = f"{value:.{digits}g}"
    return text if "e" not in text else f"{value:.6f}".rstrip("0").rstrip(".")


def duration(ms: float) -> str:
    s = int(round(ms / 1000))
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s / 60:.3g} min"
    return f"{s / 3600:.3g} h"


@dataclass
class SourceFile:
    path: Path
    name: str
    host: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    damaged: bool = False

    def bytes(self) -> bytes:
        """The content, decompressed. The format is taken from the first bytes, not from the name.

        A file cut short while it was copied still gives what it holds; `damaged` then says so."""
        raw = self.path.read_bytes()
        new: Callable[[], Any] | None = None
        if raw[:6] == b"\xfd7zXZ\x00":
            new = lzma.LZMADecompressor
        elif raw[:3] == b"BZh":
            new = bz2.BZ2Decompressor
        elif raw[:2] == b"\x1f\x8b":
            new = lambda: zlib.decompressobj(31)  # noqa: E731
        if new is None:
            return raw
        out, size = [], 0
        while raw:
            d = new()
            try:
                # in pieces, so that a small file cannot unpack to more than the limit
                chunk = d.decompress(raw, MAX_TEXT - size + 1)
            except (lzma.LZMAError, OSError, EOFError, ValueError, zlib.error) as exc:
                if not out:
                    raise ValueError(f"damaged compressed file ({exc})") from exc
                self.damaged = True
                break
            out.append(chunk)
            size += len(chunk)
            if size > MAX_TEXT:
                raise ValueError("larger than 1 GiB when decompressed")
            if not d.eof:
                self.damaged = True
                break
            raw = d.unused_data.lstrip(b"\x00")
        return b"".join(out)

    def text(self) -> str:
        raw = self.bytes()
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return raw.decode("utf-16", errors="replace")
        return raw.decode("utf-8-sig", errors="replace")


@dataclass
class Context:
    params: dict[str, Any] = field(default_factory=dict)
    cpus: dict[str, int] = field(default_factory=dict)      # host -> CPU count seen in any file of the case
    kinds: set[str] = field(default_factory=set)            # tools with files in the case
    report: Callable[[int, str], None] = lambda done, name: None
    login: Any = field(default=None, repr=False)            # exatk.awr.oracle.Login, for tools that read an AWR database

    def progress(self, done: int, name: str = "") -> None:
        self.report(done, name)

    def number(self, key: str, default: float) -> float:
        try:
            value = float(self.params.get(key))
            return value if math.isfinite(value) else default
        except (TypeError, ValueError):
            return default


@dataclass
class Series:
    metric: str
    label: str
    unit: str
    t: np.ndarray
    v: np.ndarray
    entity: str = ""
    host: str = ""
    headline: bool = False               # drawn on the case overview
    floor: float = 0.0                   # a change smaller than this is never worth reporting
    aside: bool = False                  # repeats or compares another metric: left out of "What changed most"

    @property
    def name(self) -> str:
        return self.entity or self.label


@dataclass
class Span:
    start: int
    end: int
    peak: float
    peak_t: int


def spans_where(t: np.ndarray, v: np.ndarray, cond: np.ndarray, min_samples: int = 1,
                below: bool = False) -> list[Span]:
    """Periods in which `cond` holds. A single good sample inside a bad period does not end it; a gap in the
    data does."""
    idx = np.flatnonzero(cond)
    if not len(idx):
        return []
    step = float(np.median(np.diff(t))) if len(t) > 1 else 0.0
    breaks = np.flatnonzero((np.diff(idx) > 2) | (np.diff(t[idx]) > max(step * 3.5, 1))) + 1
    out = []
    for group in np.split(idx, breaks):
        if len(group) < min_samples:
            continue
        vals = v[group]
        k = int(np.nanargmin(vals) if below else np.nanargmax(vals))
        out.append(Span(int(t[group[0]]), int(t[group[-1]]), float(vals[k]), int(t[group[k]])))
    return out


def merge_spans(spans: Iterable[Span], below: bool = False, limit: int = 60) -> list[Span]:
    """Overlapping periods of several series as one list. Never more than `limit`: the closest are joined."""
    items = sorted(spans, key=lambda s: s.start)
    out: list[Span] = []

    def join(a: Span, b: Span) -> Span:
        best = min(a, b, key=lambda s: s.peak) if below else max(a, b, key=lambda s: s.peak)
        return Span(a.start, max(a.end, b.end), best.peak, best.peak_t)
    for s in items:
        if out and s.start <= out[-1].end:
            out[-1] = join(out[-1], s)
        else:
            out.append(s)
    while len(out) > limit:
        gaps = [out[i + 1].start - out[i].end for i in range(len(out) - 1)]
        i = int(np.argmin(gaps))
        out[i:i + 2] = [join(out[i], out[i + 1])]
    return out


class Result:
    def __init__(self) -> None:
        self.series: list[Series] = []
        self.tables: dict[str, dict[str, Any]] = {}
        self.cards: list[dict[str, Any]] = []
        self.kpis: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.data: dict[str, Any] = {}       # anything a special page needs, sent with the page
        self.extras: dict[str, Any] = {}     # the same, but larger: the page asks for it by name

    # ---- building ------------------------------------------------------------------------------
    def add(self, metric: str, label: str, unit: str, t: Any, v: Any, entity: str = "", host: str = "",
            headline: bool = False, floor: float = 0.0, aside: bool = False) -> Series | None:
        """Add a metric over time, sorted, one value per time. All-missing series are dropped."""
        t = np.asarray(t, dtype="int64")
        v = np.asarray(v, dtype="float64")
        v = np.where(np.isfinite(v), v, np.nan)
        if not len(t) or np.isnan(v).all():
            return None
        if len(t) > 1 and not (np.diff(t) > 0).all():
            order = np.argsort(t, kind="stable")
            t, v = t[order], v[order]
            keep = np.append(np.diff(t) > 0, True)          # the last value written for a time wins
            t, v = t[keep], v[keep]
        s = Series(metric, label, unit, t, v, entity, host, headline, floor, aside)
        self.series.append(s)
        return s

    def table(self, name: str, title: str, columns: Sequence[tuple], rows: list[Sequence[Any]], sub: str = "",
              card: bool = True, **extra: Any) -> None:
        """columns: (key, label[, type]) with type text | num | int | time | bytes | pct | code | wrap."""
        self.tables[name] = {"title": title, "columns": [
            {"key": c[0], "label": c[1], "type": c[2] if len(c) > 2 else "text"} for c in columns], "rows": rows}
        if card:
            self.card("table", title, sub, table=name, **extra)

    def card(self, kind: str, title: str, sub: str = "", **extra: Any) -> None:
        self.cards.append({"type": kind, "title": title, "sub": sub, **extra})

    def kpi(self, label: str, value: Any, detail: str = "", tone: str = "") -> None:
        self.kpis.append({"label": label, "value": str(value), "detail": detail, "tone": tone})

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def finding(self, severity: str, title: str, detail: str, advice: str = "", host: str = "", entity: str = "",
                metric: str = "", spans: Sequence[Span] = (), t: int | None = None) -> None:
        spans = merge_spans(spans)
        self.findings.append({
            "severity": severity, "title": title, "detail": detail, "advice": advice, "host": host, "entity": entity,
            "metric": metric, "t_from": spans[0].start if spans else t, "t_to": max(s.end for s in spans) if spans else t,
            "spans": [[s.start, s.end] for s in spans]})

    # ---- rules ---------------------------------------------------------------------------------
    def of(self, metric: str, host: str | None = None) -> list[Series]:
        return [s for s in self.series if s.metric == metric and (host is None or s.host == host)]

    def check(self, metric: str, title: str, warn: float | None = None, crit: float | None = None, advice: str = "",
              min_samples: int = 3, below: bool = False, series: Iterable[Series] | None = None, note: str = "", together: bool = False) -> None:
        """One finding per host when a metric stays past its limit, naming the worst entities and the periods.

        `together` gives one finding for all hosts: twelve cells with the same problem are one problem."""
        chosen = list(series) if series is not None else self.of(metric)

        def name(s: Series) -> str:
            return " ".join(x for x in (s.host if together else "", s.entity) if x)
        for host in [""] if together else dict.fromkeys(s.host for s in chosen):
            hits = []
            for s in (x for x in chosen if together or x.host == host):
                past = (lambda lim: s.v <= lim) if below else (lambda lim: s.v >= lim)
                bad = spans_where(s.t, s.v, past(warn if warn is not None else crit), min_samples, below)
                worst = spans_where(s.t, s.v, past(crit), min_samples, below) if crit is not None else []
                if bad or worst:
                    hits.append((s, bad or worst, bool(worst)))
            if not hits:
                continue
            critical = any(h[2] for h in hits)
            hits.sort(key=lambda h: (min if below else max)(p.peak for p in h[1]), reverse=not below)
            limit = crit if critical else warn
            shown = [h for h in hits if h[2] == critical] or hits
            s, spans, _ = shown[0]
            peak = (min if below else max)(spans, key=lambda p: p.peak)
            total = merge_spans([p for h in hits for p in h[1]], below)
            step = float(np.median(np.diff(s.t))) if len(s.t) > 1 else 0
            lasted = sum(p.end - p.start + step for p in total)
            unit = f" {s.unit}" if s.unit and s.unit != "%" else s.unit
            where = f" on {name(s)}" if name(s) else ""
            detail = (f"{s.label}{where} reached {num(peak.peak)}{unit} at {clock(peak.peak_t)} "
                      f"(limit {num(limit)}{unit}). {'Below' if below else 'Past'} the {num(warn if warn is not None else crit)}{unit} "
                      f"mark for {duration(lasted)} in {len(total)} period{'s' if len(total) != 1 else ''}.")
            if len(hits) > 1:
                others = [name(h[0]) for h in shown[1:5] if name(h[0])]
                rest = len(hits) - 1 - len(others)
                if others:
                    detail += f" Also: {', '.join(others)}{f' and {rest} more' if rest > 0 else ''}."
            if note:
                detail += " " + note
            self.finding(CRITICAL if critical else WARNING, title, detail, advice, host, name(s), metric, total)

    def increased(self, metric: str, title: str, severity: str, advice: str = "", minimum: float = 1,
                  what: str = "", series: Iterable[Series] | None = None) -> None:
        """One finding per host when an event count (per-interval increases) is not zero."""
        chosen = list(series) if series is not None else self.of(metric)
        for host in dict.fromkeys(s.host for s in chosen):
            hits = [(float(np.nansum(s.v)), s) for s in chosen if s.host == host]
            hits = sorted((h for h in hits if h[0] >= minimum), key=lambda h: -h[0])
            if not hits:
                continue
            total, s = hits[0]
            spans = merge_spans(p for _, x in hits for p in spans_where(x.t, x.v, x.v > 0))
            k = int(np.nanargmax(s.v))
            where = f" on {s.entity}" if s.entity else ""
            detail = (f"{what or s.label} increased by {num(total)}{where}, most in one interval at {clock(int(s.t[k]))} "
                      f"(+{num(float(s.v[k]))}).")
            if len(hits) > 1:
                detail += " Also: " + ", ".join(f"{h[1].entity} +{num(h[0])}" for h in hits[1:5]) + (
                    f" and {len(hits) - 5} more." if len(hits) > 5 else ".")
            self.finding(severity, title, detail, advice, host, s.entity, metric, spans)

    def shift(self, minutes: float) -> None:
        """Move every time, for a file written in another time zone than the rest of the case."""
        ms = int(minutes * 60_000)
        if not ms:
            return
        for s in self.series:
            s.t = s.t + ms
        for f in self.findings:
            f["t_from"], f["t_to"] = (x + ms if x is not None else None for x in (f["t_from"], f["t_to"]))
            f["spans"] = [[a + ms, b + ms] for a, b in f["spans"]]
        for tab in self.tables.values():
            cols = [i for i, c in enumerate(tab["columns"]) if c["type"] == "time"]
            if cols:
                tab["rows"] = [[x + ms if i in cols and x is not None else x for i, x in enumerate(row)]
                               for row in tab["rows"]]

        for extra in self.extras.values():
            if "times" in extra:
                extra["times"] = [x + ms for x in extra["times"]]

    def window(self) -> tuple[int | None, int | None]:
        starts = [int(s.t[0]) for s in self.series] + [f["t_from"] for f in self.findings if f["t_from"] is not None]
        ends = [int(s.t[-1]) for s in self.series] + [f["t_to"] for f in self.findings if f["t_to"] is not None]
        return (min(starts), max(ends)) if starts else (None, None)


def each_text(files: Sequence[SourceFile], ctx: Context, res: Result) -> Iterable[tuple[SourceFile, str]]:
    """The files one after the other. One that cannot be read is reported and does not stop the rest."""
    for i, f in enumerate(files, 1):
        try:
            text = f.text()
        except (OSError, ValueError) as exc:
            res.warn(f"{f.name}: {exc}")
            text = ""
        if f.damaged:
            res.warn(f"{f.name}: the file is cut short; its readable part was used.")
        if text:
            yield f, text
        ctx.progress(i, f.name)


def counter_rates(t: np.ndarray, c: np.ndarray, max_gap_ms: float | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Increases of a cumulative counter: (time, increase, elapsed s, resets).

    An interval in which the counter went down (restart, driver reload) or that spans a gap is unknown, not zero."""
    dt = np.diff(t) / 1000.0
    d = np.diff(c)
    resets = int(np.nansum(d < 0))
    if max_gap_ms is None and len(dt):
        max_gap_ms = float(np.median(dt)) * 1000 * 5 + 1000
    bad = (d < 0) | (dt <= 0) | (dt * 1000 > (max_gap_ms or math.inf))
    return t[1:], np.where(bad, np.nan, d), np.where(bad, np.nan, dt), resets


def top_entities(series: Sequence[Series], n: int, key: Callable[[Series], float] | None = None) -> list[Series]:
    key = key or (lambda s: float(np.nanmax(s.v)))
    return sorted(series, key=key, reverse=True)[:n]


def utc_now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)
