"""What alert and listener logs share: clocks, the XML form of ADR (log.xml), and counts per time step."""
from __future__ import annotations

import html
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from ..analyzers.base import Context, to_ms
from .exawatcher import stamp

# English, Portuguese and Spanish abbreviations: the listener writes the month in the language of its session
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
          "fev": 2, "abr": 4, "mai": 5, "ago": 8, "set": 9, "out": 10, "dez": 12, "ene": 1, "dic": 12}
DAY = 86_400_000
XML = re.compile(r"<msg time='([^']+)'([^>]*)>(.*?)</msg>", re.S)
TXT = re.compile(r"<txt>(.*?)</txt>", re.S)


@lru_cache(maxsize=4096)
def day_ms(day: str) -> int | None:
    """'05-AUG-2025' or '2025-08-05' in epoch ms."""
    from datetime import datetime
    a, b, c = day.split("-")
    try:
        return to_ms(datetime(int(a), int(b), int(c)) if len(a) == 4 else datetime(int(c), MONTHS[b.lower()], int(a)))
    except (KeyError, ValueError):
        return None


@lru_cache(maxsize=200_000)
def time_ms(day: str, clock: str) -> int | None:
    """Day and 'HH:MM:SS', by hand: a log has millions of them and strptime is ten times slower."""
    d = day_ms(day)
    if d is None:
        return None
    return d + (int(clock[:2]) * 3600 + int(clock[3:5]) * 60 + int(clock[6:8])) * 1000


def plain(text: str) -> str:
    """ADR writes the same log as XML (log.xml). Give it back as the text log."""
    if "<msg time='" not in text[:4000]:
        return text
    out = []
    for when, _, body in XML.findall(text):
        m = TXT.search(body)
        if m:
            out.append(f"{when}\n{html.unescape(m.group(1)).strip()}\n")
    return "".join(out)


def wanted(ctx: Context) -> tuple[float, float]:
    """The period chosen under Options, in the clock of the file."""
    a, b = (stamp(str(ctx.params.get(k) or "").replace("T", " ")) or stamp(f"{ctx.params.get(k) or ''}:00") for k in ("from", "until"))
    return (-np.inf if a is None else a, np.inf if b is None else b)


def step_for(start: float, end: float, longest: int = 3000) -> int:
    """Length of a counting step, so that the chart has at most `longest` points."""
    for m in (1, 5, 10, 30, 60, 360, 1440):
        if (end - start) / (m * 60_000) <= longest:
            return m * 60_000
    return 1440 * 60_000


def step_name(step: int) -> str:
    return {60_000: "per minute", 3_600_000: "per hour", DAY: "per day"}.get(step, f"per {step // 60_000} min" if step < 3_600_000 else f"per {step // 3_600_000} h")


def grid(start: float, end: float, step: int) -> np.ndarray:
    return np.arange(int(start // step), int(end // step) + 1, dtype="int64") * step


def counts(times: Any, axis: np.ndarray, step: int) -> np.ndarray:
    """How many of `times` fall into each step. A log is complete between its first and last line, so 0 means none."""
    if not len(axis):
        return np.zeros(0)
    at = (np.asarray(times, dtype="int64") // step - axis[0] // step)
    return np.bincount(at[(at >= 0) & (at < len(axis))], minlength=len(axis)).astype("float64")


@lru_cache(maxsize=1)
def knowledge() -> dict[str, list[str]]:
    """Error code -> [severity, title, meaning, what to do]."""
    return json.loads((Path(__file__).parent.parent / "analyzers" / "oracle_errors.json").read_text(encoding="utf-8"))


def explain(code: str) -> list[str]:
    """`code` like ORA-1555 (no leading zeros)."""
    known = knowledge().get(code)
    if known:
        return known
    family, _, n = code.partition("-")
    if family == "ORA" and n.isdigit() and 470 <= int(n) <= 496:
        return ["critical", "A background process ended", "A background process ended with an error. The instance usually goes down with it.",
                "Read the trace file of that process and the alert log of the other instances for the same minute."]
    if family == "CRS":
        return ["info", "", "Clusterware message.", ""]
    return ["warning", "", "", f"Run `oerr {family.lower()} {n}` on a database host for its meaning."]
