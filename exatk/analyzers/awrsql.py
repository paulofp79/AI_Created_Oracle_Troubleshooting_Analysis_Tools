"""One SQL_ID across AWR history: executions, time per execution, plans, waits, services and instances."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

import numpy as np

from ..awr import history as H
from ..awr.oracle import connect
from ..awr.transfer import DataUnavailable, Repository
from . import limits
from .awr import ledger_card, period
from .base import INFO, WARNING, Context, Result, Span, clock, num, to_ms

STEPS = 5
PARTS = (("cpu", "CPU"), ("io", "I/O"), ("cl_time", "Cluster"), ("conc", "Concurrency"), ("app", "Application"))


def analyze(files: list, ctx: Context) -> Result:
    res = Result()
    dbid, start, end, context = period(ctx)
    sql_id = str(ctx.params.get("sql_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-z]{13}", sql_id):
        raise DataUnavailable("A SQL_ID has 13 letters and digits, such as 7ws837zynp1zv.")
    only, binds = " AND sql_id = :sql_id", {"sql_id": sql_id}
    with connect(ctx.login) as conn:
        repo = Repository(conn)
        win = H.window(repo, dbid, start, end, context)
        ctx.progress(1, "snapshots")
        rows = H.sql_over_time(repo, win, [sql_id])
        text = H.sql_texts(repo, dbid, [sql_id], 3900).get(sql_id, "")
        ctx.progress(2, "statistics")
        ash, step = H.ash_classes(repo, win, "event", only, binds)
        ctx.progress(3, "active session history")
        used = repo.query("Services", f"""SELECT service_hash, instance_number, COUNT(*) samples
{H._ASH}{only}
GROUP BY service_hash, instance_number""", H.ash_binds(win, **binds))
        services = {r["service_name_hash"]: r["service_name"] for r in repo.query("Service names", """SELECT service_name_hash, service_name
FROM dba_hist_service_name
WHERE dbid = :dbid""", {"dbid": dbid})} if used else {}
        ctx.progress(4, "services")
        hosts, _ = H.host_names(repo, win)
        ctx.progress(5, "instances")
    if text:
        res.card("text", f"SQL_ID {sql_id}", rows=[["Text", text]])
    if not rows and not ash:
        res.warn(f"AWR holds nothing about {sql_id} between {start:%Y-%m-%d %H:%M} and {end:%Y-%m-%d %H:%M}. AWR keeps only the top SQL of each snapshot. Try a longer period.")
        ledger_card(res, repo)
        return res
    if rows:
        _statistics(res, rows, win)
    else:
        res.warn("DBA_HIST_SQLSTAT has no row for this SQL in the period: it was not among the top SQL of any snapshot. Only samples of active sessions are shown.")
    _samples(res, ash, step, used, services, hosts, win)
    ledger_card(res, repo)
    return res


def _statistics(res: Result, rows: list[dict[str, Any]], win: H.Window) -> None:
    keys = [*H.SQL_SUMS]
    per: dict[Any, dict[int, np.ndarray]] = defaultdict(dict)
    for r in rows:
        v = np.array([float(r[k] or 0) for k in keys])
        for plan in (r["plan_hash_value"], None):
            per[plan][r["snap_id"]] = per[plan].get(r["snap_id"], 0) + v
    at = {k: i for i, k in enumerate(keys)}

    def line(plan: Any) -> tuple[np.ndarray, np.ndarray]:
        snaps = sorted(s for s in per[plan] if s in win.snaps)
        return np.array(snaps), np.array([per[plan][s] for s in snaps]).reshape(-1, len(keys))
    plans = sorted((p for p in per if p is not None), key=lambda p: -sum(v[at["elapsed"]] for v in per[p].values()))
    table = []
    whole = line(None)[1].sum(axis=0)
    for p in plans:
        snaps, v = line(p)
        if not len(snaps):
            continue
        t, secs, ex = np.array([win.snaps[s] for s in snaps]), np.array([win.seconds[s] for s in snaps]), v[:, at["execs"]]
        name = f"plan {p}"
        with np.errstate(divide="ignore", invalid="ignore"):
            each = np.where(ex[:, None] > 0, v / ex[:, None], np.nan)
        res.add("sql:ms", "Elapsed per execution", "ms", t, each[:, at["elapsed"]] / 1000, name)
        res.add("sql:gets", "Buffer gets per execution", "", t, each[:, at["gets"]], name)
        res.add("sql:reads", "Disk reads per execution", "", t, each[:, at["reads"]], name)
        res.add("sql:rows", "Rows per execution", "", t, each[:, at["rows_out"]], name)
        res.add("sql:execs", "Executions", "/s", t, ex / secs, name)
        res.add("sql:aas", "Sessions running it", "sessions", t, v[:, at["elapsed"]] / 1e6 / secs, name, headline=p in plans[:4])
        total = v.sum(axis=0)
        n = total[at["execs"]]
        table.append([p, int(t[0]), int(t[-1]), n, total[at["elapsed"]] / 1e6, total[at["elapsed"]] / n / 1000 if n else None, total[at["cpu"]] / n / 1000 if n else None,
                      total[at["gets"]] / n if n else None, total[at["reads"]] / n if n else None, total[at["rows_out"]] / n if n else None])
    snaps, v = line(None)
    t, ex = np.array([win.snaps[s] for s in snaps]), v[:, at["execs"]]
    if len(snaps):
        with np.errstate(divide="ignore", invalid="ignore"):
            for key, label in PARTS:
                res.add(f"part:{key}", label, "ms", t, np.where(ex > 0, v[:, at[key]] / ex / 1000, np.nan))
    n = whole[at["execs"]]
    res.kpi("Elapsed", f"{num(whole[at['elapsed']] / 1e6)} s", f"{num(100 * whole[at['cpu']] / whole[at['elapsed']], 3) if whole[at['elapsed']] else '–'}% on CPU")
    res.kpi("Executions", num(n), f"{num(whole[at['elapsed']] / n / 1000, 4)} ms each" if n else "none finished in the period")
    res.kpi("Plans", num(len(table)), "in this period", "warning" if len(table) > 1 else "")
    who = {(r["schema_name"], r["module"]) for r in rows}
    res.kpi("Schema", ", ".join(sorted({s for s, _ in who if s})) or "–", ", ".join(sorted({m for _, m in who if m}))[:120])
    res.card("chart", "Per plan", "One line per plan. Each point covers the AWR interval that ends there.", metrics=["sql:ms", "sql:aas", "sql:execs", "sql:gets", "sql:reads", "sql:rows"])
    res.card("chart", "Where one execution spends its time", "All plans together. Parallel execution counts the time of every process.", metrics=[f"part:{k}" for k, _ in PARTS], pick="entity", stack=True, height="h260")
    res.table("plans", "Plans", [("plan", "Plan hash value", "text"), ("first", "First seen", "time"), ("last", "Last seen", "time"), ("ex", "Executions", "int"), ("s", "Elapsed (s)", "int"), ("ms", "ms each", "num"),
                                 ("cpu", "CPU ms each", "num"), ("gets", "Gets each", "num"), ("reads", "Reads each", "num"), ("rows", "Rows each", "num")], [[str(r[0]), *r[1:]] for r in table], "Times are the ends of AWR intervals.", fixed=True)
    _verdict(res, table, win.step)


def _verdict(res: Result, table: list[list[Any]], step: float) -> None:
    timed = sorted((r for r in table if r[5] and r[3] >= 1), key=lambda r: r[1])
    bad = limits.warn("awr.plan")
    for old, new in zip(timed, timed[1:]):
        ratio = new[5] / old[5]
        if ratio >= bad:
            res.finding(WARNING, "A new plan is slower", f"Plan {new[0]} first ran in the interval to {clock(new[1])} and needs {num(new[5])} ms each, {num(ratio, 3)} times the {num(old[5])} ms of plan {old[0]}. Buffer gets each: {num(new[7])} against {num(old[7])}.",
                        f"Compare both plans with DBMS_XPLAN.DISPLAY_AWR. If the old one is right, hold it with a SQL plan baseline (DBMS_SPM.LOAD_PLANS_FROM_AWR) and find out why the optimizer changed its mind.", metric="sql:ms",
                        spans=[Span(int(new[1] - step), new[2], new[5], new[1])])
        elif ratio <= 1 / bad:
            res.finding(INFO, "A new plan is faster", f"Plan {new[0]} first ran in the interval to {clock(new[1])} and needs {num(new[5])} ms each, against {num(old[5])} ms of plan {old[0]}.", metric="sql:ms", t=new[1])


def _samples(res: Result, ash: list[dict[str, Any]], step: int, used: list[dict[str, Any]], services: dict[Any, str], hosts: dict[int, str], win: H.Window) -> None:
    if not ash:
        res.warn("Active session history holds no sample of this SQL in the period.")
        return
    a, ms = to_ms(win.start), step * 1000
    axis = np.arange(a // ms * ms, to_ms(win.end), ms)
    total: dict[str, float] = defaultdict(float)
    where: dict[str, set[int]] = defaultdict(set)
    lines: dict[str, np.ndarray] = {}
    for r in ash:
        total[r["what"]] += r["samples"]
        where[r["what"]].add(r["instance_number"])
        k = int((to_ms(H.wall(r["bucket"])) - axis[0]) // ms)
        if 0 <= k < len(axis):
            lines.setdefault(r["what"], np.zeros(len(axis)))[k] += r["samples"] * H.ASH_SECONDS / step
    everything = sum(total.values())
    order = sorted(total, key=lambda e: -total[e])
    for e in order[:8]:
        res.add("ash", "Sessions, by what they waited for", "sessions", axis, lines.get(e, np.zeros(len(axis))), e, floor=0.5)
    res.card("chart", "What its sessions waited for", f"From active session history, every {'minute' if step == 60 else 'hour'}, all instances.", metrics=["ash"], stack=True, top=8)
    res.table("events", "Waits of this SQL", [("event", "Event"), ("s", "Time (s)", "int"), ("pct", "Share", "pct"), ("inst", "Instances")],
              [[e, total[e] * H.ASH_SECONDS, 100 * total[e] / everything, ", ".join(map(str, sorted(where[e])))] for e in order], "Every sample stands for 10 seconds. The average length of a wait cannot be taken from samples; see the AWR page for it.", fixed=True)
    by: dict[tuple[str, int], int] = defaultdict(int)
    for r in used:
        by[(services.get(r["service_hash"]) or "(unknown)", r["instance_number"])] += r["samples"]
    res.table("services", "Services and instances", [("service", "Service"), ("inst", "Instance", "int"), ("host", "Host"), ("s", "Time (s)", "int"), ("pct", "Share", "pct")],
              [[s, i, hosts.get(i), n * H.ASH_SECONDS, 100 * n / everything] for (s, i), n in sorted(by.items(), key=lambda x: -x[1])], fixed=True)
