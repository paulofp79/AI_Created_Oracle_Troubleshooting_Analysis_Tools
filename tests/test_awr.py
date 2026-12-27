"""The AWR pages, from connecting to the stored result, over the synthetic repository of tests/fake_oracle.py."""
import io
import math
import zipfile

import duckdb
import pytest

from exatk.analyzers import tool
from exatk.analyzers.base import Context, to_ms
from exatk.awr import transfer
from exatk.awr.history import parse_time
from exatk.awr.oracle import Login, check_sql, used_binds
from tests import fake_oracle as fake

LOGIN = {"host": "awrhost", "port": 1521, "service": "awrpdb", "username": "reader", "password": fake.PASSWORD}
DAY = {"dbid": fake.DBID, "start": "2026-11-30 12:00", "end": "2026-12-01 12:00"}


@pytest.fixture(autouse=True)
def driver(monkeypatch):
    monkeypatch.setenv("EXATK_ORACLE_DRIVER", "tests.fake_oracle")


@pytest.fixture
def awr():
    """awr('awrsql', sql_id=...) -> Result"""
    def run(kind, **params):
        return tool(kind).run([], Context(params={**DAY, **params}, login=Login("h", 1521, "s", "u", fake.PASSWORD)))
    return run


@pytest.fixture
def connected(login):
    api = login()
    r = api.post("/api/awr/connect", LOGIN)
    assert r.status_code == 200, r.text
    return api


def cells(result, name):
    t = result.tables[name]
    return [dict(zip([c["key"] for c in t["columns"]], r)) for r in t["rows"]]


def titles(result):
    return {f["title"]: f for f in result.findings}


def go(api, kind, **params):
    case = api.case()
    r = api.post(f"/api/cases/{case}/awr", {"kind": kind, "params": {**DAY, **params}})
    assert r.status_code == 202, r.text
    return case, api.wait(case)


# ---- a person's own query --------------------------------------------------------------------------
@pytest.mark.parametrize("sql", [
    "select * from dba_hist_snapshot where dbid = :dbid",
    "WITH s AS (SELECT * FROM dba_hist_snapshot WHERE dbid = :dbid) SELECT * FROM s;",                    # the old filter refused WITH
    "-- newest first\nselect 'a;b' x from awr_pdb_snapshot where dbid = :dbid and begin_interval_time >= :from_ts",
    "select q'[it's; fine]' x, nq'(a'b)' y, \"for update\" from dba_hist_snapshot where dbid=:dbid /",
    "(select 1 from cdb_hist_snapshot where dbid = :dbid)",
])
def test_queries_that_may_run(sql):
    check_sql(sql)


@pytest.mark.parametrize("sql, why", [
    ("delete from dba_hist_snapshot where dbid = :dbid", "SELECT or WITH"),
    ("begin dbms_workload_repository.drop_snapshot_range(1, 2); end;", "SELECT or WITH"),
    ("select 1 from dba_hist_snapshot where dbid = :dbid; delete from t", "one statement"),
    ("with function f return number is begin execute immediate 'drop table t'; return 1; end; select f from dba_hist_snapshot where dbid=:dbid", "one statement"),
    ("with function f return number is begin return 1 end select f from dba_hist_snapshot where dbid=:dbid", "Functions"),
    ("select * from dba_hist_snapshot where dbid = :dbid for /* */ update", "FOR UPDATE"),
    ("select * from dba_hist_snapshot -- :dbid", "Add a condition with :dbid"),                            # a comment is not a filter
    ("select ':dbid' from dba_hist_snapshot", "Add a condition with :dbid"),
    ("select * from dba_users where user_id = :dbid -- dba_hist_snapshot", "AWR views"),
    ("select * from dba_hist_snapshot where dbid = :dbid and snap_id = :snap", "Unknown bind :snap"),
    ("select 'x from dba_hist_snapshot where dbid = :dbid", "not closed"),
])
def test_queries_that_may_not_run(sql, why):
    with pytest.raises(ValueError, match=why):
        check_sql(sql)


def test_only_the_binds_that_are_used_are_sent():
    assert used_binds("select ':to_ts' from x where a = :DBID -- :from_ts") == {"dbid"}


# ---- connecting --------------------------------------------------------------------------------------
def test_the_password_stays_in_memory(connected, settings, app):
    case, ov = go(connected, "awr")
    assert ov["kinds"][0]["run"]["status"] == "ok"
    state = connected.get("/api/awr").json()
    assert state["connected"] == {"username": "reader", "dsn": "awrhost:1521/awrpdb", "mode": ""}
    texts = [connected.get(u).text for u in ("/api/awr", "/api/audit", f"/api/cases/{case}/runs", f"/api/cases/{case}/overview")]
    files = [p for p in settings.home.rglob("*") if p.is_file()]
    assert len(files) > 5
    assert not [p for p in files if fake.PASSWORD.encode() in p.read_bytes()] and not [t for t in texts if fake.PASSWORD in t]
    assert not app.state.jobs._logins


def test_a_failed_connection_says_why_and_ends_the_one_before(connected):
    r = connected.post("/api/awr/connect", {**LOGIN, "password": "not-the-password"})
    assert r.status_code == 422 and "ORA-01017" in r.json()["error"] and "Check the user" in r.json()["error"]
    assert "not-the-password" not in r.text
    assert connected.get("/api/awr").json()["connected"] is None
    r = connected.post("/api/awr/connect", {**LOGIN, "host": "nowhere"})
    assert "Check host, port and firewall" in r.json()["error"]
    assert connected.post("/api/awr/connect", {**LOGIN, "host": "bad host;"}).status_code == 422


def test_a_connection_belongs_to_one_login_and_is_remembered_without_password(login):
    ana, ben = login("ana"), login("ben")
    ana.post("/api/awr/connect", {**LOGIN, "remember": True})
    assert ben.get("/api/awr").json() == {"connected": None, "databases": [], "saved": []}
    r = ben.post(f"/api/cases/{ben.case()}/awr", {"kind": "awr", "params": DAY})
    assert r.status_code == 409 and "Connect" in r.json()["error"]
    out = ana.post("/api/awr/disconnect").json()
    assert out["connected"] is None and out["saved"][0]["host"] == "awrhost" and set(out["saved"][0]) == {"id", "name", "host", "port", "service", "username", "mode"}
    assert ana.call("DELETE", f"/api/awr/connections/{out['saved'][0]['id']}").json()["saved"] == []


def test_the_newest_database_comes_first(connected):
    dbs = connected.get("/api/awr").json()["databases"]
    assert [d["name"] for d in dbs] == ["DEMO", "OTHER"] and dbs[0]["instances"] == 3 and dbs[0]["last"].startswith("2026-12-01 12:00")
    assert "library cache lock" in connected.get("/api/awr/events", params={"dbid": fake.DBID}).json()["events"]


@pytest.mark.parametrize("kind, params, field", [
    ("awr", {"end": "2026-11-29 12:00"}, "end"), ("awr", {"start": "yesterday"}, "start"), ("awr", {"dbid": "x"}, "dbid"), ("awrsql", {"sql_id": "short"}, "sql_id"),
    ("awrquery", {"sql": "drop table t"}, "sql"), ("ractransfer", {"unit": "microseconds"}, "evidence"), ("ractransfer", {"unit": "hours", "evidence": "x"}, "unit"),
])
def test_wrong_input_is_refused_before_anything_runs(connected, kind, params, field):
    case = connected.case()
    r = connected.post(f"/api/cases/{case}/awr", {"kind": kind, "params": {**DAY, **params}})
    assert r.status_code == 422 and field in r.json()["errors"], r.text
    assert connected.get(f"/api/cases/{case}/runs").json()["runs"] == []
    assert connected.post(f"/api/cases/{case}/awr", {"kind": "vmstat", "params": DAY}).status_code == 422


# ---- AWR ---------------------------------------------------------------------------------------------
def test_the_story_of_the_synthetic_day(awr):
    r = awr("awr", compare="2026-11-23 12:00", events="library cache lock, no such event")
    found = titles(r)
    for title in ("Slow cell single block physical read", "Slow log file sync", "Slow log file parallel write", "Sessions wait for row locks", "Global cache transfers are congested", "Blocks were lost on the interconnect", "Host CPU is saturated"):
        f = found[title]
        assert f["t_from"] == to_ms(parse_time("2026-12-01 09:30")) or f["t_from"] == to_ms(parse_time("2026-12-01 10:00")), title
        assert f["t_to"] == to_ms(parse_time("2026-12-01 10:30")), title               # the end of the interval that holds the incident
    assert any("no such event" in w for w in r.warnings)
    events = {e["event"]: e for e in cells(r, "events")}
    assert "library cache lock" in events and "SQL*Net message from client" not in events
    sql = {s["sql"]: s for s in cells(r, "sql")}
    assert sql[fake.CHANGED_SQL]["plans"] == 2 and sql[fake.CHANGED_SQL]["old"] == pytest.approx(12, rel=0.01) and "UPDATE stock" in sql[fake.CHANGED_SQL]["text"]
    seg = {s["name"]: s for s in cells(r, "segments")}
    assert seg["STOCK"]["row_lock_waits_delta"] > 0 and seg["ORDER_LINES"]["part"] == "P2026_12" and "(obj# 70004)" in seg
    assert [d["day"] for d in cells(r, "days")] == ["2026-11-30", "2026-12-01"]


def test_the_average_wait_comes_from_the_counters_not_from_samples(awr):
    """The old page averaged TIME_WAITED of active session history, which only holds the long waits."""
    e = next(e for e in cells(awr("awr", end="2026-12-01 08:00"), "events") if e["event"] == "cell single block physical read")
    db = duckdb.connect(str(fake.repository()), read_only=True)
    n, us = db.execute("""SELECT SUM(b.total_waits_fg - a.total_waits_fg), SUM(b.time_waited_micro_fg - a.time_waited_micro_fg)
        FROM dba_hist_system_event a JOIN dba_hist_system_event b USING (dbid, instance_number, event_name)
        JOIN dba_hist_snapshot x ON x.dbid = a.dbid AND x.snap_id = a.snap_id AND x.instance_number = a.instance_number
        JOIN dba_hist_snapshot y ON y.dbid = b.dbid AND y.snap_id = b.snap_id AND y.instance_number = b.instance_number
        WHERE dbid = ? AND event_name = 'cell single block physical read'
          AND x.end_interval_time = TIMESTAMP '2026-11-30 12:00' AND y.end_interval_time = TIMESTAMP '2026-12-01 08:00'""", [fake.DBID]).fetchone()
    assert e["waits"] == n and e["ms"] == pytest.approx(us / n / 1000) and e["ms"] == pytest.approx(0.35, rel=0.05)


def test_a_restart_is_a_gap_not_a_drop(awr):
    r = awr("awr", start="2026-11-29 00:00", end="2026-11-29 08:00")
    assert "Instance 2 started at 2026-11-29 03:10" in titles(r)["Instance restarted"]["detail"]
    points = {s.host: s for s in r.of("aas")}
    assert len(points["demodb02"].t) == len(points["demodb01"].t) - 1
    assert to_ms(parse_time("2026-11-29 03:30")) not in points["demodb02"].t.tolist()
    assert max(points["demodb02"].v) < 20


def test_databases_with_the_same_snapshots_are_not_mixed(awr):
    """The other customer burns a million seconds of DB time per snapshot."""
    assert float(next(k["value"] for k in awr("awr").kpis if k["label"] == "Average active sessions")) < 30
    other = awr("awr", dbid=fake.OTHER, start="2026-08-25 00:00", end="2026-08-25 05:00")
    assert float(next(k["value"] for k in other.kpis if k["label"] == "Average active sessions").replace(",", "")) == pytest.approx(1e9 / 1800, rel=0.01)
    assert any("Active session history holds no samples" in w for w in other.warnings)


def test_a_period_without_snapshots_says_so(connected):
    case, ov = go(connected, "awr", start="2020-01-01 00:00", end="2020-01-02 00:00")
    assert ov["kinds"][0]["latest"]["status"] == "failed" and "no snapshots" in ov["kinds"][0]["latest"]["message"]
    again = connected.get(f"/api/cases/{case}/runs").json()["runs"][0]
    assert again["params"]["start"] == "2020-01-01 00:00" and again["params"]["repository"] == "reader@awrhost:1521/awrpdb"


def test_one_sql_and_its_new_plan(awr):
    r = awr("awrsql", sql_id=fake.CHANGED_SQL.upper())
    f = titles(r)["A new plan is slower"]
    assert "Plan 2900" in f["detail"] and "9 times the 12 ms of plan 1500" in f["detail"] and f["t_from"] == to_ms(parse_time("2026-12-01 09:30"))
    assert {(s["service"], s["inst"]) for s in cells(r, "services")} == {(s, i) for s in ("APP_OLTP", "APP_BATCH") for i in (1, 2, 3)}
    assert sum(e["pct"] for e in cells(r, "events")) == pytest.approx(100)
    assert "UPDATE stock" in r.cards[0]["rows"][0][1]
    nothing = awr("awrsql", sql_id="zzzzzzzzzzzzz")
    assert any("holds nothing about zzzzzzzzzzzzz" in w for w in nothing.warnings) and not nothing.series


# ---- RAC transfers -------------------------------------------------------------------------------------
def test_transfers_are_checked_and_kept_apart_by_container(awr):
    r = awr("ractransfer")
    data = r.extras["report"]["dataset"]
    assert data["scope"] == {"con_dbid": fake.DBID, "con_id": 0} and any("2 containers" in w for w in r.warnings)
    assert data["reconciliations"] and all(c["passed"] for c in data["reconciliations"]) and "matched independent SQL" in data["validation"]
    assert titles(r)["Block transfers are congested"]["severity"] == "critical"
    assert {(x["src"], x["dst"]) for x in cells(r, "routes")} == {(a, b) for a in (1, 2, 3) for b in (1, 2, 3) if a != b}
    other = awr("ractransfer", scope="555/3")
    assert other.extras["report"]["dataset"]["scope"] == {"con_dbid": 555, "con_id": 3} and {x["src"] for x in cells(other, "routes")} == {1}
    first = data["frames"][3]["routes"]
    route = next(x for x in first if (x["src"], x["dst"], x["class"]) == (1, 2, "data block"))
    line = next(s for s in r.of("rac:rate") if s.entity == "1 → 2")
    both = sum(x["totalRate"] for x in first if (x["src"], x["dst"]) == (1, 2))
    assert route["totalRate"] < both and any(math.isclose(v, both, rel_tol=1e-9) for v in line.v)


def test_transfer_times_need_a_verified_unit(awr):
    assert awr("ractransfer").extras["report"]["dataset"]["timeUnit"] is None
    data = awr("ractransfer", unit="microseconds", evidence="Synthetic").extras["report"]["dataset"]
    assert data["timeUnit"] == "microseconds" and all(c["passed"] for c in data["reconciliations"])
    assert any(x["avgUs"] for f in data["frames"] for x in f["routes"])


def test_missing_cache_views_do_not_stop_the_transfers(awr, monkeypatch):
    monkeypatch.setenv("FAKE_ORACLE_MISSING", "dba_hist_sga")
    r = awr("ractransfer")
    assert any("sga unavailable: ORA-00942" in w for w in r.warnings) and r.of("rac:rate") and not r.of("rac:cache")


def test_a_check_that_does_not_match_is_said_first(awr, monkeypatch):
    real = transfer.Repository.reconcile
    monkeypatch.setattr(transfer.Repository, "reconcile", lambda *a: [{**x, "cr": x["cr"] + 1} for x in real(*a)])
    r = awr("ractransfer")
    assert any("did not match" in w for w in r.warnings) and next(k for k in r.kpis if k["label"] == "Checked by SQL")["tone"] == "critical"


def test_the_transfer_report_and_its_files(connected):
    r = connected.get("/api/awr/containers", params={**DAY})
    assert r.json() == {"contexts": [0], "scopes": [f"{fake.DBID}/0", "555/3"]}
    case, ov = go(connected, "ractransfer", unit="microseconds", evidence="<script>alert(1)</script>")
    run = ov["kinds"][0]["run"]["id"]
    page = connected.get(f"/api/runs/{run}/transfer", params={"theme": "dark"})
    assert "sandbox allow-scripts" in page.headers["content-security-policy"] and 'data-theme="dark"' in page.text
    assert "<script>alert(1)" not in page.text and "https://" not in page.text.split("<body")[1].split("<script")[0]
    names = zipfile.ZipFile(io.BytesIO(connected.get(f"/api/runs/{run}/transfer/report.zip").content)).namelist()
    assert {"transfers.csv", "cache.csv", "queries.sql"} <= set(names)
    for name in ("report.html", "transfers.csv", "cache.csv", "queries.sql"):
        got = connected.get(f"/api/runs/{run}/transfer/{name}")
        assert got.status_code == 200 and "attachment" in got.headers["content-disposition"] and fake.PASSWORD not in got.text
    assert connected.get(f"/api/runs/{run}/transfer/passwd").status_code == 404


# ---- a person's own query, run -----------------------------------------------------------------------------
def test_a_query_becomes_a_chart_a_table_and_a_stored_result(connected):
    sql = """WITH e AS (SELECT * FROM dba_hist_system_event WHERE dbid = :dbid AND event_name = 'log file sync')
SELECT s.end_interval_time, e.instance_number, e.total_waits
FROM e JOIN dba_hist_snapshot s ON s.dbid = e.dbid AND s.snap_id = e.snap_id AND s.instance_number = e.instance_number
WHERE s.end_interval_time >= :from_ts AND s.end_interval_time < :to_ts"""
    case, ov = go(connected, "awrquery", sql=sql, group="INSTANCE_NUMBER", values="TOTAL_WAITS")
    run = ov["kinds"][0]["run"]["id"]
    res = connected.get(f"/api/runs/{run}").json()["result"]
    assert sorted(s["entity"] for s in res["series"]) == ["1", "2", "3"] and res["series"][0]["n"] == 48
    assert connected.get(f"/api/runs/{run}/tables/rows1").json()["total"] == 144
    assert "log file sync" in connected.get(f"/api/runs/{run}/extra/sql").json()["text"]


def test_the_message_of_the_database_reaches_the_page(connected):
    _, ov = go(connected, "awrquery", sql="select no_such_column from dba_hist_snapshot where dbid = :dbid")
    assert "ORA-00904" in ov["kinds"][0]["latest"]["message"] and ov["kinds"][0]["run"] is None
    _, ov = go(connected, "awrquery", sql="select * from dba_hist_no_such_view where dbid = :dbid")
    assert "SELECT_CATALOG_ROLE" in ov["kinds"][0]["latest"]["message"]


def test_only_so_many_rows_are_kept(awr, monkeypatch):
    monkeypatch.setattr("exatk.analyzers.awrquery.MAX_ROWS", 50)
    r = awr("awrquery", sql="select snap_id, end_interval_time from dba_hist_snapshot where dbid = :dbid")
    assert len(r.tables["rows1"]["rows"]) == 50 and any("more than 50 rows" in w for w in r.warnings) and any("covers everything" in w for w in r.warnings)
