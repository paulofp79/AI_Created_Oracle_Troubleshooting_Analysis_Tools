"""A stand-in for python-oracledb: Oracle SQL runs on DuckDB over a synthetic AWR repository.

sqlglot translates each statement. It also refuses what Oracle refuses and DuckDB would let pass: reserved words
as names, unknown binds, and changes in a read-only session. Set EXATK_ORACLE_DRIVER=tests.fake_oracle to use it.
Synthetic data only: database DEMO, three instances, the same incident as tools/make_sample.py (09:50 to 10:20)."""
from __future__ import annotations

import math
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import sqlglot
from sqlglot import exp

PASSWORD = "demo-password"
DBID, OTHER = 1234567890, 99887766
AUTH_MODE_SYSDBA = 2
FIRST, LAST, STEP = datetime(2026, 11, 23), datetime(2026, 12, 1, 12), timedelta(minutes=30)
INCIDENT = (datetime(2026, 12, 1, 9, 50), datetime(2026, 12, 1, 10, 20))
RESTART = datetime(2026, 11, 29, 3, 10)
SLOW_SQL, CHANGED_SQL = "7ws837zynp1zv", "2b064ybzkwf1y"
NEW_PLAN_AT = datetime(2026, 12, 1, 9, 30)
RESERVED = set("""ACCESS ADD ALL ALTER AND ANY AS ASC AT AUDIT BETWEEN BY CHAR CHECK CLUSTER COLUMN COMMENT COMPRESS CONNECT CREATE CURRENT DATE
DECIMAL DEFAULT DELETE DESC DISTINCT DROP ELSE EXCLUSIVE EXISTS FILE FLOAT FOR FROM GRANT GROUP HAVING IDENTIFIED IMMEDIATE IN INCREMENT INDEX
INITIAL INSERT INTEGER INTERSECT INTO IS LEVEL LIKE LOCK LONG MAXEXTENTS MINUS MODE MODIFY NOAUDIT NOCOMPRESS NOT NOWAIT NULL NUMBER OF OFFLINE
ON ONLINE OPTION OR ORDER PCTFREE PRIOR PUBLIC RAW RENAME RESOURCE REVOKE ROW ROWID ROWNUM ROWS SELECT SESSION SET SHARE SIZE SMALLINT START
SUCCESSFUL SYNONYM SYSDATE TABLE THEN TO TRIGGER UID UNION UNIQUE UPDATE USER VALIDATE VALUES VARCHAR VARCHAR2 VIEW WHENEVER WHERE WITH""".split())


class DatabaseError(Exception):
    pass


class defaults:
    fetch_lobs = True


def makedsn(host, port, service_name=None):
    return f"{host}:{port}/{service_name}"


def translate(sql: str) -> str:
    sql = re.sub(r"(?<![\w\"])(\w+#)", r'"\1"', sql)
    sql = re.sub(r"NUMTODSINTERVAL\(0, 'SECOND'\)", "INTERVAL '0' SECOND", sql, flags=re.I)
    sql = re.sub(r"DBMS_LOB\.SUBSTR\((\w+), (\d+), 1\)", r"SUBSTR(\1, 1, \2)", sql, flags=re.I)
    try:
        tree = sqlglot.parse(sql, read="oracle")
    except sqlglot.errors.ParseError as exc:
        raise DatabaseError(f"ORA-00933: SQL command not properly ended ({exc})") from None
    if len(tree) != 1 or not isinstance(tree[0], (exp.Select, exp.SetOperation)):
        raise DatabaseError("ORA-01456: may not perform insert, delete, update operation inside a READ ONLY transaction")
    tree = tree[0]
    for node in tree.find_all(exp.Alias, exp.TableAlias, exp.Placeholder):
        name = (node.alias if isinstance(node, exp.Alias) else node.name).upper()
        if name in RESERVED:
            raise DatabaseError(f"ORA-00923: FROM keyword not found where expected (reserved word {name})")
    for cast in tree.find_all(exp.Cast):
        if cast.to.this == exp.DataType.Type.DATE:
            cast.set("to", exp.DataType.build("TIMESTAMP", dialect="duckdb"))          # an Oracle DATE has a time
    return tree.sql(dialect="duckdb")


class Cursor:
    arraysize = 100

    def __init__(self, conn):
        self.conn, self.description, self._cur = conn, None, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, binds=None):
        if self.conn.closed:
            raise DatabaseError("DPY-1001: not connected to database")
        if sql.upper().startswith("SET TRANSACTION READ ONLY"):
            self.conn.read_only = True
            return
        if not self.conn.read_only:
            raise AssertionError("a query ran outside the read-only transaction")
        out, binds = translate(sql), dict(binds or {})
        used = set(re.findall(r"\$(\w+)", out))
        if used - set(binds):
            raise DatabaseError(f"DPY-4010: a bind variable replacement value for placeholder \":{sorted(used - set(binds))[0].upper()}\" was not provided")
        if set(binds) - used:
            raise DatabaseError(f"DPY-4008: no bind placeholder named \":{sorted(set(binds) - used)[0].upper()}\" was found in the SQL text")
        if (gone := os.environ.get("FAKE_ORACLE_MISSING")) and gone in out.lower():
            raise DatabaseError(f"ORA-00942: table or view does not exist ({gone})")
        try:
            self._cur = self.conn.db.cursor().execute(out, binds)
        except duckdb.CatalogException as exc:
            raise DatabaseError(f"ORA-00942: table or view does not exist ({exc})") from None
        except duckdb.Error as exc:
            raise DatabaseError(f"ORA-00904: invalid identifier ({exc})") from None
        self.description = [(d[0].upper(), d[1]) for d in self._cur.description]

    def fetchmany(self, n):
        return [tuple(None if isinstance(x, float) and math.isnan(x) else x for x in r) for r in self._cur.fetchmany(n)]


class Connection:
    call_timeout = 0

    def __init__(self, db):
        self.db, self.read_only, self.closed = db, False, False

    def cursor(self):
        return Cursor(self)

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def connect(user, password, dsn, mode=0, tcp_connect_timeout=0):
    if "nowhere" in dsn:
        raise DatabaseError(f"DPY-6005: cannot connect to database {dsn}. Name or service not known")
    if password != PASSWORD:
        raise DatabaseError(f"ORA-01017: invalid username/password; logon denied for {user}/{password}")
    return Connection(duckdb.connect(str(repository()), read_only=True))


# ---- the synthetic repository -----------------------------------------------------------------------
def repository() -> Path:
    """Built once per change of this file, shared by every process that uses it."""
    path = Path(tempfile.gettempdir()) / f"exatk-fake-awr-{os.getuid()}-{int(Path(__file__).stat().st_mtime)}.duckdb"
    if not path.exists():
        tmp = path.with_suffix(f".{os.getpid()}")
        db = duckdb.connect(str(tmp))
        for name, frame in tables().items():
            db.register("frame", frame)
            db.execute(f"CREATE TABLE {name} AS SELECT * FROM frame")
            db.unregister("frame")
        db.close()
        tmp.replace(path)
    return path


def tables() -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(7)
    n = int((LAST - FIRST) / STEP) + 1
    ends = [FIRST + i * STEP for i in range(n)]
    snap = np.arange(5000, 5000 + n)
    hours = np.array([(e - STEP / 2).hour + (e - STEP / 2).minute / 60 for e in ends])
    day = 0.5 + 0.5 * np.clip(np.sin((hours - 6) / 12 * math.pi), 0, 1)                    # busy by day, quiet at night
    hot = np.array([max(0.0, (min(e, INCIDENT[1]) - max(e - STEP, INCIDENT[0])) / STEP) for e in ends])
    out: dict[str, list[pd.DataFrame]] = {}

    def put(table, **cols):
        out.setdefault(table, []).append(pd.DataFrame(cols))
    secs = STEP.total_seconds()
    for inst in (1, 2, 3):
        up = [datetime(2026, 11, 1, 6, inst) if inst != 2 or e < RESTART else RESTART for e in ends]
        base = {"dbid": DBID, "snap_id": snap, "instance_number": inst}
        full = {**base, "con_dbid": DBID, "con_id": 0}
        put("dba_hist_snapshot", **base, startup_time=up, begin_interval_time=[e - STEP for e in ends], end_interval_time=ends, snap_timezone=[timedelta(hours=-3)] * n, con_id=0)
        for u in dict.fromkeys(up):
            put("dba_hist_database_instance", dbid=[DBID], instance_number=[inst], startup_time=[u], instance_name=[f"DEMO{inst}"], host_name=[f"demodb0{inst}.example.com"], db_name=["DEMO"])
        after = np.array([e >= RESTART for e in ends]) & (inst == 2)

        def grow(per_interval, start=1e6):
            """A counter that starts again when the instance restarts."""
            v = start + np.cumsum(np.asarray(per_interval, dtype="float64"))
            if after.any():
                k = int(np.argmax(after))
                v[k:] = np.cumsum(np.asarray(per_interval, dtype="float64")[k:])
            return np.round(v).astype("int64")
        noise = lambda: rng.uniform(0.9, 1.1, n)  # noqa: E731
        act = 6 * day * noise() * (1.3 if inst == 1 else 1) + 60 * hot * (1.5 if inst == 1 else 0.7)       # active sessions
        for stat, share in (("DB time", 1.0), ("DB CPU", 0.45), ("background elapsed time", 0.12)):
            put("dba_hist_sys_time_model", **full, stat_name=stat, value=grow(act * share * secs * 1e6))
        for stat, per_s in {"execute count": 4000, "user calls": 2500, "user commits": 300, "session logical reads": 250_000, "physical read total bytes": 400e6, "physical write total bytes": 60e6,
                            "cell physical IO interconnect bytes": 300e6, "redo size": 9e6, "parse count (hard)": 4, "gc cr blocks received": 900, "gc current blocks received": 1400, "logons cumulative": 1.5,
                            "db block gets from cache": 40_000, "consistent gets from cache": 200_000, "physical reads cache": 9_000}.items():
            put("dba_hist_sysstat", **full, stat_name=stat, value=grow(per_s * day * noise() * secs * (1 + 1.5 * hot)))
        busy = np.clip(act * 1.2 / 96, 0, 0.98)
        put("dba_hist_osstat", **full, stat_name="NUM_CPUS", value=48)
        put("dba_hist_osstat", **full, stat_name="BUSY_TIME", value=grow(busy * 48 * secs * 100))
        put("dba_hist_osstat", **full, stat_name="IDLE_TIME", value=grow((1 - busy) * 48 * secs * 100))
        put("dba_hist_sga", **full, name="Database Buffers", value=(60 + inst) * 1024 ** 3)
        for event, cls, per_s, ms, ms_hot in (("cell single block physical read", "User I/O", 5000, 0.35, 6), ("cell multiblock physical read", "User I/O", 60, 2.5, 14), ("log file sync", "Commit", 300, 0.8, 24),
                                              ("gc cr block 2-way", "Cluster", 700, 0.2, 0.7), ("gc current block 2-way", "Cluster", 900, 0.22, 0.8), ("gc current block congested", "Cluster", 2, 0.9, 9), ("gc cr block congested", "Cluster", 1, 0.9, 8),
                                              ("enq: TX - row lock contention", "Application", 0.01, 60, 900), ("SQL*Net message from client", "Idle", 2400, 12, 12), ("library cache lock", "Concurrency", 0.2, 2, 4)):
            boost = 1 + hot * (90 if "congested" in event else 1500 if "row lock" in event else 1)
            waits = per_s * day * noise() * secs * boost
            micros = waits * (ms + (ms_hot - ms) * hot) * 1000 * noise()
            c, m = grow(waits), grow(micros)
            put("dba_hist_system_event", **full, event_name=event, wait_class=cls, total_waits=c, time_waited_micro=m, total_waits_fg=c, time_waited_micro_fg=m)
        w = grow(280 * day * secs)
        put("dba_hist_system_event", **full, event_name="log file parallel write", wait_class="System I/O", total_waits=w, time_waited_micro=grow(280 * day * secs * (400 + 11_000 * hot)), total_waits_fg=0, time_waited_micro_fg=0)
        if inst == 1:
            lost = np.where(hot > 0, 7, 0)
            put("dba_hist_system_event", **full, event_name="gc current block lost", wait_class="Cluster", total_waits=grow(lost, 0), time_waited_micro=grow(lost * 5e5, 0), total_waits_fg=grow(lost, 0), time_waited_micro_fg=grow(lost * 5e5, 0))
        for src in (1, 2, 3):
            if src == inst:
                continue
            for cls, scale in (("data block", 1.0), ("undo header", 0.2)):
                rate = 500 * day * noise() * scale * (1.8 if (src, inst) == (1, 2) else 1) * (1 + hot)
                part = {"cr_block": 0.35, "cr_busy": 0.02, "cr_congested": 0.003, "current_block": 0.6, "current_busy": 0.02, "current_congested": 0.007}
                counts = {k: grow(rate * secs * f * (1 + hot * 14 * ("congested" in k) * (src == 1)), 5e5) for k, f in part.items()}
                times = {f"{k}_time": grow(rate * secs * f * 250 * (1 + 10 * hot), 5e5) for k, f in part.items()}
                put("dba_hist_inst_cache_transfer", **full, instance=src, **{"class": cls}, **counts, **times)
                if src == 1 and cls == "data block":
                    put("dba_hist_inst_cache_transfer", **{**full, "con_dbid": 555, "con_id": 3}, instance=src, **{"class": cls}, **counts, **times)
        for q, plan, execs, ms_each, gets, module in ((SLOW_SQL, 111222333, 0.4, 900, 90_000, "ETL"), ("0w26sk6t6gq98", 444555666, 250, 1.1, 6, "OLTP"), ("4vs91dcv7u1p6", 777888999, 900, 0.4, 4, "OLTP"),
                                                      ("a5ks9fhw2v9s1", 123123123, 2, 80, 4_000, "Reports"), ("bunvx480ynf57", 987987987, 30, 9, 300, "Reports"), (CHANGED_SQL, 1500, 20, 12, 220, "OLTP")):
            ex = execs * day * noise() * secs
            each = np.full(n, float(ms_each)) * (1 + 5 * hot * (q == SLOW_SQL))
            plans = np.full(n, plan)
            if q == CHANGED_SQL:
                late = np.array([e > NEW_PLAN_AT for e in ends])
                plans = np.where(late, 2900, plan)
                each = np.where(late, ms_each * 9.0, each)
            el = ex * each * 1000
            put("dba_hist_sqlstat", **full, sql_id=q, plan_hash_value=plans, parsing_schema_name="APP", module=module, executions_delta=ex.round().astype("int64"), elapsed_time_delta=el.round().astype("int64"), cpu_time_delta=(el * 0.5).round().astype("int64"),
                iowait_delta=(el * 0.3).round().astype("int64"), clwait_delta=(el * 0.1).round().astype("int64"), apwait_delta=0, ccwait_delta=0, buffer_gets_delta=(ex * gets * np.where(plans == 2900, 40, 1)).round().astype("int64"),
                disk_reads_delta=(ex * gets * 0.05).round().astype("int64"), rows_processed_delta=(ex * 3).round().astype("int64"))
        for obj, scale in ((70001, 1.0), (70002, 0.6), (70003, 0.2), (70004, 0.05)):
            v = (1e6 * scale * day * secs / 1800).round().astype("int64")
            put("dba_hist_seg_stat", **full, **{"ts#": 7, "obj#": obj, "dataobj#": obj}, logical_reads_delta=v * 20, physical_reads_delta=v, physical_writes_delta=v // 9, buffer_busy_waits_delta=v // 5000, row_lock_waits_delta=(hot * 400 * (obj == 70003)).astype("int64"),
                itl_waits_delta=0, gc_buffer_busy_delta=v // 9000, gc_cr_blocks_received_delta=v // 40, gc_cu_blocks_received_delta=v // 30, table_scans_delta=2, db_block_changes_delta=v // 3, space_used_delta=v * 3)
        # active session history: one row per sample of ten seconds and active session
        t0 = LAST - timedelta(days=3)
        steps = np.arange(0, 3 * 86400, 10)
        when = [t0 + timedelta(seconds=int(s)) for s in steps]
        idx = np.clip(((np.array([(w - FIRST).total_seconds() for w in when])) // secs).astype(int) + 1, 0, n - 1)
        inside = np.array([INCIDENT[0] <= w < INCIDENT[1] for w in when])
        count = rng.poisson(np.where(inside, 60 * (1.5 if inst == 1 else 0.7), 6 * day[idx] * 0.9))
        k = np.repeat(np.arange(len(steps)), count)
        quiet = [(None, None, 0.5), ("cell single block physical read", "User I/O", 0.3), ("log file sync", "Commit", 0.05), ("gc current block 2-way", "Cluster", 0.1), ("gc cr block 2-way", "Cluster", 0.05)]
        rough = [(None, None, 0.3), ("cell single block physical read", "User I/O", 0.2), ("log file sync", "Commit", 0.1), ("gc current block congested", "Cluster", 0.1), ("enq: TX - row lock contention", "Application", 0.3)]
        u = rng.random(len(k))
        pick = np.zeros(len(k), dtype=int)
        for mix, mask in ((quiet, ~inside[k]), (rough, inside[k])):
            pick[mask] = np.minimum(np.searchsorted(np.cumsum([x[2] for x in mix]), u[mask]), 4)
        ev = np.where(inside[k], np.array([x[0] for x in rough], dtype=object)[pick], np.array([x[0] for x in quiet], dtype=object)[pick])
        wc = np.where(inside[k], np.array([x[1] for x in rough], dtype=object)[pick], np.array([x[1] for x in quiet], dtype=object)[pick])
        ids = np.array([SLOW_SQL, "0w26sk6t6gq98", "4vs91dcv7u1p6", CHANGED_SQL, None], dtype=object)
        put("dba_hist_active_sess_history", dbid=DBID, snap_id=snap[idx][k], instance_number=inst, sample_time=[when[i] for i in k], event=ev, wait_class=wc, sql_id=ids[rng.choice(5, len(k), p=[0.35, 0.2, 0.15, 0.2, 0.1])],
            service_hash=np.where(rng.random(len(k)) < 0.8, 101, 102), time_waited=(rng.random(len(k)) * 1000).astype("int64"))
    put("dba_hist_service_name", dbid=[DBID, DBID], service_name_hash=[101, 102], service_name=["APP_OLTP", "APP_BATCH"])
    texts = {SLOW_SQL: "SELECT /*+ full(o) */ o.id, SUM(l.amount) FROM orders o JOIN lines l ON l.order_id = o.id GROUP BY o.id", "0w26sk6t6gq98": "SELECT * FROM customers WHERE id = :1", CHANGED_SQL: "UPDATE stock SET qty = qty - :1 WHERE item_id = :2"}
    put("dba_hist_sqltext", dbid=DBID, sql_id=list(texts), sql_text=list(texts.values()))
    put("dba_hist_seg_stat_obj", dbid=DBID, con_dbid=DBID, **{"ts#": 7, "obj#": [70001, 70002, 70003], "dataobj#": [70001, 70002, 70003]}, owner="APP", object_name=["ORDERS", "ORDER_LINES", "STOCK"], subobject_name=[None, "P2026_12", None], object_type=["TABLE", "TABLE PARTITION", "TABLE"])
    # another customer in the same repository, with the same snapshot numbers
    put("dba_hist_snapshot", dbid=OTHER, snap_id=snap[:20], instance_number=1, startup_time=FIRST, begin_interval_time=[e - STEP - timedelta(days=90) for e in ends[:20]], end_interval_time=[e - timedelta(days=90) for e in ends[:20]], snap_timezone=[timedelta(0)] * 20, con_id=0)
    put("dba_hist_database_instance", dbid=[OTHER], instance_number=[1], startup_time=[FIRST - timedelta(days=100)], instance_name=["OTHER1"], host_name=["otherdb01"], db_name=["OTHER"])
    put("dba_hist_sys_time_model", dbid=OTHER, snap_id=snap[:20], instance_number=1, con_dbid=OTHER, con_id=0, stat_name="DB time", value=np.arange(20) * 10 ** 15)
    return {k: pd.concat(v, ignore_index=True) for k, v in out.items()}
