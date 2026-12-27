"""Listener logs: new connections by service and client, refused connections, TNS errors."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from typing import Any

import numpy as np

from ..parsers import logs
from .base import CRITICAL, INFO, WARNING, Context, Result, SourceFile, Span, clock, each_text, num
from .limits import crit, warn

# 05-AUG-2025 10:00:00 * (CONNECT_DATA=...) * (ADDRESS=...) * establish * service * 0        (or an ISO time since 12.2)
LINE = re.compile(
    r"^(?:(\d\d-[^\W\d]{3}-\d{4}) (\d\d:\d\d:\d\d)|(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)\S*) \* (\(CONNECT_DATA.*)\* *(\d+)\s*$", re.M | re.I)
TIME = re.compile(r"^(?:(\d\d-[^\W\d]{3}-\d{4}) (\d\d:\d\d:\d\d)|(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)\S*)", re.M)
ERROR = re.compile(r"^\s*(?:TNS)-0*(\d{1,5}):\s*(.*)$", re.M)
EVENT = re.compile(r"^(?:(\d\d-[^\W\d]{3}-\d{4}) (\d\d:\d\d:\d\d)|(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)\S*) \* (service_register|service_died|service_down|node_down|instance_down|stop|reload)\b([^\n]*)$", re.M | re.I)
SERVICE = re.compile(r"\((?:SERVICE_NAME|SID)\s*=\s*([^)\s]*)\s*\)", re.I)
CID = re.compile(r"\(CID\s*=(.*?\))\)", re.I)
PROGRAM, HOST, USER = (re.compile(rf"\({x}\s*=\s*([^)]*)\)", re.I) for x in ("PROGRAM", "HOST", "USER"))
ADDRESS = re.compile(r"\(ADDRESS\s*=.*?\(HOST\s*=\s*([^)\s]*)\s*\)", re.I)
VERB = re.compile(r"^\(.*\) \* (\w+)(?: \*|\s*$)", re.S)
MAX_ROWS = 50_000


def name_of(f: SourceFile) -> str:
    """Listener logs carry no host name; the folder of the ADR does: diag/tnslsnr/<host>/<listener>/trace."""
    parts = PurePosixPath(f.name).parts
    if "tnslsnr" in parts and parts.index("tnslsnr") + 1 < len(parts) - 1:
        return parts[parts.index("tnslsnr") + 1]
    return f.host


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    lo, hi = logs.wanted(ctx)
    opened: dict[tuple[str, str], list[int]] = defaultdict(list)            # (host, service) -> times
    failed: dict[tuple[str, str], list[int]] = defaultdict(list)            # (host, code) -> times
    clients: Counter[tuple[str, str, str, str, str]] = Counter()
    client_bad: Counter[tuple[str, str, str, str, str]] = Counter()
    client_seen: dict[tuple[str, str, str, str, str], list[int]] = {}
    service_bad: Counter[tuple[str, str]] = Counter()
    sources: dict[tuple[str, str], set[str]] = defaultdict(set)
    notes: dict[tuple[str, str], str] = {}
    bad_rows: list[list[Any]] = []
    changes: list[list[Any]] = []
    covered: dict[str, list[int]] = {}
    alone: dict[tuple[str, str], list[int]] = defaultdict(list)
    outside = 0
    for f, raw in each_text(files, ctx, res):
        text = logs.plain(raw)
        del raw
        host, n = name_of(f), 0
        window = covered.setdefault(host, [])
        ends: list[int] = []
        for m in LINE.finditer(text):
            d1, c1, d2, c2, what, code = m.groups()
            t = logs.time_ms(d1 or d2, c1 or c2)
            if t is None:
                continue
            n += 1
            if not lo <= t <= hi:
                outside += 1
                continue
            ends.append(t)
            v = VERB.match(what)
            if v and v.group(1).lower() not in ("establish", "handoff"):     # status, services, version: asked by lsnrctl, not a client
                continue
            s = SERVICE.search(what)
            service = (s.group(1) if s else "") or "(no service)"
            cid = CID.search(what)
            part = cid.group(1) if cid else ""
            prog, chost, user = (rx.search(part) for rx in (PROGRAM, HOST, USER))
            address = ADDRESS.search(what)
            ip = address.group(1) if address else ""
            program = re.split(r"[\\/]", prog.group(1).strip())[-1] if prog else ""
            key = (host, ip, chost.group(1).strip() if chost else "", program, user.group(1).strip() if user else "")
            clients[key] += 1
            seen = client_seen.get(key)
            if seen is None:
                client_seen[key] = [t, t]
            else:
                seen[0], seen[1] = min(seen[0], t), max(seen[1], t)
            sources[host, service].add(ip or key[2])
            opened[host, service].append(t)
            if code != "0":
                name = f"TNS-{int(code)}"
                failed[host, name].append(t)
                client_bad[key] += 1
                service_bad[host, service] += 1
                if len(bad_rows) < MAX_ROWS:
                    bad_rows.append([t, host, name, logs.explain(name)[1], service, ip or key[2], program, key[4]])
        # errors on lines of their own: they belong to the time above them. Those that repeat the code of a refused
        # connection are counted once, with the connection
        marks = [(m.start(), logs.time_ms(m.group(1) or m.group(3), m.group(2) or m.group(4))) for m in TIME.finditer(text)]
        pos, at = np.array([p for p, _ in marks], "int64"), [t for _, t in marks]
        ends += [t for t in at if t is not None and lo <= t <= hi]
        for m in ERROR.finditer(text):
            i = int(np.searchsorted(pos, m.start(), "right")) - 1
            t = at[i] if i >= 0 else None
            if t is None or not lo <= t <= hi:
                continue
            name = f"TNS-{int(m.group(1))}"
            notes.setdefault((host, name), m.group(2).strip())
            alone[host, name].append(t)
        for m in EVENT.finditer(text):
            t = logs.time_ms(m.group(1) or m.group(3), m.group(2) or m.group(4))
            if t is not None and lo <= t <= hi and len(changes) < MAX_ROWS:
                changes.append([t, host, m.group(5).lower(), re.sub(r"\s*\*\s*0\s*$", "", m.group(6)).strip(" *")[:300]])
        if ends:
            window += [min(ends), max(ends)]
        if not n and not ends:
            res.warn(f"{f.name}: no listener entries" + (" in the period under Options." if lo > -np.inf or hi < np.inf else " found."))
    covered = {h: w for h, w in covered.items() if w}
    if not covered:
        return res
    for (host, name), ts in alone.items():
        extra = Counter(ts) - Counter(failed.get((host, name), []))
        failed[host, name] += list(extra.elements())
    failed = {k: v for k, v in failed.items() if v}
    total, refused = sum(len(v) for v in opened.values()), sum(client_bad.values())
    rows = []
    for host, w in covered.items():
        first, last = min(w), max(w)
        step = logs.step_for(first, last)
        axis = logs.grid(first, last, step)
        per = 60_000 / step                                          # every chart in connections per minute, whatever the step
        note = "" if step == 60_000 else f", average {logs.step_name(step).replace('per ', 'over ')}"
        mine = {s: ts for (h, s), ts in opened.items() if h == host}
        everything = [t for ts in mine.values() for t in ts]
        if everything:
            res.add("rate", f"New connections{note}", "/min", axis, logs.counts(everything, axis, step) * per, "all services", host, True, floor=10)
            res.add("rate_s", "New connections", "per second", axis, logs.counts(everything, axis, step) / (step / 1000), "", host, floor=1)
        for s, ts in sorted(mine.items(), key=lambda kv: -len(kv[1]))[:60]:
            n = logs.counts(ts, axis, step) * per
            res.add("rate", f"New connections{note}", "/min", axis, n, s, host, floor=10)
            k = int(np.argmax(n))
            rows.append([host, s, len(ts), service_bad[host, s], 100 * service_bad[host, s] / len(ts), len(ts) / max((last - first) / 60_000, 1), float(n[k]), int(axis[k]), len(sources[host, s])])
        for (h, code), ts in failed.items():
            if h == host:
                res.add("failed", f"Errors {logs.step_name(step)}", "", axis, logs.counts(ts, axis, step), code, host, floor=2)
    if outside:
        res.warn(f"{num(outside)} connections are outside the period under Options and not counted.")

    res.check("rate_s", "Many new connections", warn("lsnr.rate"), crit("lsnr.rate"),
              "Every connection starts a server process, which costs CPU and memory. The table of clients shows who opens them: use a connection pool, and keep its minimum equal to its maximum.", min_samples=2)
    for (host, code), ts in sorted(failed.items(), key=lambda kv: -len(kv[1])):
        sev, title, meaning, advice = logs.explain(code)
        if sev == INFO:
            continue
        ts = np.array(sorted(ts))
        # single refused connections are daily life; a share of the traffic, or a full instance, is not
        share = 100 * len(ts) / max(sum(len(v) for (h, _), v in opened.items() if h == host), 1)
        if sev == WARNING and len(ts) < 5 and share < warn("lsnr.failed"):
            sev = INFO
        elif sev == WARNING and share >= (crit("lsnr.failed") or 100) and len(ts) >= 50:
            sev = CRITICAL
        spans = [Span(int(x[0]), int(x[-1]), len(x), int(x[0])) for x in np.split(ts, np.flatnonzero(np.diff(ts) > 300_000) + 1)]
        text = meaning or notes.get((host, code), "")
        who = Counter((r[5], r[4]) for r in bad_rows if r[1] == host and r[2] == code).most_common(1)
        res.finding(sev, f"{title or 'Listener error'} ({code})", f"{text} {num(len(ts))} time{'s' if len(ts) != 1 else ''}, first {clock(int(ts[0]))}, last {clock(int(ts[-1]))}."
                    + (f" Most from {who[0][0][0] or 'an unknown client'} for {who[0][0][1]} ({num(who[0][1])})." if who else ""), advice, host, code, "failed", spans)
    top = clients.most_common(1)
    if top and total >= 1000 and top[0][1] > total / 2:
        k, n = top[0]
        res.finding(INFO, "One client opens most of the connections", f"{k[1] or k[2]} ({k[3] or 'unknown program'}, user {k[4] or 'unknown'}) opened {num(n)} of {num(total)}.",
                    "Check that this application keeps its connections.", k[0], k[1] or k[2], "rate")

    res.kpi("Connections", num(total), f"{len({s for _, s in opened})} services, {len({(k[1], k[2]) for k in clients})} clients")
    peak = max((s for s in res.of("rate") if s.entity == "all services"), key=lambda s: float(np.max(s.v)), default=None)
    if peak is not None:
        k = int(np.argmax(peak.v))
        res.kpi("Busiest minute" if "average" not in peak.label else "Busiest period", f"{num(float(peak.v[k]))}/min", clock(int(peak.t[k])))
    res.kpi("Refused", num(refused), f"{num(100 * refused / total, 2)}% of all connections" if total else "", "critical" if total and 100 * refused / total >= warn("lsnr.failed") else "")
    res.card("chart", "New connections", "By service, counted when they are opened.", metrics=["rate"])
    res.card("chart", "Refused connections and errors", "", metrics=["failed"], height="h260")
    many = len(covered) > 1
    host_col = [("host", "Host")] if many else []

    def cut(table: list[list[Any]], i: int = 0) -> list[list[Any]]:
        return table if many else [r[:i] + r[i + 1:] for r in table]
    res.table("services", "Services", [*host_col, ("service", "Service"), ("n", "Connections", "int"), ("bad", "Refused", "int"), ("share", "Refused share", "pct"), ("avg", "Average per min", "num"),
              ("peak", "Highest per min", "num"), ("at", "At", "time"), ("clients", "Clients", "int")], cut(sorted(rows, key=lambda r: -r[2])), fixed=True)
    res.table("clients", "Clients", [*host_col, ("ip", "Address"), ("client", "Client host"), ("program", "Program"), ("user", "User"), ("n", "Connections", "int"), ("bad", "Refused", "int"), ("first", "First", "time"), ("last", "Last", "time")],
              cut([[*k, n, client_bad[k], *client_seen[k]] for k, n in clients.most_common(MAX_ROWS)]), "Who opens the connections. Most first.", fixed=True)
    if bad_rows:
        res.table("refused", "Refused connections", [("t", "Time", "time"), *host_col, ("code", "Code"), ("title", "What it is"), ("service", "Service"), ("ip", "Client"), ("program", "Program"), ("user", "User")],
                  cut(sorted(bad_rows, key=lambda r: -r[0]), 1))
    if changes:
        res.table("changes", "Listener events", [("t", "Time", "time"), *host_col, ("event", "Event"), ("text", "Details", "wrap")], cut(sorted(changes, key=lambda r: -r[0]), 1), "Registrations, services that went away, stops and reloads.")
    return res
