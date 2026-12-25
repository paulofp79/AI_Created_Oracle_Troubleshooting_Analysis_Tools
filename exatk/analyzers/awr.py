"""AWR of one database and period: load, waits, SQL, active sessions and segments, and a comparison with another period."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

import numpy as np

from ..awr import history as H
from ..awr.oracle import connect
from ..awr.transfer import DataUnavailable, Repository, query_ledger_sql
from . import limits
from .base import INFO, WARNING, Context, Result, Series, clock, from_ms, num, to_ms

STEPS = 9
LOAD = {  # statistic -> (metric, label, unit, divisor)
    "execute count": ("execs", "Executions", "/s", 1), "user calls": ("calls", "User calls", "/s", 1),
    "user commits": ("commits", "Commits", "/s", 1), "session logical reads": ("lio", "Logical reads", "blocks/s", 1),
    "physical read total bytes": ("pread", "Physical reads", "MB/s", 1e6), "physical write total bytes": ("pwrite", "Physical writes", "MB/s", 1e6),
    "cell physical IO interconnect bytes": ("cellio", "Traffic between cells and database", "MB/s", 1e6),
    "redo size": ("redo", "Redo", "MB/s", 1e6), "parse count (hard)": ("hard", "Hard parses", "/s", 1),
    "gc cr blocks received": ("gccr", "GC CR blocks received", "blocks/s", 1), "gc current blocks received": ("gccur", "GC current blocks received", "blocks/s", 1),
    "logons cumulative": ("logons", "Logons", "/s", 1)}
MIN_WAITS = 100                    # an average over fewer waits is not judged


def period(ctx: Context) -> tuple[int, Any, Any, int | None]:
    p = ctx.params
    if not str(p.get("dbid") or "").strip().isdigit():
        raise DataUnavailable("Choose a database first.")
    context = str(p.get("context") if p.get("context") is not None else "").strip()
    return int(p["dbid"]), H.parse_time(p.get("start")), H.parse_time(p.get("end")), int(context) if context.lstrip("-").isdigit() else None


def ledger_card(res: Result, repo: Repository) -> None:
    res.extras["sql"] = {"text": query_ledger_sql(repo.ledger)}
    res.card("code", "The queries of this page", "Run them in SQL*Plus or SQLcl on the same database to check a number.", extra="sql", file="queries.sql")


def spans_from(res: Result, step: float) -> None:
    """AWR values belong to the interval that ends at their time: findings start one interval earlier."""
    for f in res.findings:
        if f["t_from"] is not None and f["spans"]:
            f["spans"] = [[int(a - step), b] for a, b in f["spans"]]
            f["t_from"] = int(f["t_from"] - step)


class Period:
    """Everything read for one period."""

    def __init__(self, repo: Repository, win: H.Window, events: list[str], count: int):
        self.win = win
        self.model = H.counters(repo, win, "Time model", "dba_hist_sys_time_model", ["DB time", "DB CPU", "background elapsed time"])
        self.stat = H.counters(repo, win, "System statistics", "dba_hist_sysstat", list(LOAD))
        self.events = H.top_events(repo, win, count, events)
        self.sql = H.top_sql(repo, win, max(count, 25))
        self.db_time = self.model.total("DB time") / 1e6

    def per_second(self, name: str) -> float:
        return self.stat.total(name) / max(self.win.elapsed(), 1) * len(self.win.intervals)

    def event(self, name: str) -> tuple[float, float]:
        """(waits, seconds) of foreground sessions."""
        return self.events.total(name, 0), self.events.total(name, 1) / 1e6

    def together(self, name: str) -> tuple[np.ndarray, np.ndarray]:
        """(time, average ms) of an event over all instances, per snapshot."""
        waits, micros = defaultdict(float), defaultdict(float)
        for inst, ivs in self.win.intervals.items():
            for iv, row in zip(ivs, self.events.delta(name, inst)[2]):
                if not np.isnan(row[0]):
                    waits[iv.snap] += row[0]
                    micros[iv.snap] += row[1]
        t = sorted(self.win.snaps)
        return np.array([self.win.snaps[s] for s in t]), np.array([micros[s] / waits[s] / 1000 if waits[s] else np.nan for s in t])

    def active(self) -> tuple[np.ndarray, np.ndarray]:
        out = defaultdict(float)
        for inst, ivs in self.win.intervals.items():
            for iv, row in zip(ivs, self.model.delta("DB time", inst)[2]):
                out[iv.snap] += row[0] / 1e6 / iv.seconds
        t = sorted(self.win.snaps)
        return np.array([self.win.snaps[s] for s in t]), np.array([out[s] for s in t])


def analyze(files: list, ctx: Context) -> Result:
    res = Result()
    dbid, start, end, context = period(ctx)
    count = int(min(max(ctx.number("top", 15), 5), 50))
    extra = [x.strip() for x in str(ctx.params.get("events") or "").split(",") if x.strip()][:20]
    before = H.parse_time(ctx.params["compare"]) if ctx.params.get("compare") else None
    with connect(ctx.login) as conn:
        repo = Repository(conn)
        win = H.window(repo, dbid, start, end, context)
        hosts, who = H.host_names(repo, win)
        ctx.progress(1, "snapshots")
        now = Period(repo, win, extra, count)
        ctx.progress(4, "load, waits and SQL")
        os_ = H.counters(repo, win, "Host CPU", "dba_hist_osstat", ["NUM_CPUS", "BUSY_TIME", "IDLE_TIME"])
        ash, ash_step = H.ash_classes(repo, win)
        ctx.progress(5, "active session history")
        ranked = sorted((e for e in now.events.names if now.event(e)[1] > 0), key=lambda e: -now.event(e)[1])
        shown = list(dict.fromkeys([*ranked[:count], *(e for e in extra if e in now.events.names)]))
        missing = [e for e in extra if e not in now.events.names]
        behind = H.ash_sql(repo, win, list(dict.fromkeys([*ranked[:5], *extra])))
        ctx.progress(6, "SQL behind the waits")
        stats, segs = H.segments(repo, win, count)
        ctx.progress(7, "segments")
        top_ids = [r["sql_id"] for r in now.sql[:6] if r["elapsed"]]
        sql_time = H.sql_over_time(repo, win, top_ids)
        best = _behind(behind)
        texts = H.sql_texts(repo, dbid, [r["sql_id"] for r in now.sql] + [r[1] for r in best])
        ctx.progress(8, "SQL text")
        then = None
        if before is not None:
            try:
                then = Period(repo, H.window(repo, dbid, before, before + (end - start), context), shown, count)
            except DataUnavailable as exc:
                res.warn(f"No comparison: {exc}")
        ctx.progress(9, "comparison")
    if missing:
        res.warn(f"No waits of these events were recorded in the period: {', '.join(missing)}. Check the spelling.")
    for inst, t in win.restarts:
        res.finding(WARNING, "Instance restarted", f"Instance {inst} started at {clock(t)}. The interval around it has no values.", "Read the alert log of that instance around this time.", hosts.get(inst, f"instance {inst}"), t=t)
    _kpis(res, now, os_, ranked)
    _load(res, now, os_, hosts, win)
    _ash(res, ash, ash_step, hosts, win)
    _events(res, now, then, ranked, shown, hosts)
    if then is not None:
        _compare(res, now, then, ranked[:6], extra)
    _sql(res, now, then, texts, sql_time, top_ids, best)
    _segments(res, stats, segs)
    _days(res, now)
    rows = [[i, (who.get(i) or {}).get("instance_name"), (who.get(i) or {}).get("host_name"), (who.get(i) or {}).get("db_name"), len(x), x[0].start, x[-1].end,
             to_ms(H.wall(who[i]["startup_time"])) if i in who else None] for i, x in win.intervals.items()]
    res.table("instances", "Instances", [("inst", "Instance", "int"), ("name", "Name"), ("on", "Host"), ("db", "Database"), ("snaps", "Intervals", "int"),
                                         ("first", "From", "time"), ("last", "To", "time"), ("up", "Started", "time")], rows, fixed=True)
    ledger_card(res, repo)
    spans_from(res, win.step)
    return res


def _kpis(res: Result, now: Period, os_: H.Counter, ranked: list[str]) -> None:
    win = now.win
    wall_s = win.elapsed() / len(win.intervals)
    aas = now.db_time / max(wall_s, 1)
    cpus = sum(_cpus(os_, i) for i in win.intervals)
    res.kpi("Average active sessions", num(aas, 3), f"{num(now.db_time / 3600, 3)} h of DB time in {num(wall_s / 3600, 3)} h" + (f", {num(cpus)} CPUs" if cpus else ""),
            "critical" if cpus and aas >= limits.crit("awr.aas") * cpus else "warning" if cpus and aas >= limits.warn("awr.aas") * cpus else "")
    cpu = now.model.total("DB CPU") / 1e6
    res.kpi("DB CPU", f"{num(100 * cpu / now.db_time, 3)}%" if now.db_time else "–", "of DB time")
    if ranked:
        waits, secs = now.event(ranked[0])
        res.kpi("Top wait", ranked[0], f"{num(100 * secs / now.db_time, 3) if now.db_time else '–'}% of DB time, average {num(secs * 1000 / waits, 3) if waits else '–'} ms")
    res.kpi("Snapshots", num(len(win.snaps)), f"every {num(win.step / 60000, 3)} min, {len(win.intervals)} instance{'s' if len(win.intervals) > 1 else ''}")


def _cpus(os_: H.Counter, inst: int) -> float:
    at = os_.at.get(("NUM_CPUS", inst), {})
    return float(at[max(at)][0] or 0) if at else 0.0


def _load(res: Result, now: Period, os_: H.Counter, hosts: dict[int, str], win: H.Window) -> None:
    pressure = []
    for inst, host in hosts.items():
        t, secs, v = now.model.delta("DB time", inst)
        aas = v[:, 0] / 1e6 / secs
        res.add("aas", "Average active sessions", "sessions", t, aas, host=host, headline=True, floor=1)
        res.add("dbcpu", "Sessions on CPU", "sessions", t, now.model.delta("DB CPU", inst)[2][:, 0] / 1e6 / secs, host=host, floor=1)
        res.add("bg", "Background processes", "sessions", t, now.model.delta("background elapsed time", inst)[2][:, 0] / 1e6 / secs, host=host, floor=1)
        busy, idle = (os_.delta(n, inst)[2][:, 0] for n in ("BUSY_TIME", "IDLE_TIME"))
        res.add("hostcpu", "Host CPU busy", "%", t, 100 * busy / np.where(busy + idle > 0, busy + idle, np.nan), host=host, headline=True, floor=5)
        cpus = _cpus(os_, inst)
        if cpus:
            pressure.append(Series("aas", "Active sessions per CPU", "× CPUs", t, aas / cpus, "", host))
        for stat, (metric, label, unit, div) in LOAD.items():
            res.add(f"load:{metric}", label, unit, t, now.stat.delta(stat, inst)[2][:, 0] / div / secs, host=host, headline=metric == "execs", floor=1)
    cover = "Each point covers the AWR interval that ends there."
    res.card("chart", "Active sessions", f"DB time per second of time. {cover}", metrics=["aas", "dbcpu", "bg", "hostcpu"])
    res.card("chart", "Load", cover, metrics=[f"load:{m[0]}" for m in LOAD.values()])
    res.check("aas", "More active sessions than CPUs", limits.warn("awr.aas"), limits.crit("awr.aas"), "See which waits and which SQL use the DB time below.", 1, series=pressure)
    res.check("hostcpu", "Host CPU is saturated", limits.warn("awr.hostcpu"), limits.crit("awr.hostcpu"), "Compare with DB CPU: a gap means other databases or processes use the CPU.", 1)


def _ash(res: Result, rows: list[dict[str, Any]], step: int, hosts: dict[int, str], win: H.Window) -> None:
    if not rows:
        res.warn("Active session history holds no samples for this period, so the minute-by-minute view and the SQL behind each wait are missing.")
        return
    a, b, ms = to_ms(win.start), to_ms(win.end), step * 1000
    axis = np.arange(a // ms * ms, b, ms)
    by: dict[tuple[int, str], np.ndarray] = {}
    for r in rows:
        k = int((to_ms(H.wall(r["bucket"])) - axis[0]) // ms)
        if 0 <= k < len(axis) and r["instance_number"] in hosts:
            by.setdefault((r["instance_number"], r["what"]), np.zeros(len(axis)))[k] += r["samples"] * H.ASH_SECONDS / step
    # a step in which no session was active is zero; a period without any sample at all was not collected
    seen = {to_ms(H.wall(r["bucket"])) for r in rows}
    lo, hi = min(seen), max(seen)
    keep = (axis >= lo) & (axis <= hi)
    for (inst, what), v in sorted(by.items(), key=lambda x: -x[1].sum()):
        res.add("ash", "Active sessions by wait class", "sessions", axis[keep], v[keep], what, hosts[inst], floor=1)
    res.card("chart", "Active sessions by wait class", f"From active session history, every {'minute' if step == 60 else 'hour'}. It shows peaks that the averages above hide.",
             metrics=["ash"], pick="host", stack=True, top=8)


def _events(res: Result, now: Period, then: Period | None, ranked: list[str], shown: list[str], hosts: dict[int, str]) -> None:
    rows, judged, gc = [], defaultdict(list), defaultdict(lambda: [0.0, 0.0])
    for e in dict.fromkeys([*shown, *(x for x in now.events.names if f"awr.wait.{x}" in limits.LIMITS)]):
        worst = (None, None)
        background = now.event(e)[0] == 0          # only background processes wait on it, such as log file parallel write
        n, us = (2, 3) if background else (0, 1)
        if not now.events.total(e, n):
            continue
        for inst, host in hosts.items():
            t, secs, v = now.events.delta(e, inst)
            waits, micros = v[:, n], v[:, us]
            with np.errstate(divide="ignore", invalid="ignore"):
                avg = np.where(waits > 0, micros / waits / 1000, np.nan)
            sure = np.where(waits >= MIN_WAITS, avg, np.nan)
            if not np.isnan(sure).all():
                k = int(np.nanargmax(sure))
                if worst[0] is None or sure[k] > worst[0]:
                    worst = (float(sure[k]), int(t[k]))
            res.add("wait:ms", "Average wait", "ms", t, avg, e, host, floor=0.5)
            res.add("wait:aas", "Sessions waiting", "sessions", t, micros / 1e6 / secs, e, host, floor=0.5)
            res.add("wait:n", "Waits", "/s", t, waits / secs, e, host, floor=10)
            judged[e].append(Series("wait:ms", "Average wait", "ms", t, sure, e, host))
        waits, secs_ = now.events.total(e, n), now.events.total(e, us) / 1e6
        old = then.event(e) if then is not None and not background else (0, 0)
        rows.append([e, now.events.attrs[e]["wait_class"], waits, secs_, None if background or not now.db_time else 100 * secs_ / now.db_time, secs_ * 1000 / waits, worst[0], worst[1]]
                    + ([old[1], old[1] * 1000 / old[0] if old[0] else None] if then is not None else []))
    rows.sort(key=lambda r: (r[4] is None, -(r[4] or 0)))
    cols = [("event", "Event", "text"), ("class", "Class"), ("waits", "Waits", "int"), ("s", "Time (s)", "int"), ("pct", "DB time", "pct"), ("ms", "Average (ms)", "num"), ("worst", "Highest (ms)", "num"), ("at", "In the interval to", "time")]
    if then is not None:
        cols += [("olds", "Earlier: time (s)", "int"), ("oldms", "Earlier: average (ms)", "num")]
    res.table("events", "Wait events", cols, rows, "Foreground sessions, from DBA_HIST_SYSTEM_EVENT. Events without a share of DB time are waits of background processes. The highest average ignores intervals with fewer than 100 waits.", fixed=True)
    res.card("chart", "Waits over time", "Choose the sessions waiting, the average wait or the number of waits.", metrics=["wait:aas", "wait:ms", "wait:n"])
    for e, series in judged.items():
        key = f"awr.wait.{e}"
        if key in limits.LIMITS:
            res.check("wait:ms", f"Slow {e}", limits.warn(key), limits.crit(key), limits.LIMITS[key].why, 1, series=series, together=True)
    # ---- shares of the DB time
    for key, title, pick, advice in (
            ("awr.rowlock", "Sessions wait for row locks", lambda e: e == "enq: TX - row lock contention", "The application holds rows locked. Find the blocking session in active session history (BLOCKING_SESSION) and look at how long its transactions stay open."),
            ("awr.cluster", "Much DB time goes to the interconnect", lambda e: now.events.attrs[e]["wait_class"] == "Cluster", "See the segments with most GC blocks and the SQL behind the waits, then the RAC transfers. Keep the sessions that change the same blocks on one instance.")):
        chosen, shares = [e for e in now.events.names if pick(e)], []
        for inst, host in hosts.items() if chosen else ():
            t, _, db = now.model.delta("DB time", inst)
            part = np.nansum([now.events.delta(e, inst)[2][:, 1] for e in chosen], axis=0)
            with np.errstate(divide="ignore", invalid="ignore"):
                shares.append(Series("wait:aas", "Share of DB time", "%", t, np.where(db[:, 0] / 1e6 > 60, 100 * part / db[:, 0], np.nan), chosen[0] if len(chosen) == 1 else "", host))
        if shares:
            res.check("wait:aas", title, limits.warn(key), limits.crit(key), advice, 1, series=shares, together=True)
    # ---- health of the global cache
    cong, lost = [], []
    for inst, host in hosts.items():
        tot, bad, gone, t = 0.0, 0.0, 0.0, None
        for e in now.events.names:
            if not e.startswith("gc c") or not e.endswith(("2-way", "3-way", "congested", "busy", "lost")):
                continue
            t, _, v = now.events.delta(e, inst)
            v = np.nan_to_num(v[:, 0])
            tot = tot + v
            if e.endswith("congested"):
                bad = bad + v
            if e.endswith("lost"):
                gone = gone + v
        if t is None:
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            cong.append(Series("gccong", "Congested share of block transfers", "%", t, np.where(np.asarray(tot) >= MIN_WAITS * 10, 100 * bad / np.maximum(tot, 1), np.nan), "", host))
        lost.append(Series("gclost", "Lost blocks", "", t, np.zeros(len(t)) + gone, "", host))
    for s in cong:
        res.add(s.metric, s.label, s.unit, s.t, s.v, "", s.host, floor=0.5)
    if cong:
        res.card("chart", "Congested global cache transfers", "Share of transfers that waited because the LMS processes of the sender were busy.", metrics=["gccong"], height="h260")
        res.check("gccong", "Global cache transfers are congested", limits.warn("awr.congested"), limits.crit("awr.congested"), "LMS processes do not get CPU in time, or there are too few. Check CPU and run queue of the sending host, and that LMS runs in real time.", 1, series=cong, together=True)
        res.increased("gclost", "Blocks were lost on the interconnect", WARNING, "Check RoCE ports, RDS and interface errors for the same time.", limits.warn("awr.lost"), series=lost)


def _behind(rows: list[dict[str, Any]], each: int = 10) -> list[list[Any]]:
    """[event, sql_id, samples, share of the event, instances], the largest of every event."""
    total, sums, insts = defaultdict(int), defaultdict(int), defaultdict(set)
    for r in rows:
        total[r["event"]] += r["samples"]
        sums[(r["event"], r["sql_id"])] += r["samples"]
        insts[(r["event"], r["sql_id"])].add(r["instance_number"])
    out = []
    for e in sorted(total, key=lambda e: -total[e]):
        for (_, q), n in sorted(((k, n) for k, n in sums.items() if k[0] == e), key=lambda x: -x[1])[:each]:
            out.append([e, q, n, 100 * n / total[e], ", ".join(map(str, sorted(insts[(e, q)])))])
    return out


def _sql(res: Result, now: Period, then: Period | None, texts: dict[str, str], over: list[dict[str, Any]], ids: list[str], behind: list[list[Any]]) -> None:
    if not now.sql:
        res.warn("DBA_HIST_SQLSTAT holds no SQL for this period.")
        return
    old = {r["sql_id"]: r for r in then.sql} if then is not None else {}

    def each(r: dict[str, Any], key: str, div: float = 1) -> float | None:
        return float(r[key]) / div / float(r["execs"]) if r[key] is not None and r["execs"] else None
    rows = []
    for r in now.sql:
        s = {k: float(r[k] or 0) / 1e6 for k in ("elapsed", "cpu", "io", "cl_time", "app", "conc")}
        row = [r["sql_id"], 100 * s["elapsed"] / now.db_time if now.db_time else None, s["elapsed"], r["execs"], each(r, "elapsed", 1000), s["cpu"], s["io"], s["cl_time"], s["conc"] + s["app"], each(r, "gets"), each(r, "rows_out"), r["plans"], r["schema_name"], r["module"]]
        rows.append(row + ([each(old[r["sql_id"]], "elapsed", 1000) if r["sql_id"] in old else None] if then is not None else []) + [texts.get(r["sql_id"], "")])
    cols = [("sql", "SQL_ID", "sqlid"), ("pct", "DB time", "pct"), ("s", "Elapsed (s)", "int"), ("execs", "Executions", "int"), ("ms", "ms each", "num"), ("cpu", "CPU (s)", "int"), ("io", "I/O (s)", "int"), ("cl", "Cluster (s)", "int"), ("lock", "Locks (s)", "int"),
            ("gets", "Gets each", "num"), ("rows", "Rows each", "num"), ("plans", "Plans", "int"), ("schema", "Schema"), ("module", "Module")]
    if then is not None:
        cols.append(("old", "Earlier: ms each", "num"))
    res.table("sql", "SQL with most elapsed time", [*cols, ("text", "Text", "code")], rows, "Click a SQL_ID to look at it alone: plans, events, services and history.", fixed=True)
    per: dict[tuple[str, int], float] = defaultdict(float)
    for r in over:
        per[(r["sql_id"], r["snap_id"])] += float(r["elapsed"] or 0) / 1e6
    snaps = sorted(now.win.snaps)
    for q in ids:
        res.add("sql", "Sessions running it", "sessions", [now.win.snaps[s] for s in snaps], [per.get((q, s), 0.0) / now.win.seconds[s] for s in snaps], q, floor=0.5)
    res.card("chart", "Top SQL over time", "Elapsed time per second of time: how many sessions ran it on average. AWR keeps only the top SQL of each snapshot, so zero can also mean 'not in the top'.", metrics=["sql"], height="h260")
    big = rows[0]
    if big[1] is not None and big[1] >= limits.warn("awr.sql"):
        k = [per.get((big[0], s), 0.0) for s in snaps]
        res.finding(WARNING if big[1] >= limits.warn("awr.sql") else INFO, "One SQL uses much of the DB time",
                    f"{big[0]} took {num(big[1], 3)}% of the DB time: {num(big[2])} s in {num(big[3])} executions, {num(big[4])} ms each. {str(texts.get(big[0], ''))[:160]}",
                    "Open it with a click on its SQL_ID and check for a changed plan.", entity=big[0], metric="sql", t=now.win.snaps[snaps[int(np.argmax(k))]] if any(k) else None)
    if behind:
        res.table("behind", "SQL behind the waits", [("event", "Event"), ("sql", "SQL_ID", "sqlid"), ("s", "Waiting (s)", "int"), ("pct", "Of this event", "pct"), ("inst", "Instances"), ("text", "Text", "code")],
                  [[e, q, n * H.ASH_SECONDS, p, i, texts.get(q, "")] for e, q, n, p, i in behind], "From active session history: every sample stands for 10 seconds of waiting. Add events under 'Change and run again'.", fixed=True)


def _segments(res: Result, stats: list[str], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    res.table("segments", "Segments", [("owner", "Owner"), ("name", "Segment"), ("part", "Partition"), ("type", "Type"), *((c, *H.SEGMENT[c]) for c in stats)],
              [[r.get("owner"), r.get("object_name") or f"(obj# {r['obj#']})", r.get("subobject_name"), r.get("object_type"), *(r[c] for c in stats)] for r in
               sorted(rows, key=lambda r: -(r[stats[0]] or 0))], "The largest of every statistic. Click a heading to sort by it.", fixed=True)


def _days(res: Result, now: Period) -> None:
    """One row per day: load, and the waits for congested blocks."""
    days: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for inst, ivs in now.win.intervals.items():
        for stat in ("execute count", "user calls", "user commits", "redo size"):
            for iv, v in zip(ivs, now.stat.delta(stat, inst)[2][:, 0]):
                days[f"{from_ms(iv.start):%Y-%m-%d}"][stat] += 0 if np.isnan(v) else v
        for iv, v in zip(ivs, now.model.delta("DB time", inst)[2][:, 0]):
            days[f"{from_ms(iv.start):%Y-%m-%d}"]["db"] += 0 if np.isnan(v) else v / 3.6e9
        for kind in ("cr", "current"):
            name = f"gc {kind} block congested"
            for iv, v in zip(ivs, now.events.delta(name, inst)[2]):
                d = days[f"{from_ms(iv.start):%Y-%m-%d}"]
                d[f"{kind}:n"] += 0 if np.isnan(v[0]) else v[0]
                d[f"{kind}:us"] += 0 if np.isnan(v[1]) else v[1]
    rows = [[k, d["db"], d["execute count"], d["user calls"], d["user commits"], d["redo size"],
             *(x for c in ("cr", "current") for x in (d[f"{c}:n"], d[f"{c}:us"] / 1e6, d[f"{c}:us"] / d[f"{c}:n"] / 1000 if d[f"{c}:n"] else None))] for k, d in sorted(days.items())]
    res.table("days", "Per day", [("day", "Day"), ("db", "DB time (h)", "num"), ("ex", "Executions", "int"), ("calls", "User calls", "int"), ("commits", "Commits", "int"), ("redo", "Redo", "bytes"),
                                  ("crn", "CR congested: waits", "int"), ("crs", "seconds", "int"), ("crms", "ms each", "num"), ("cun", "Current congested: waits", "int"), ("cus", "seconds", "int"), ("cums", "ms each", "num")], rows,
              "The first and the last day can be part of a day.", fixed=True)


def _compare(res: Result, now: Period, then: Period, events: list[str], extra: list[str]) -> None:
    shift = to_ms(now.win.start) - to_ms(then.win.start)
    metrics = []

    def pair(key: str, label: str, unit: str, a: tuple, b: tuple) -> None:
        metrics.append(f"cmp:{key}")
        res.add(f"cmp:{key}", label, unit, a[0], a[1], "this period", aside=True)
        res.add(f"cmp:{key}", label, unit, b[0] + shift, b[1], "earlier period", aside=True)
    pair("aas", "Average active sessions, all instances", "sessions", now.active(), then.active())
    for i, e in enumerate(dict.fromkeys([*events, *extra])):
        if e in now.events.names and e in then.events.names:
            pair(f"e{i}", f"{e}: average wait", "ms", now.together(e), then.together(e))
    lasted = timedelta(milliseconds=shift)
    res.card("chart", "Two periods on one clock", f"The earlier period starts at {clock(to_ms(then.win.start))}, {lasted.days} days {lasted.seconds // 3600} h before. Its line is moved onto this period.", metrics=metrics)
    rows = [["Average active sessions", "sessions", now.db_time / max(now.win.elapsed(), 1) * len(now.win.intervals), then.db_time / max(then.win.elapsed(), 1) * len(then.win.intervals)]]
    rows += [[label, unit, now.per_second(s) / div, then.per_second(s) / div] for s, (_, label, unit, div) in LOAD.items()]
    for e in events:
        (n1, s1), (n0, s0) = now.event(e), then.event(e)
        rows += [[f"{e}: average wait", "ms", s1 * 1000 / n1 if n1 else None, s0 * 1000 / n0 if n0 else None], [f"{e}: sessions waiting", "sessions", s1 / max(now.win.elapsed(), 1) * len(now.win.intervals), s0 / max(then.win.elapsed(), 1) * len(then.win.intervals)]]
    res.table("compare", "The two periods in numbers", [("what", "What"), ("unit", "Unit"), ("now", "This period", "num"), ("then", "Earlier period", "num"), ("change", "Change", "pct")],
              [[w, u, a, b, 100 * (a / b - 1) if a is not None and b else None] for w, u, a, b in rows], "All instances together.", fixed=True)
    a, b = rows[0][2], rows[0][3]
    if b and a / b >= 1.5:
        res.finding(INFO, "More DB time than in the earlier period", f"{num(a, 3)} active sessions on average, against {num(b, 3)} before.", "See the two periods in numbers: more executions mean more work, the same executions with longer waits mean slower work.", metric="aas")
