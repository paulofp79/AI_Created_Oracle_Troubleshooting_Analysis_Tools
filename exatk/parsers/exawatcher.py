"""What all ExaWatcher files share: the header, `zzz <time>` markers, and clocks without a date."""
from __future__ import annotations

import io
import re
from datetime import datetime
from functools import lru_cache
from typing import Iterator, Sequence

import numpy as np
import pandas as pd

from ..analyzers.base import SourceFile, to_ms

HEADER = re.compile(r"^\s*#\s*([^:\n]+?):[ \t]*(.*?)\s*$", re.M)
MARK = re.compile(r"^[ \t]*zzz[ \t]*<([^>\n]+)>[^\n]*\n?", re.M)
LINUX = re.compile(r"^(?:Linux\s+\S+|.*EDV Base Version)\s+\(([^)\s]+)\)", re.M)
CPUS = re.compile(r"\((\d+) CPU\)")
NAME_TIME = re.compile(r"(\d{4})_(\d\d)_(\d\d)_(\d\d)_(\d\d)_(\d\d)")
DAY = 86_400_000
FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
           "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S.%f", "%m/%d/%y %H:%M:%S")


@lru_cache(maxsize=65536)
def stamp(text: str) -> int | None:
    """A date and time as written, in epoch ms of the source clock."""
    text = text.strip()
    for fmt in FORMATS:
        try:
            return to_ms(datetime.strptime(text, fmt))
        except ValueError:
            continue
    try:
        return to_ms(datetime.fromisoformat(text))
    except ValueError:
        return None


def header(text: str) -> dict[str, str]:
    return {k.strip().lower(): v for k, v in HEADER.findall(text[:4000])}


def start_of(f: SourceFile, text: str) -> int | None:
    """When the file starts: its header, else its first marker, else its name."""
    ms = stamp(header(text).get("starting time", ""))
    if ms is None:
        m = MARK.search(text)
        ms = stamp(m.group(1)) if m else None
    if ms is None:
        n = NAME_TIME.search(f.name)
        ms = to_ms(datetime(*map(int, n.groups()))) if n else None
    return ms


def host_of(f: SourceFile, text: str) -> str:
    if f.host:
        return f.host
    m = LINUX.search(text)
    return m.group(1).split(".")[0] if m else ""


def cpus_of(text: str) -> int | None:
    m = CPUS.search(text[:200_000])
    return int(m.group(1)) if m else None


def blocks(text: str) -> Iterator[tuple[int, str]]:
    """(time, content) of every `zzz <time>` block. Blocks without a readable time are left out."""
    at: int | None = None
    pos = 0
    for m in MARK.finditer(text):
        if at is not None:
            yield at, text[pos:m.start()]
        at, pos = stamp(m.group(1)), m.end()
    if at is not None:
        yield at, text[pos:]


def clock_ms(times: Sequence[str], start: int, pm: Sequence[str] | None = None) -> np.ndarray:
    """Times without a date (`09:03:31`, with AM/PM in `pm`) as epoch ms, in file order.

    The date comes from the start of the file and moves on at midnight."""
    t = pd.Series(times, dtype="str")
    hms = t.str.split(":", expand=True).astype("int64")
    sec = (hms[0] * 3600 + hms[1] * 60 + hms[2]).to_numpy()
    if pm is not None:
        upper = pd.Series(pm, dtype="str").str.upper().to_numpy()
        hour = hms[0].to_numpy() % 12 + np.where(upper == "PM", 12, 0)
        sec = hour * 3600 + (sec % 3600)
    day0 = start - start % DAY
    first = int(sec[0]) if len(sec) else 0
    if first < (start % DAY) // 1000 - 43200:            # the file starts just before midnight, its first row after it
        day0 += DAY
    days = np.concatenate([[0], np.cumsum(np.diff(sec) < -43200)]) if len(sec) else np.zeros(0, int)
    return day0 + days * DAY + sec * 1000


def read_table(lines: Sequence[str], names: Sequence[str]) -> pd.DataFrame:
    """Rows of white-space separated values. Rows with another number of values are left out."""
    if not lines:
        return pd.DataFrame(columns=list(names))
    return pd.read_csv(io.StringIO("\n".join(lines)), sep=r"\s+", names=list(names), header=None, index_col=False,
                       on_bad_lines="skip", engine="c", low_memory=False)


def numbers(df: pd.DataFrame, cols: Sequence[str]) -> pd.DataFrame:
    """Those columns as numbers; anything unreadable (a line cut in half) becomes missing."""
    for c in cols:
        if c in df and not pd.api.types.is_float_dtype(df[c]) and not pd.api.types.is_integer_dtype(df[c]):
            df[c] = pd.to_numeric(df[c].astype("str").str.replace(",", ".", regex=False), errors="coerce")
    return df


_SIZE = {"": 1, "b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4, "p": 1024 ** 5}


def size_bytes(text: str, default: str = "") -> float | None:
    """'8.0g' -> bytes. `default` is the unit of a plain number."""
    m = re.fullmatch(r"([\d.]+)\s*([kmgtpKMGTP]?)i?[bB]?", text.strip().rstrip("+"))
    if not m:
        return None
    try:
        return float(m.group(1)) * _SIZE[(m.group(2) or default).lower()]
    except ValueError:
        return None


_BACKGROUND = re.compile(r"^(ora|asm|apx|mdb|ios|xe)_([a-z]\w{1,5}?)_(\S+)$")
_FOREGROUND = re.compile(r"^oracle([^\s_(]+)(?:_\S*)?(?:\s+\(LOCAL|\s*$)")


@lru_cache(maxsize=200_000)
def program(cmd: str) -> str:
    """A name that groups processes doing the same work: 'ora_lms3_db1' -> 'LMSn (db1)'."""
    cmd = cmd.strip()
    m = _BACKGROUND.match(cmd.split(" ")[0])
    if m:
        name = m.group(2)
        if re.fullmatch(r"p\d\w\w|pp\w\d", name):              # parallel servers p000, p00a, ppa7
            name = "Pnnn"
        else:
            name = re.sub(r"[0-9]+[a-z]?$|(?<=lms)[a-z]$", "n", name).upper().replace("N", "n") if re.search(r"\d", name) else name.upper()
        return f"{name} ({m.group(3)})"
    m = _FOREGROUND.match(cmd)
    if m:
        return f"foreground ({m.group(1)})"
    if cmd.startswith("["):
        return re.sub(r"[/:].*", "", cmd.strip("[]")).rstrip("0123456789-_") + " (kernel)"
    if cmd.startswith("tnslsnr") or "/tnslsnr" in cmd:
        return "tnslsnr"
    words = cmd.split(" ")
    base = words[0].rsplit("/", 1)[-1].rstrip(":") or words[0]
    if base in ("sh", "bash", "ksh", "perl", "python", "python3", "sudo", "su") and len(words) > 1:
        script = next((w for w in words[1:] if not w.startswith("-")), "")
        base += " " + script.rsplit("/", 1)[-1] if script else ""
    return base[:60]


def of_each_host(frames: Sequence[tuple[str, pd.DataFrame]]) -> Iterator[tuple[str, pd.DataFrame]]:
    """Frames of several files joined per host, in time order."""
    hosts: dict[str, list[pd.DataFrame]] = {}
    for host, df in frames:
        if len(df):
            hosts.setdefault(host, []).append(df)
    for host in sorted(hosts):
        yield host, pd.concat(hosts[host], ignore_index=True).sort_values("t", kind="stable", ignore_index=True)
