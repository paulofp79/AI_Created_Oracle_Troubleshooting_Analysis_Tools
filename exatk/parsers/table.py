"""Delimited text the way database people produce it: CSV exports, SQL*Plus spools with banners, tabs, semicolons with
decimal commas, and dates in Oracle's formats."""
from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ..analyzers.base import to_ms
from .logs import MONTHS

NOISE = re.compile(r"^\s*(?:SQL>|\d+\s+rows?\s+selected|no rows selected|(?:select|with|set|spool|prompt|col|column)\b|Elapsed:|[-\s,;|\t]+$)", re.I)
ISO = re.compile(r"^(\d{4})[-/](\d\d?)[-/](\d\d?)(?:[T ]+(\d\d?):(\d\d)(?::(\d\d)(?:[.,](\d+))?)?)?\s*(?:Z|[+-]\d\d:?\d\d)?$")
ORA = re.compile(r"^(\d\d?)-([A-Za-z]{3})-(\d{4}|\d\d)(?:[T ]+(\d\d?)[:.](\d\d)(?:[:.](\d\d)(?:[.,](\d+))?)?)?\s*([AP]M)?\s*(?:Z|[+-]\d\d:?\d\d)?$", re.I)
SLASH = re.compile(r"^(\d\d?)[/.](\d\d?)[/.](\d{4}|\d\d)(?:[T ]+(\d\d?):(\d\d)(?::(\d\d)(?:[.,](\d+))?)?)?\s*([AP]M)?$", re.I)
PACKED = re.compile(r"^(20\d\d)(\d\d)(\d\d)(?:[-_ ]?(\d\d)(\d\d)(\d\d)?)?$")
EPOCH = re.compile(r"^1\d{9}(?:\.\d+)?$|^1\d{12}$")
NUMBER = re.compile(r"^[-+]?(?:\d[\d.,]*|[.,]\d+)(?:[eE][-+]?\d+)?$")


def delimiter(lines: list[str]) -> tuple[str, int] | None:
    """(delimiter, columns), or None when the lines are not a table."""
    lines = [x for x in lines if x.strip() and not NOISE.match(x)][:200]
    best = None
    for d in ("\t", ";", ",", "|"):
        widths = Counter(len(r) for r in csv.reader(lines, delimiter=d))
        if not widths:
            continue
        width, n = widths.most_common(1)[0]
        if width >= 2 and n >= max(2, 0.8 * sum(widths.values())) and (best is None or (n, width) > best[0]):
            best = ((n, width), d)
    return (best[1], best[0][1]) if best else None


def read(text: str) -> tuple[pd.DataFrame, int] | None:
    """(all columns as text, lines left out). Banners, repeated headings and row counts of SQL*Plus are not rows."""
    lines = [x.replace("\x00", "") for x in text.splitlines()]
    kept = [x for x in lines if x.strip() and not NOISE.match(x)]
    found = delimiter(kept)
    if not found:
        return None
    d, width = found
    csv.field_size_limit(10_000_000)
    rows = list(csv.reader(kept, delimiter=d))
    at = next((i for i, r in enumerate(rows) if len(r) == width), None)
    if at is None:
        return None
    head = [x.strip().strip('"') for x in rows[at]]
    if any(NUMBER.match(x) for x in head):                    # no heading: the first line is data already
        head, at = [f"column {i + 1}" for i in range(width)], at - 1
    seen: Counter[str] = Counter()
    names = []
    for i, x in enumerate(head):
        x = x or f"column {i + 1}"
        seen[x.lower()] += 1
        names.append(x if seen[x.lower()] == 1 else f"{x} ({seen[x.lower()]})")
    body = [[c.strip() for c in r] for r in rows[at + 1:] if len(r) == width]
    body = [r for r in body if r != head]
    lost = sum(1 for r in rows[at + 1:] if len(r) != width)
    return pd.DataFrame(body, columns=names, dtype="object"), lost


def numbers(values: pd.Series) -> np.ndarray | None:
    """The column as numbers, or None when it holds text. Knows 1,234.5 and 1.234,5."""
    v = values.astype("str").str.strip()
    filled = v[(v != "") & (v.str.lower() != "null") & (v.str.lower() != "(null)")]
    if not len(filled) or filled.str.match(NUMBER).mean() < 0.95:
        return None
    comma = filled[filled.str.contains(",", regex=False)]
    if len(comma):
        decimal = comma.str.contains(r",(?:\d{1,2}|\d{4,})$").any() and not comma.str.contains(r",\d{3}(?:\.|,|$)").all() \
            or comma.str.contains(r"\.\d{3},").any()
        v = v.str.replace(".", "", regex=False).str.replace(",", ".", regex=False) if decimal else v.str.replace(",", "", regex=False)
    return pd.to_numeric(v, errors="coerce").to_numpy(dtype="float64")


def _ms(y: str, mo: int, d: str, h: str | None, mi: str | None, s: str | None, frac: str | None, pm: str | None) -> float:
    year = int(y) + (2000 if len(y) == 2 else 0)
    hour = int(h or 0)
    if pm:
        hour = hour % 12 + (12 if pm.upper() == "PM" else 0)
    try:
        return to_ms(datetime(year, mo, int(d), hour, int(mi or 0), int(s or 0)) + timedelta(seconds=float(f"0.{frac or 0}")))
    except ValueError:
        return np.nan


def times(name: str, values: pd.Series, order: str = "") -> tuple[np.ndarray, bool] | None:
    """(epoch ms, True when day and month could be the other way round), or None when the column holds no dates."""
    v = values.astype("str").str.strip()
    unique = [x for x in v.unique() if x and x.lower() not in ("null", "(null)")]
    if not unique:
        return None
    probe = unique[:200]

    def share(rx: re.Pattern[str]) -> float:
        return sum(1 for x in probe if rx.match(x)) / len(probe)
    got: dict[str, float] = {}
    unsure = False
    if share(ISO) >= 0.9:
        for x in unique:
            m = ISO.match(x)
            if m:
                y, mo, d, h, mi, s, f = m.groups()
                got[x] = _ms(y, int(mo), d, h, mi, s, f, None)
    elif share(ORA) >= 0.9:
        for x in unique:
            m = ORA.match(x)
            if m and m.group(2).lower() in MONTHS:
                d, mon, y, h, mi, s, f, pm = m.groups()
                got[x] = _ms(y, MONTHS[mon.lower()], d, h, mi, s, f, pm)
    elif share(SLASH) >= 0.9:
        parts = [m for m in (SLASH.match(x) for x in unique) if m]
        first, second = max(int(m.group(1)) for m in parts), max(int(m.group(2)) for m in parts)
        day_first = first > 12 or (second <= 12 and (order == "dmy" or (order != "mdy" and any("." in m.group(0)[:3] for m in parts))))
        unsure = first <= 12 and second <= 12 and not order
        for m in parts:
            a, b, y, h, mi, s, f, pm = m.groups()
            got[m.group(0)] = _ms(y, int(b if day_first else a), a if day_first else b, h, mi, s, f, pm)
    elif share(PACKED) >= 0.9 and (len(probe[0]) > 8 or re.search(r"date|time|day|dt|ts", name, re.I)):
        for x in unique:
            m = PACKED.match(x)
            if m:
                y, mo, d, h, mi, s = m.groups()
                got[x] = _ms(y, int(mo), d, h, mi, s, None, None)
    elif share(EPOCH) >= 0.95 and re.search(r"time|date|epoch|(?:^|_)ts(?:$|_)", name, re.I):
        for x in unique:
            got[x] = float(x) * (1 if len(x.split(".")[0]) == 13 else 1000)
    else:
        return None
    return np.array([got.get(x, np.nan) for x in v], dtype="float64"), unsure
