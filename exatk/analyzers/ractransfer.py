"""RAC block transfers between instances, from imported AWR. The calculation is in exatk/awr/transfer.py."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from typing import Any

import numpy as np

from ..awr import transfer as T
from ..awr.history import parse_time
from ..awr.oracle import connect
from . import limits
from .awr import MIN_WAITS, period, spans_from
from .base import INFO, Context, Result, Series, num, to_ms

STEPS = 6
CHECKS = 3                         # routes compared with an independent query


def scope_name(s: dict[str, Any]) -> str:
    return f"CON_DBID {s['con_dbid']}, CON_ID {s['con_id']}"


def _scope(repo: T.Repository, dbid: int, low: int, high: int, wanted: str, res: Result) -> dict[str, Any]:
    scopes = sorted(repo.scopes(dbid, low, high), key=lambda s: (s["con_id"] is None, s["con_id"] or 0))
    if not scopes:
        raise T.DataUnavailable("DBA_HIST_INST_CACHE_TRANSFER has no rows for this database and period. A database with one instance has none.")
    if wanted:
        for s in scopes:
            if f"{s['con_dbid']}/{s['con_id']}" == wanted:
                return s
        raise T.DataUnavailable("The chosen container has no transfers in this period. Choose another one.")
    if len(scopes) > 1:
        res.warn(f"This period has {len(scopes)} containers: {'; '.join(map(scope_name, scopes[:8]))}. {scope_name(scopes[0])} is shown. They are never added together; choose another one under 'Change and run again'.")
    return scopes[0]


def _reconcile(repo: T.Repository, data: dict[str, Any], context: int | None, res: Result) -> None:
    """Compare a few routes with SQL that calculates the same numbers inside the database."""
    routes = [(f, r) for f in data["frames"] for r in f["routes"] if r["valid"] and r["totalRate"]]
    if not routes:
        return
    pick = [max(routes, key=lambda x: x[1]["totalRate"]), max(routes, key=lambda x: x[1]["congestedRate"]), routes[-1]]
    done, checks = set(), []
    for frame, route in pick:
        key = (frame["snap"], route["src"], route["dst"], route["class"])
        if key in done or len(done) >= CHECKS:
            continue
        done.add(key)
        rows = repo.reconcile(data, frame, route, context)
        expected = {"cr": route["cr"], "current_blocks": route["current"], "congested": route["congested"], "seconds": route["seconds"],
                    "total_rate": route["totalRate"], "time_us": route["timeUs"], "avg_us": route["avgUs"]}
        same = len(rows) == 1 and all((rows[0][k] is None and v is None) or (rows[0][k] is not None and v is not None and math.isclose(float(rows[0][k]), float(v), rel_tol=1e-9, abs_tol=1e-6))
                                      for k, v in expected.items())
        checks.append({"snap": key[0], "src": key[1], "dst": key[2], "class": key[3], "passed": same, "expected": expected, "sqlResult": rows})
    data["reconciliations"] = checks
    passed = sum(c["passed"] for c in checks)
    data["validation"] = f"{passed} of {len(checks)} selected route checks matched independent SQL; other intervals are not independently verified."
    if passed < len(checks):
        res.warn("A check against independent SQL did not match. Do not use these values before the exported queries were reviewed.")


def analyze(files: list, ctx: Context) -> Result:
    res = Result()
    dbid, start, end, context = period(ctx)
    unit, evidence = str(ctx.params.get("unit") or "") or None, str(ctx.params.get("evidence") or "").strip()
    if unit and not evidence:
        raise T.DataUnavailable("Say how the unit of BLOCK_TIME was verified, or leave the unit empty.")
    with connect(ctx.login) as conn:
        repo = T.Repository(conn)
        if context is None:
            contexts = repo.snapshot_contexts(dbid)
            context = next((c for c in (0, 1) if c in contexts), contexts[0] if contexts else None)
        snaps = repo.snapshots(dbid, start, end, context)
        if not snaps:
            raise T.DataUnavailable("There are no snapshots of this database in this period.")
        low, high = T.counter_bounds(snaps, start, end)
        ctx.progress(1, "snapshots")
        scope = _scope(repo, dbid, low, high, str(ctx.params.get("scope") or ""), res)
        transfers = repo.scoped_rows("transfers", dbid, low, high, scope)
        ctx.progress(2, "transfers")
        warnings: list[str] = []
        optional: dict[str, list[dict[str, Any]]] = {}
        for kind in ("sga", "sysstat"):
            try:
                optional[kind] = repo.scoped_rows(kind, dbid, low, high, scope)
                if not optional[kind]:
                    warnings.append(f"{kind}: no rows in the selected scope; the corresponding cache panel is unavailable.")
            except Exception as exc:                  # the cache panels are extra: transfers are shown without them
                optional[kind] = []
                warnings.append(f"{kind} unavailable: {ctx.login.explain(exc)}")
        try:
            who = repo.instances(dbid)
        except Exception as exc:
            who = []
            warnings.append(f"Instance names unavailable: {ctx.login.explain(exc)}")
        ctx.progress(3, "cache")
        data = T.build_dataset(dbid, scope, snaps, transfers, optional["sga"], optional["sysstat"], who, start, end, unit, evidence if unit else "", warnings)
        data["snapshotContext"] = context
        ctx.progress(4, "intervals")
        try:
            _reconcile(repo, data, context, res)
        except Exception as exc:
            res.warn(f"The check against independent SQL could not run: {ctx.login.explain(exc)}")
        ctx.progress(5, "check")
        ledger = repo.ledger
    data = json.loads(json.dumps(data, default=T.json_default))
    for w in data["warnings"]:
        res.warn(w)
    res.extras["report"] = {"dataset": data, "sql": T.query_ledger_sql(ledger)}
    _draw(res, data)
    ctx.progress(6, "charts")
    return res


def _draw(res: Result, data: dict[str, Any]) -> None:
    routes: dict[tuple[int, int], dict[int, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0, 0.0]))
    broken: set[tuple[tuple[int, int], int]] = set()
    cache: dict[tuple[int, str], list[tuple[int, Any, Any]]] = defaultdict(list)
    ends = []
    for frame in data["frames"]:
        t = to_ms(parse_time(frame["end"]))
        ends.append((t, to_ms(parse_time(frame["begin"]))))
        for r in frame["routes"]:
            key = (r["src"], r["dst"])
            if not r["valid"]:
                broken.add((key, t))
                continue
            for i, k in enumerate(("cr", "current", "congested")):
                routes[key][t][i] += r[k]
            routes[key][t][3] = r["seconds"]
        for n in frame["nodes"]:
            cache[(n["id"], n["name"])].append((t, n["cacheGiB"], n["activity"]["hitPct"]))
    rows, judged = [], []
    whole: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for key, at in sorted(routes.items()):
        t = np.array(sorted(at))
        v = np.array([[np.nan] * 4 if (key, x) in broken else at[x] for x in t])
        blocks = v[:, 0] + v[:, 1]
        with np.errstate(divide="ignore", invalid="ignore"):
            share = np.where(blocks > 0, 100 * v[:, 2] / blocks, np.nan)
        name = f"{key[0]} → {key[1]}"
        res.add("rac:rate", "Blocks received", "blocks/s", t, blocks / v[:, 3], name, floor=10)
        res.add("rac:cong", "Congested share", "%", t, share, name, floor=0.5)
        judged.append(Series("rac:cong", "Congested share", "%", t, np.where(blocks >= MIN_WAITS * 10, share, np.nan), name))
        ok = ~np.isnan(blocks)
        if ok.any():
            for x, row, b in zip(t[ok], v[ok], blocks[ok]):
                whole[int(x)][0] += b / row[3]
                whole[int(x)][1] += row[2]
                whole[int(x)][2] += b
            k = int(np.nanargmax(np.where(ok, blocks / v[:, 3], np.nan)))
            rows.append([key[0], key[1], float(blocks[ok].sum() / v[ok, 3].sum()), float(blocks[k] / v[k, 3]), int(t[k]), float(100 * v[ok, 2].sum() / max(blocks[ok].sum(), 1)),
                         float(np.nanmax(share)) if not np.isnan(share).all() else None, int((~ok).sum())])
    t = sorted(whole)
    res.add("rac:total", "Blocks received, all instances", "blocks/s", t, [whole[x][0] for x in t], headline=True, floor=10)
    res.add("rac:totalcong", "Congested share, all instances", "%", t, [100 * whole[x][1] / whole[x][2] if whole[x][2] else np.nan for x in t], floor=0.5)
    for (_, name), items in sorted(cache.items()):
        res.add("rac:cache", "Buffer cache", "GiB", [x[0] for x in items], [np.nan if x[1] is None else x[1] for x in items], name)
        res.add("rac:hit", "Estimated cache hits", "%", [x[0] for x in items], [np.nan if x[2] is None else x[2] for x in items], name, floor=1)
    if t:
        blocks = sum(whole[x][2] for x in t)
        cong = 100 * sum(whole[x][1] for x in t) / blocks if blocks else 0
        res.kpi("Blocks received", f"{num(float(np.mean([whole[x][0] for x in t])))} /s", f"highest {num(max(whole[x][0] for x in t))} /s")
        res.kpi("Congested", f"{num(cong, 3)}%", "of the blocks", "critical" if cong >= limits.crit("awr.congested") else "warning" if cong >= limits.warn("awr.congested") else "ok")
        top = max(rows, key=lambda r: r[2])
        res.kpi("Busiest route", f"{top[0]} → {top[1]}", f"{num(top[2])} blocks/s on average")
    checks = data.get("reconciliations") or []
    if checks:
        good = sum(c["passed"] for c in checks)
        res.kpi("Checked by SQL", f"{good} of {len(checks)}", "routes recalculated inside the database", "ok" if good == len(checks) else "critical")
    res.card("report", "Transfers, snapshot by snapshot", "Play the snapshots, or click an instance, a route or a cell of the matrix.")
    res.card("chart", "Routes over time", "Sender → receiver. Each point covers the AWR interval that ends there.", metrics=["rac:rate", "rac:cong"])
    res.card("chart", "All instances", "", metrics=["rac:total", "rac:totalcong", "rac:cache", "rac:hit"], height="h260")
    res.table("routes", "Every route", [("src", "Sender", "int"), ("dst", "Receiver", "int"), ("avg", "Blocks/s", "num"), ("max", "Highest", "num"), ("at", "In the interval to", "time"), ("cong", "Congested", "pct"), ("congmax", "Highest", "pct"), ("gaps", "Intervals without data", "int")],
              sorted(rows, key=lambda r: -r[2]), fixed=True)
    res.check("rac:cong", "Block transfers are congested", limits.warn("awr.congested"), limits.crit("awr.congested"),
              "The LMS processes of the sender could not answer at once. Check its CPU and run queue, that LMS runs in real time, and the number of LMS processes.", 1, series=judged)
    if rows and len(rows) > 2:
        usual = float(np.median([r[2] for r in rows]))
        top = max(rows, key=lambda r: r[2])
        if usual > 0 and top[2] >= 3 * usual:
            res.finding(INFO, "One route carries much more than the others", f"Instance {top[0]} sends {num(top[2])} blocks/s to instance {top[1]}; the usual route carries {num(usual)}.", "Look for a service whose sessions on both instances change the same segments.", entity=f"{top[0]} → {top[1]}", metric="rac:rate", t=top[4])
    if ends:
        spans_from(res, float(np.median([b - a for b, a in ends])))
