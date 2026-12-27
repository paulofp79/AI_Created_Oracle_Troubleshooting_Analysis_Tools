"""AWR history of one database and one period: snapshot intervals, and what happened in each of them.

DBA_HIST views hold counters that grow until the instance restarts. Everything here is the difference between
two snapshots of one instance with the same startup time, divided by the time between them. An interval over a
restart is unknown, not zero."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Sequence

import numpy as np

from ..analyzers.base import to_ms
from .transfer import DataUnavailable, Repository, counter_bounds, wall

ASH_SECONDS = 10                       # DBA_HIST_ACTIVE_SESS_HISTORY keeps one sample out of ten seconds
IN_LIST = 500


def parse_time(text: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(text).strip().replace("T", " ")).replace(tzinfo=None)
    except ValueError:
        raise DataUnavailable(f"{text!r} is not a time such as 2026-12-01 09:00.") from None


@dataclass
class Interval:
    inst: int
    before: int                        # snapshot at the start
    snap: int                          # snapshot at the end
    start: int                         # epoch ms
    end: int
    seconds: float


@dataclass
class Window:
    dbid: int
    start: datetime
    end: datetime
    low: int                           # the snapshot before the first interval: counters start here
    high: int
    intervals: dict[int, list[Interval]]
    snaps: dict[int, int]              # snapshot -> latest end time over all instances
    seconds: dict[int, float]          # snapshot -> usual length of its interval
    restarts: list[tuple[int, int]] = field(default_factory=list)      # (instance, time)

    @property
    def step(self) -> float:
        """Usual interval, in ms."""
        all_ = [i.seconds for x in self.intervals.values() for i in x]
        return float(np.median(all_)) * 1000 if all_ else 0.0

    def binds(self, **extra: Any) -> dict[str, Any]:
        return {"dbid": self.dbid, "low_snap": self.low, "high_snap": self.high, **extra}

    def elapsed(self, inst: int | None = None) -> float:
        return sum(i.seconds for k, x in self.intervals.items() if inst in (None, k) for i in x)


def window(repo: Repository, dbid: int, start: datetime, end: datetime, context: int | None = None) -> Window:
    if start >= end:
        raise DataUnavailable("The period ends before it starts.")
    if context is None:
        contexts = repo.snapshot_contexts(dbid)
        context = next((c for c in (0, 1) if c in contexts), contexts[0] if contexts else None)
    rows = repo.snapshots(dbid, start, end, context)
    if not rows:
        raise DataUnavailable(f"There are no snapshots of database {dbid} between {start:%Y-%m-%d %H:%M} and {end:%Y-%m-%d %H:%M}.")
    low, high = counter_bounds(rows, start, end)
    per: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        per[r["instance_number"]].append(r)
    intervals: dict[int, list[Interval]] = {}
    snaps: dict[int, int] = {}
    lengths: dict[int, list[float]] = defaultdict(list)
    restarts = []
    for inst, items in sorted(per.items()):
        out = []
        items.sort(key=lambda r: r["snap_id"])
        for a, b in zip(items, items[1:]):
            if b["snap_id"] < low or wall(b["end_interval_time"]) <= start:
                continue
            if wall(a["startup_time"]) != wall(b["startup_time"]):
                restarts.append((inst, to_ms(wall(b["startup_time"]))))
                continue
            t0, t1 = to_ms(wall(a["end_interval_time"])), to_ms(wall(b["end_interval_time"]))
            if a["snap_id"] < low or t1 <= t0:         # an instance that was away for long: no usable start
                continue
            out.append(Interval(inst, a["snap_id"], b["snap_id"], t0, t1, (t1 - t0) / 1000))
            snaps[b["snap_id"]] = max(snaps.get(b["snap_id"], 0), t1)
            lengths[b["snap_id"]].append((t1 - t0) / 1000)
        if out:
            intervals[inst] = out
    if not intervals:
        raise DataUnavailable("This period has one snapshot only, or the instances restarted between snapshots. Choose a longer period: every value is the difference between two snapshots.")
    return Window(dbid, start, end, low, high, intervals, snaps, {k: float(np.median(v)) for k, v in lengths.items()}, restarts)


def names(prefix: str, values: Sequence[Any]) -> tuple[str, dict[str, Any]]:
    """An IN list with binds."""
    binds = {f"{prefix}{i}": v for i, v in enumerate(values)}
    return ", ".join(f":{k}" for k in binds), binds


def chunks(values: Iterable[Any], size: int = IN_LIST) -> Iterable[list[Any]]:
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


class Counter:
    """Differences per interval of one named counter, or several columns of it, for every instance."""

    def __init__(self, win: Window, rows: list[dict[str, Any]], name: str, columns: Sequence[str], absent: float | None = None):
        self.win, self.columns, self.absent = win, tuple(columns), absent
        self.at: dict[tuple[str, int], dict[int, tuple]] = defaultdict(dict)
        self.attrs: dict[str, dict[str, Any]] = {}
        for r in rows:
            self.at[(r[name], r["instance_number"])][r["snap_id"]] = tuple(r[c] for c in columns)
            self.attrs.setdefault(r[name], r)

    @property
    def names(self) -> list[str]:
        return list(self.attrs)

    def delta(self, name: str, inst: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(end time, seconds, values[interval, column]); a missing or falling counter gives NaN."""
        ivs, at = self.win.intervals.get(inst, []), self.at.get((name, inst), {})
        gone = (self.absent,) * len(self.columns)
        out = np.full((len(ivs), len(self.columns)), np.nan)
        for k, iv in enumerate(ivs):
            a, b = at.get(iv.before, gone), at.get(iv.snap, gone)
            for c, (x, y) in enumerate(zip(a, b)):
                if x is not None and y is not None and y >= x:
                    out[k, c] = float(y) - float(x)
        return np.array([i.end for i in ivs], dtype="int64"), np.array([i.seconds for i in ivs]), out

    def total(self, name: str, column: int = 0) -> float:
        return float(sum(np.nansum(self.delta(name, i)[2][:, column]) for i in self.win.intervals))


def counters(repo: Repository, win: Window, label: str, view: str, stats: Sequence[str]) -> Counter:
    marks, binds = names("n", stats)
    rows = repo.query(label, f"""SELECT snap_id, instance_number, stat_name, MAX(value) value
FROM {view}
WHERE dbid = :dbid AND snap_id BETWEEN :low_snap AND :high_snap
  AND stat_name IN ({marks})
GROUP BY snap_id, instance_number, stat_name""", win.binds(**binds))
    return Counter(win, rows, "stat_name", ["value"])


def top_events(repo: Repository, win: Window, count: int, extra: Sequence[str] = ()) -> Counter:
    """Waits of foreground sessions: the events with most time, every global cache event, and those asked for.

    The average wait comes from here and nowhere else. TIME_WAITED of active session history is a sample of
    long waits, and its average says nothing about the usual wait."""
    ranked = repo.query("Wait events with most time", f"""SELECT event_name, SUM(micros) micros
FROM (SELECT e.event_name, e.instance_number, s.startup_time,
             MAX(e.time_waited_micro_fg) - MIN(e.time_waited_micro_fg) micros
      FROM dba_hist_system_event e
      JOIN dba_hist_snapshot s ON s.dbid = e.dbid AND s.snap_id = e.snap_id AND s.instance_number = e.instance_number
      WHERE e.dbid = :dbid AND e.snap_id BETWEEN :low_snap AND :high_snap
        AND s.dbid = :dbid AND e.wait_class <> 'Idle'
      GROUP BY e.event_name, e.instance_number, s.startup_time)
GROUP BY event_name
ORDER BY micros DESC
FETCH FIRST {int(count)} ROWS ONLY""", win.binds())
    wanted = list(dict.fromkeys([*(r["event_name"] for r in ranked if r["micros"]), *extra, *WATCHED]))
    marks, binds = names("e", wanted)
    rows = repo.query("Waits per snapshot", f"""SELECT snap_id, instance_number, event_name, MAX(wait_class) wait_class,
       MAX(total_waits_fg) waits, MAX(time_waited_micro_fg) micros,
       MAX(total_waits) all_waits, MAX(time_waited_micro) all_micros
FROM dba_hist_system_event
WHERE dbid = :dbid AND snap_id BETWEEN :low_snap AND :high_snap
  AND (event_name IN ({marks}) OR event_name LIKE 'gc %')
GROUP BY snap_id, instance_number, event_name""", win.binds(**binds))
    return Counter(win, rows, "event_name", ["waits", "micros", "all_waits", "all_micros"], absent=0.0)


# events of background processes that a slow database is judged by
WATCHED = ("log file parallel write", "log file sync", "db file parallel write", "enq: TX - row lock contention")

SQL_SUMS = {"execs": "executions_delta", "elapsed": "elapsed_time_delta", "cpu": "cpu_time_delta", "io": "iowait_delta",
            "cl_time": "clwait_delta", "app": "apwait_delta", "conc": "ccwait_delta", "gets": "buffer_gets_delta",
            "reads": "disk_reads_delta", "rows_out": "rows_processed_delta"}


def _sums(repo: Repository, dbid: int) -> str:
    repo_columns = view_columns(repo, "dba_hist_sqlstat", dbid)
    return ", ".join(f"SUM({c}) {k}" if c in repo_columns else f"NULL {k}" for k, c in SQL_SUMS.items())


def view_columns(repo: Repository, view: str, dbid: int) -> set[str]:
    if view not in repo.schemas:
        with repo.connection.cursor() as cur:
            cur.execute(f"SELECT * FROM {view} WHERE dbid = :dbid AND 1 = 0", {"dbid": dbid})
            repo.schemas[view] = {c[0].lower() for c in cur.description}
    return repo.schemas[view]


def top_sql(repo: Repository, win: Window, count: int) -> list[dict[str, Any]]:
    return repo.query("SQL with most elapsed time", f"""SELECT sql_id, {_sums(repo, win.dbid)},
       COUNT(DISTINCT plan_hash_value) plans, MAX(parsing_schema_name) schema_name, MAX(module) module
FROM dba_hist_sqlstat
WHERE dbid = :dbid AND snap_id > :low_snap AND snap_id <= :high_snap
GROUP BY sql_id
ORDER BY elapsed DESC NULLS LAST
FETCH FIRST {int(count)} ROWS ONLY""", win.binds())


def sql_over_time(repo: Repository, win: Window, sql_ids: Sequence[str]) -> list[dict[str, Any]]:
    if not sql_ids:
        return []
    marks, binds = names("q", sql_ids)
    return repo.query("Chosen SQL per snapshot", f"""SELECT sql_id, plan_hash_value, snap_id, instance_number, {_sums(repo, win.dbid)},
       MAX(parsing_schema_name) schema_name, MAX(module) module
FROM dba_hist_sqlstat
WHERE dbid = :dbid AND snap_id > :low_snap AND snap_id <= :high_snap AND sql_id IN ({marks})
GROUP BY sql_id, plan_hash_value, snap_id, instance_number""", win.binds(**binds))


def sql_texts(repo: Repository, dbid: int, sql_ids: Iterable[str], length: int = 1000) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in chunks(dict.fromkeys(sql_ids), 200):
        marks, binds = names("q", part)
        for r in repo.query("SQL text", f"""SELECT sql_id, DBMS_LOB.SUBSTR(sql_text, {int(length)}, 1) text
FROM dba_hist_sqltext
WHERE dbid = :dbid AND sql_id IN ({marks})""", {"dbid": dbid, **binds}):
            out[r["sql_id"]] = r["text"] or ""
    return out


_ASH = """FROM dba_hist_active_sess_history
WHERE dbid = :dbid AND snap_id BETWEEN :low_snap AND :high_snap + 1
  AND sample_time >= :from_ts AND sample_time < :to_ts"""


def ash_binds(win: Window, **extra: Any) -> dict[str, Any]:
    return win.binds(from_ts=win.start, to_ts=win.end, **extra)


def ash_classes(repo: Repository, win: Window, by: str = "wait_class", where: str = "", binds: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], int]:
    """Samples per time step, instance and wait class (or event), and the step in seconds."""
    minute = (win.end - win.start).total_seconds() <= 2 * 86400
    step = "TRUNC(CAST(sample_time AS DATE), '{}')".format("MI" if minute else "HH24")
    rows = repo.query("Active sessions over time", f"""SELECT {step} bucket, instance_number, NVL({by}, 'CPU') what, COUNT(*) samples
{_ASH}{where}
GROUP BY {step}, instance_number, NVL({by}, 'CPU')""", ash_binds(win, **(binds or {})))
    return rows, 60 if minute else 3600


def ash_sql(repo: Repository, win: Window, events: Sequence[str]) -> list[dict[str, Any]]:
    if not events:
        return []
    marks, binds = names("e", events)
    return repo.query("SQL behind the waits", f"""SELECT event, sql_id, instance_number, COUNT(*) samples
{_ASH} AND event IN ({marks}) AND sql_id IS NOT NULL
GROUP BY event, sql_id, instance_number""", ash_binds(win, **binds))


SEGMENT = {"logical_reads_delta": ("Logical reads", "int"), "physical_reads_delta": ("Physical reads", "int"),
           "physical_writes_delta": ("Physical writes", "int"), "buffer_busy_waits_delta": ("Buffer busy", "int"),
           "row_lock_waits_delta": ("Row lock waits", "int"), "itl_waits_delta": ("ITL waits", "int"),
           "gc_buffer_busy_delta": ("GC buffer busy", "int"), "gc_cr_blocks_received_delta": ("GC CR blocks", "int"),
           "gc_cu_blocks_received_delta": ("GC current blocks", "int"), "table_scans_delta": ("Full scans", "int"),
           "db_block_changes_delta": ("Block changes", "int"), "space_used_delta": ("Growth", "bytes")}


def segments(repo: Repository, win: Window, count: int) -> tuple[list[str], list[dict[str, Any]]]:
    """The largest segments of every statistic, in one table: (statistics present, rows)."""
    have = view_columns(repo, "dba_hist_seg_stat", win.dbid)
    stats = [c for c in SEGMENT if c in have]
    if not stats:
        return [], []
    key = ["ts#", "obj#", "dataobj#"] + (["con_dbid"] if "con_dbid" in have else [])
    cols = ", ".join(key)
    rows = repo.query("Segment statistics", f"""SELECT {cols}, {', '.join(f'SUM({c}) {c}' for c in stats)}
FROM dba_hist_seg_stat
WHERE dbid = :dbid AND snap_id > :low_snap AND snap_id <= :high_snap
GROUP BY {cols}""", win.binds())
    chosen: dict[tuple, dict[str, Any]] = {}
    for c in stats:
        for r in sorted((r for r in rows if r[c] and r[c] > 0), key=lambda r: -r[c])[:count]:
            chosen[tuple(r[k] for k in key)] = r
    for part in chunks({r["obj#"] for r in chosen.values()}):
        marks, binds = names("o", part)
        for n in repo.query("Segment names", f"""SELECT {cols}, owner, object_name, subobject_name, object_type
FROM dba_hist_seg_stat_obj
WHERE dbid = :dbid AND obj# IN ({marks})""", {"dbid": win.dbid, **binds}):
            hit = chosen.get(tuple(n[k] for k in key))
            if hit is not None:
                hit.update({k: n[k] for k in ("owner", "object_name", "subobject_name", "object_type")})
    return stats, list(chosen.values())


def instances(repo: Repository, win: Window) -> dict[int, dict[str, Any]]:
    """The identity each instance had last."""
    out: dict[int, dict[str, Any]] = {}
    for r in sorted(repo.instances(win.dbid), key=lambda r: wall(r["startup_time"])):
        if r["instance_number"] in win.intervals and wall(r["startup_time"]) <= win.end:
            out[r["instance_number"]] = r
    return out


def host_names(repo: Repository, win: Window) -> tuple[dict[int, str], dict[int, dict[str, Any]]]:
    """Short host names, as in the files of the case, so that charts of one host carry one name."""
    who = instances(repo, win)
    out = {}
    for inst in win.intervals:
        name = str((who.get(inst) or {}).get("host_name") or "").split(".")[0]
        out[inst] = name if name and name not in out.values() else (who.get(inst) or {}).get("instance_name") or f"instance {inst}"
    return out, who
