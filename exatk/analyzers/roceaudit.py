"""Roceaudit: what `infinicheck` reported."""
from __future__ import annotations

import re

from ..parsers import exawatcher as ew
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, clock, each_text, num

BAD = re.compile(r"\b(fail(?:ed|ure|ures)?|error(?:s)?|unreachable|not reachable|down|mismatch|bad)\b", re.I)
FINE = re.compile(r"\b(no|0|zero|without)\s+(?:\w+\s+)?(?:fail\w*|errors?|mismatch\w*)\b|(?:fail\w*|errors?)\s*[:=]\s*0\b", re.I)
SKIPPED = re.compile(r"\bskipping\b|\bskipped\b", re.I)
WARN = re.compile(r"\bwarn(?:ing)?\b", re.I)


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    lines: dict[tuple[str, str], list] = {}
    runs: dict[str, dict[int, int]] = {}
    skipped: dict[str, int] = {}
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        for t, block in ew.blocks(text):
            bad = 0
            for raw in block.split("\n"):
                line = re.sub(r"\s+", " ", raw).strip(" #\t")
                if not line or re.fullmatch(r"[-=*\s]*", line):
                    continue
                kind = "skipped" if SKIPPED.search(line) else INFO
                if kind == INFO and not FINE.search(line):
                    kind = CRITICAL if BAD.search(line) else WARNING if WARN.search(line) else INFO
                bad += kind in (CRITICAL, WARNING)
                row = lines.setdefault((host, line), [kind, 0, t, t])
                row[1], row[2], row[3] = row[1] + 1, min(row[2], t), max(row[3], t)
            runs.setdefault(host, {})[t] = bad
            skipped[host] = skipped.get(host, 0) + bool(SKIPPED.search(block))
    if not runs:
        res.warn("No audit found.")
        return res
    for host, s in runs.items():
        t = sorted(s)
        res.add("problems", "Problem lines per audit", "", t, [s[x] for x in t], host=host, headline=any(s.values()))
        if skipped[host] == len(t):
            res.warn(f"{host or 'This host'} is a virtual machine or was not checked: infinicheck skipped every one of its {len(t)} audits, so these files say nothing about the network.")
        hits = [(line, r) for (h, line), r in lines.items() if h == host and r[0] in (CRITICAL, WARNING)]
        if hits:
            hits.sort(key=lambda x: (x[1][0] != CRITICAL, -x[1][1]))
            line, r = hits[0]
            res.finding(r[0], "infinicheck reported problems", f"'{line[:160]}' in {num(r[1])} audit(s), first at {clock(r[2])}." + (f" {len(hits) - 1} other line(s) too." if len(hits) > 1 else ""), "Run infinicheck by hand as root for the full output.", host, metric="problems", t=r[2])
        res.kpi(f"Audits {host}".strip(), num(len(t)), f"{num(skipped[host])} skipped" if skipped[host] else "")
    rows = [[h, "" if r[0] == "skipped" else r[0], line, r[1], r[2], r[3]] for (h, line), r in lines.items()]
    rows.sort(key=lambda r: ({CRITICAL: 0, WARNING: 1}.get(r[1], 2), -r[3]))
    res.table("lines", "What the audits said", [("host", "Host"), ("sev", "Weight", "sev"), ("line", "Line", "wrap"), ("n", "Times", "int"), ("first", "First", "time"), ("last", "Last", "time")], rows, fixed=True)
    if any(any(s.values()) for s in runs.values()):
        res.card("chart", "Problem lines per audit", "", metrics=["problems"], height="h260")
    return res
