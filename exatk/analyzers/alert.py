"""Alert logs of databases, ASM and clusterware: errors by code, instance and cluster events, log switches."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

import numpy as np

from ..parsers import logs
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, Span, clock, each_text, num
from .limits import crit, warn

STAMP = re.compile(
    r"^(?:(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:[.,]\d+)?[ ]?(Z\b|[+-]\d\d:\d\d)?"
    r"|(?:[A-Z][a-z]{2}) ([A-Z][a-z]{2}) +(\d\d?) (\d\d:\d\d:\d\d)(?: [A-Z]{2,5})? (\d{4}))", re.M)
CODE = re.compile(r"\b(ORA|CRS|TNS)-0*(\d{1,5})\b")
ARG = re.compile(r"\[([^\]\n]*)\]")
SWITCH = re.compile(r"Thread (\d+) advanced to log sequence")
CHANGE = re.compile(r"ALTER SYSTEM (?:SET|RESET) [^\n]+")
NODE = re.compile(r"^Node name:\s*(\S+)", re.M)
LEVEL = {CRITICAL: 0, WARNING: 1, INFO: 2}
MAX_ROWS, MAX_TEXT = 100_000, 1500

# text without an error code -> [severity, title, meaning, advice]. Searched as plain text: fast on any size of log
PHRASES: dict[str, tuple[str, str, str, str]] = {
    "Checkpoint not complete": (WARNING, "Checkpoint not complete", "The next redo log was still needed for recovery, so every change waited.", "Add or enlarge redo logs. If they are large enough, the database writer is too slow: look at write latency."),
    "All online logs need archiving": (CRITICAL, "All redo logs wait for the archiver", "No redo log is free, so changes stop.", "Free the archive destination or the recovery area."),
    "Starting ORACLE instance": (INFO, "Instance started", "", ""),
    "Shutting down instance": (INFO, "Instance shut down", "", ""),
    "Shutting down ORACLE instance": (INFO, "Instance shut down", "", ""),
    "terminating the instance": (CRITICAL, "Instance terminated", "A process ended the whole instance.", "The error on that line, or the first error before it, is the reason."),
    "Instance terminated by": (CRITICAL, "Instance terminated", "A process ended the whole instance.", "The error on that line, or the first error before it, is the reason."),
    "Received an instance abort message": (CRITICAL, "Another instance ended this one", "The cluster decided to remove this instance.", "Compare CPU, memory and interconnect of both nodes in the minutes before."),
    "IPC Send timeout": (CRITICAL, "Interconnect message without answer", "A message to another instance got no reply. Evictions start like this.", "Check RoCE ports, RDS probes and CPU starvation on both nodes for the same minute."),
    "Evicting instance": (CRITICAL, "Instance evicted", "This instance asked for the removal of another one.", "Compare CPU, memory and interconnect of both nodes in the minutes before."),
    "Reconfiguration started": (INFO, "Cluster reconfiguration", "An instance joined or left. Blocks are not available for a moment.", ""),
    "Communications reconfiguration": (WARNING, "Interconnect reconfiguration", "Instances lost contact with each other.", "Check the RoCE ports and the RDS probes for the same minute."),
    "Global Enqueue Services Deadlock detected": (WARNING, "Deadlock between instances", "Sessions of several instances waited for each other.", "The LMD trace file shows the statements."),
    "Heavy swapping observed": (CRITICAL, "The database saw heavy swapping", "The host wrote memory to disk.", "See the Memory and VMStat pages for the same minutes."),
    "PMON failed to acquire latch": (CRITICAL, "PMON could not clean up", "A latch was held for a long time. The instance is close to a hang.", "Take a hang analysis and system state if it happens again."),
    "WAITED TOO LONG FOR A ROW CACHE ENQUEUE LOCK": (CRITICAL, "Dictionary cache lock held too long", "Sessions waited minutes for a row cache lock.", "The trace file names the holder. DDL and very frequent sequences without cache are usual causes."),
    "has not moved for": (WARNING, "A RAC process stood still", "A process the cluster depends on made no progress.", "Check CPU starvation, swapping and I/O at that minute."),
    "DIA0 Critical Database Process Blocked": (CRITICAL, "A critical process is blocked", "The hang manager found a background process that waits for a session.", "The trace file of DIA0 shows the chain."),
    "Corrupt block relative dba": (CRITICAL, "Corrupt block", "A block failed its check when it was read.", "Check V$DATABASE_BLOCK_CORRUPTION and use RMAN block recovery."),
    "WARNING: Read Failed": (CRITICAL, "ASM read failed", "A read from a disk returned an error.", "Check the disk in the message and the cell behind it."),
    "WARNING: Write Failed": (CRITICAL, "ASM write failed", "A write to a disk returned an error.", "Check the disk in the message and the cell behind it."),
    "is now being offlined": (WARNING, "ASM takes a disk offline", "The disk group runs with less redundancy until the disk is back.", "Check the cell behind the disk. Watch DISK_REPAIR_TIME."),
}


def instance_of(f: SourceFile, text: str) -> str:
    """The instance is in the file name (alert_DB1.log); for log.xml it is a folder of the path."""
    parts = PurePosixPath(f.name).parts
    m = re.search(r"alert_([^/]+?)\.(?:log|xml)", parts[-1], re.I)
    if m:
        return m.group(1)
    for i, p in enumerate(parts):
        if p in ("alert", "trace") and i:
            return parts[i - 1]
    m = NODE.search(text[:200_000])
    return f.host or (m.group(1).split(".")[0] if m else "")


def entries(text: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, Counter[str]]:
    """(time, start of the text, end of the text) of every entry, and the time zones seen.

    An entry is a line with a time and everything up to the next one, so a line without its own time keeps the right one."""
    t, a, b, zones = [], [], [], Counter()
    for m in STAMP.finditer(text):
        day, hms, zone, mon, dom, hms2, year = m.groups()
        ms = logs.time_ms(day, hms) if day else logs.time_ms(f"{dom}-{mon}-{year}", hms2)
        if ms is None:
            continue
        if zone:
            zones[zone] += 1
        t.append(ms)
        a.append(m.end())
        b.append(m.start())
    return np.array(t, "int64"), np.array(a, "int64"), np.array([*b[1:], len(text)] if b else [], "int64"), zones


def _group(code: str, line: str) -> str:
    """ORA-600 and ORA-7445 are different problems for each first argument."""
    if code in ("ORA-600", "ORA-7445", "ORA-700"):
        m = ARG.search(line)
        return f"{code} [{m.group(1).split('()')[0][:60]}]" if m and m.group(1) else code
    return code


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    lo, hi = logs.wanted(ctx)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    events: list[list[Any]] = []
    everything: list[list[Any]] = []
    settings: list[list[Any]] = []
    switches: dict[tuple[str, str], list[int]] = {}
    covered: dict[str, list[tuple[int, int]]] = {}
    zones: Counter[str] = Counter()
    restarts: dict[str, list[tuple[int, str]]] = {}
    seen_entries: set[tuple[str, int, int]] = set()
    total, dropped = 0, 0
    for f, raw in each_text(files, ctx, res):
        text = logs.plain(raw)
        del raw
        inst = instance_of(f, text)
        t, a, b, z = entries(text)
        if not len(t):
            res.warn(f"{f.name}: no line with a time was found.")
            continue
        zones.update(z)
        keep = (t >= lo) & (t <= hi)
        if not keep.any():
            res.warn(f"{f.name}: nothing between the times under Options (the file covers {clock(int(t.min()))} to {clock(int(t.max()))}).")
            continue
        total += int(keep.sum())
        covered.setdefault(inst, []).append((int(t[keep].min()), int(t[keep].max())))

        def entry_of(pos: int) -> int:
            """The entry a position belongs to, or -1 when it is before the first time or outside the chosen period."""
            i = int(np.searchsorted(a, pos, "right")) - 1
            return i if i >= 0 and pos < b[i] and keep[i] else -1

        found: dict[int, dict[str, tuple[str, str]]] = {}      # entry -> group -> (code or phrase, line)
        for m in CODE.finditer(text):
            i = entry_of(m.start())
            if i < 0:
                continue
            code = f"{m.group(1)}-{m.group(2)}"
            start = text.rfind("\n", 0, m.start()) + 1
            end = text.find("\n", m.end())
            line = text[start:end if end > 0 else len(text)].strip()
            found.setdefault(i, {}).setdefault(_group(code, line), (code, line))
        for phrase in PHRASES:
            pos = text.find(phrase)
            while pos >= 0:
                i = entry_of(pos)
                if i >= 0:
                    start, end = text.rfind("\n", 0, pos) + 1, text.find("\n", pos)
                    found.setdefault(i, {}).setdefault(PHRASES[phrase][1], (phrase, text[start:end if end > 0 else len(text)].strip()))
                pos = text.find(phrase, pos + len(phrase))
        for m in SWITCH.finditer(text):
            i = entry_of(m.start())
            if i >= 0:
                switches.setdefault((inst, m.group(1)), []).append(int(t[i]))
        for m in CHANGE.finditer(text):
            i = entry_of(m.start())
            if i >= 0:
                settings.append([int(t[i]), inst, m.group(0).strip()[:MAX_TEXT]])

        for i, hits in sorted(found.items()):
            when, body = int(t[i]), text[a[i]:b[i]].strip()
            mark = (inst, when, hash(body))
            if mark in seen_entries:                           # the same part of the log uploaded twice, or log.xml next to alert.log
                dropped += 1
                continue
            seen_entries.add(mark)
            best = None
            for key, (what, line) in hits.items():
                sev, title, meaning, advice = PHRASES[what] if what in PHRASES else logs.explain(what)
                if what.startswith("CRS-") and not title:
                    continue
                g = groups.setdefault((key, inst), {"sev": sev, "title": title, "meaning": meaning, "advice": advice, "example": line, "times": [], "code": what if what not in PHRASES else ""})
                g["times"].append(when)
                if best is None or LEVEL[sev] < LEVEL[best[0]]:
                    best = (sev, key if what not in PHRASES else "", title)
                if title in ("Instance started", "Instance shut down", "Instance terminated", "Another instance ended this one"):
                    restarts.setdefault(inst, []).append((when, title))
            if best:
                events.append([when, inst, best[0], best[1], best[2], body[:MAX_TEXT]])
        for i in np.flatnonzero(keep):
            body = text[a[i]:min(b[i], a[i] + MAX_TEXT)].strip()
            if body:
                everything.append([int(t[i]), inst, body])
        if len(everything) > 2 * MAX_ROWS:
            everything = sorted(everything, key=lambda r: r[0])[-MAX_ROWS:]

    if not covered:
        return res
    if dropped:
        res.warn(f"{num(dropped)} entries were in more than one file and are counted once.")
    if len(zones) > 1:
        res.warn(f"The logs use several time zones ({', '.join(z for z, _ in zones.most_common(4))}). Every time is shown as it is written, so compare instances with care.")
    first, last = min(x for c in covered.values() for x, _ in c), max(x for c in covered.values() for _, x in c)
    step = logs.step_for(first, last)

    # ---- numbers over time. Between the first and the last line of a log, no entry means none happened
    by_inst: dict[str, dict[str, list[int]]] = {}
    for (key, inst), g in groups.items():
        by_inst.setdefault(inst, {})[key] = g["times"]
    for inst, spans in covered.items():
        axis = logs.grid(min(x for x, _ in spans), max(x for _, x in spans), step)
        mine = by_inst.get(inst, {})
        serious = [x for k, ts in mine.items() if groups[k, inst]["sev"] != INFO for x in ts]
        res.add("errors", f"Problems {logs.step_name(step)}", "", axis, logs.counts(serious, axis, step), host=inst, headline=bool(serious), floor=2)
        for key, ts in sorted(mine.items(), key=lambda kv: (LEVEL[groups[kv[0], inst]["sev"]], -len(kv[1])))[:40]:
            res.add("code", f"Entries {logs.step_name(step)}", "", axis, logs.counts(ts, axis, step), key, inst, floor=2)
    for (inst, thread), ts in switches.items():
        spans = covered[inst]
        axis = logs.grid(min(x for x, _ in spans), max(x for _, x in spans), 600_000)
        # how many in the hour around each point, every 10 minutes: a burst shows whatever the hour it starts in
        res.add("switch", "Log switches in an hour", "", axis, np.convolve(logs.counts(ts, axis, 600_000), np.ones(6))[3:3 + len(axis)], f"thread {thread}", inst, floor=3)

    # ---- findings: one per code and instance, the serious ones first
    ranked = sorted(groups.items(), key=lambda kv: (LEVEL[kv[1]["sev"]], -len(kv[1]["times"])))
    shown = 0
    for (key, inst), g in ranked:
        if g["sev"] == INFO or (g["sev"] == WARNING and shown >= 25):
            continue
        shown += 1
        ts = np.array(sorted(g["times"]))
        cuts = np.flatnonzero(np.diff(ts) > max(300_000, step)) + 1
        spans = [Span(int(x[0]), int(x[-1]), len(x), int(x[0])) for x in np.split(ts, cuts)]
        title = g["title"] or key
        detail = f"{g['meaning']} " if g["meaning"] else ""
        detail += f"{key if g['code'] else ''}{': ' if g['code'] else ''}{num(len(ts))} entr{'y' if len(ts) == 1 else 'ies'}, " + (
            f"at {clock(int(ts[0]))}." if len(ts) == 1 else f"first {clock(int(ts[0]))}, last {clock(int(ts[-1]))}.") + f" Example: {g['example'][:240]}"
        res.finding(g["sev"], title if not g["code"] or key in title else f"{title} ({key.split(' [')[0]})", detail, g["advice"], inst, "" if key == title else key, "code", spans)
    for inst, list_ in restarts.items():
        started = [x for x, what in list_ if what == "Instance started"]
        if started and not any(g["sev"] == CRITICAL for (_, i), g in groups.items() if i == inst):
            res.finding(INFO, "The instance was restarted", f"{num(len(started))} start{'s' if len(started) != 1 else ''}, last at {clock(max(started))}.",
                        "Counters and caches start from zero after a restart.", inst, spans=[Span(x, x, 1, x) for x in started])
    res.check("switch", "Redo logs switch too often", warn("alert.switch"), crit("alert.switch"),
              "Enlarge the redo logs, so that a switch comes every 10 to 20 minutes at peak load.", min_samples=2)

    # ---- page
    n = {s: sum(len(g["times"]) for g in groups.values() if g["sev"] == s) for s in (CRITICAL, WARNING)}
    res.kpi("Critical entries", num(n[CRITICAL]), f"{sum(1 for g in groups.values() if g['sev'] == CRITICAL)} kinds", "critical" if n[CRITICAL] else "ok")
    res.kpi("Warnings", num(n[WARNING]), f"{sum(1 for g in groups.values() if g['sev'] == WARNING)} kinds")
    res.kpi("Log entries", num(total), f"{clock(first)} to {clock(last)}")
    starts = sum(1 for r in restarts.values() for _, what in r if what == "Instance started")
    res.kpi("Instance starts", num(starts), ", ".join(sorted(x for x in covered if x)[:4]))
    res.table("groups", "What the log complains about", [("severity", "Severity", "sev"), ("host", "Instance"), ("code", "Code"), ("title", "What it is"), ("count", "Entries", "int"),
              ("first", "First", "time"), ("last", "Last", "time"), ("meaning", "Meaning and what to do", "wrap")],
              [[g["sev"], inst, key if g["code"] else "", g["title"], len(g["times"]), min(g["times"]), max(g["times"]), f"{g['meaning']} {g['advice']}".strip()] for (key, inst), g in ranked],
              "One row per error code. Codes that only accompany another error are marked as info.", fixed=True)
    res.card("chart", "Over time", "Choose a code, or see them together." if groups else "", metrics=["code", "errors"])
    res.card("chart", "Log switches", "In the hour around each point.", metrics=["switch"], height="h260", refs=[{"v": warn("alert.switch"), "label": "limit", "metric": "switch"}])
    events.sort(key=lambda r: (-r[0], LEVEL[r[2]]))
    res.table("events", "Entries with a problem or an event", [("t", "Time", "time"), ("host", "Instance"), ("severity", "Severity", "sev"), ("code", "Code"), ("title", "What it is"), ("text", "Text", "wrap")],
              events[:MAX_ROWS], "Newest first. The whole entry is shown, so an error keeps the lines around it.")
    if settings:
        res.table("changes", "Parameter changes", [("t", "Time", "time"), ("host", "Instance"), ("text", "Statement", "code")], sorted(settings, key=lambda r: -r[0])[:MAX_ROWS])
    everything.sort(key=lambda r: r[0])
    if total > MAX_ROWS:
        res.warn(f"The page keeps the newest {num(MAX_ROWS)} of {num(total)} log entries for reading. Findings and charts use all of them. Set 'Only from' and 'Only until' under Options to read another period.")
    res.table("log", "The whole log", [("t", "Time", "time"), ("host", "Instance"), ("text", "Text", "wrap")], everything[-MAX_ROWS:],
              "Type a word to search. The time window of the case applies.", limit=50)
    return res
