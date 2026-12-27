"""Logs, cell files and CSV. Each test names a mistake of the old pages, or a rule a finding depends on."""
import io
import json
import lzma
import os
import subprocess
import zipfile

import numpy as np
import pytest

from exatk.analyzers.base import clock
from exatk.analyzers.limits import LIMITS
from exatk.ingest.detect import detect
from tests.conftest import ROOT


def one(res, metric, entity="", host=None):
    found = [s for s in res.of(metric) if s.entity == entity and (host is None or s.host == host)]
    assert len(found) == 1, [(s.metric, s.entity, s.host) for s in res.series]
    return found[0]


def titles(res, severity=None):
    return [f["title"] for f in res.findings if severity in (None, f["severity"])]


def rows(res, table):
    cols = [c["key"] for c in res.tables[table]["columns"]]
    return [dict(zip(cols, r)) for r in res.tables[table]["rows"]]


def test_the_sample_files_are_recognised(demo_logs):
    got = {}
    for p in demo_logs.rglob("*"):
        if p.is_file():
            got.setdefault(detect(p.name, p)[0], []).append(p.name)
    assert {k: len(v) for k, v in got.items()} == {"alert": 1, "listener": 1, "cellmetrics": 1, "csv": 1, "flashcache": 2, "ecstat": 6, "unknown": 1}
    assert got["unknown"] == ["CPUManager.zip"]          # an archive: unpacked before anything is recognised


# ---- alert log ------------------------------------------------------------------------------------
ALERT = """2026-12-01T09:59:58.000000-03:00
Thread 1 advanced to log sequence 11 (LGWR switch)
2026-12-01T10:00:05.123456-03:00
Errors in file /u01/app/x.trc  (incident=1):
ORA-00600: internal error code, arguments: [kdsgrp1], [], []
Incident details in: /u01/app/y
2026-12-01T10:02:00.000000-03:00
ORA-00604: error occurred at recursive SQL level 1
ORA-01555: snapshot too old
"""


def test_alert_lines_keep_the_time_of_their_entry(analyse):
    """The old page gave a matching line without its own time the time of the search: today."""
    res = analyse("alert", {"alert_DB1.log": ALERT})
    events = {r["code"]: r for r in rows(res, "events")}
    assert clock(events["ORA-600 [kdsgrp1]"]["t"]) == "2026-12-01 10:00:05"          # as written: not moved to UTC
    assert "Incident details" in events["ORA-600 [kdsgrp1]"]["text"]
    assert events["ORA-1555"]["host"] == "DB1"                                        # the worst code names the entry
    assert titles(res, "critical") == ["Internal error (ORA-600)"]
    assert "Snapshot too old (ORA-1555)" in titles(res, "warning") and not any("604" in t for t in titles(res))
    assert len(rows(res, "log")) == 3


def test_alert_reads_old_clocks_xml_and_compressed_files(analyse):
    old = "Tue Dec 01 10:00:05 2026\nORA-00060: Deadlock detected\nTue Dec 01 10:00:09 2026\nStarting ORACLE instance (normal)\n"
    xml = "<msg time='2026-12-01T10:00:05.000-03:00' org_id='oracle' comp_id='rdbms'\n type='UNKNOWN' level='16'>\n <txt>ORA-00060: Deadlock detected &lt;x&gt;\n </txt>\n</msg>\n"
    for name, data in {"alert_A.log": old, "alert_B.log.xz": lzma.compress(old.encode()), "alert/log.xml": xml}.items():
        res = analyse("alert", {name: data})
        assert [clock(r["t"]) for r in rows(res, "events") if r["code"] == "ORA-60"] == ["2026-12-01 10:00:05"], name


def test_alert_counts_the_same_entry_of_two_files_once_and_honours_the_period(analyse):
    res = analyse("alert", {"alert_DB1.log": ALERT, "copy/alert_DB1.log": ALERT})
    assert sum(r["count"] for r in rows(res, "groups") if r["code"] == "ORA-1555") == 1
    res = analyse("alert", {"alert_DB1.log": ALERT}, **{"from": "2026-12-01 10:01"})
    assert {r["code"] for r in rows(res, "groups")} == {"ORA-1555", "ORA-604"}


def test_clusterware_alert_log(analyse):
    text = "2026-12-01 10:00:05.123 [OCSSD(1234)]CRS-1610: Network communication with node demodb02 (2) missing for 90% of timeout interval.\n2026-12-01 10:00:09.123 [CRSD(99)]CRS-9999: whatever\n"
    res = analyse("alert", {"alert.log": text})
    assert titles(res) == ["Network heartbeat missing (CRS-1610)"]


def test_the_story_of_the_sample(analyse, demo_logs):
    res = analyse("alert", {"alert_DEMO1.log": (demo_logs / "alert_DEMO1.log").read_text()})
    assert {"Process limit reached (ORA-20)", "Interconnect message without answer"} <= set(titles(res, "critical"))
    assert "Redo logs switch too often" in titles(res)
    assert [r["text"] for r in rows(res, "changes")] == ["ALTER SYSTEM SET parallel_max_servers=128 SCOPE=BOTH SID='*';"]


# ---- listener -------------------------------------------------------------------------------------
def conn(stamp, service="APP", code=0, ip="192.0.2.9", prog="JDBC Thin Client"):
    return f"{stamp} * (CONNECT_DATA=(SERVICE_NAME={service})(CID=(PROGRAM={prog})(HOST=app1)(USER=u))) * (ADDRESS=(PROTOCOL=tcp)(HOST={ip})(PORT=1)) * establish * {service} * {code}\n"


def test_listener_counts_connections_per_minute_and_service(analyse):
    text = conn("01-DEC-2026 10:00:01") * 3 + conn("01-DEC-2026 10:00:59", "BATCH") + conn("01-DEC-2026 10:03:00")
    text += "01-DEC-2026 10:03:01 * (CONNECT_DATA=(CID=(PROGRAM=)(HOST=x)(USER=o))(COMMAND=status)(VERSION=1)) * status * 0\n"
    res = analyse("listener", {"listener.log": text})
    assert one(res, "rate", "all services").v.tolist() == [4, 0, 0, 1]                # a quiet minute is 0, status is not a connection
    assert one(res, "rate", "APP").v.tolist() == [3, 0, 0, 1]
    client = rows(res, "clients")[0]
    assert (client["ip"], client["client"], client["program"], client["user"]) == ("192.0.2.9", "app1", "JDBC Thin Client", "u")


def test_listener_errors_are_counted_once(analyse):
    text = "".join(conn(f"01-DEZ-2026 10:00:{i:02d}", code=12514) + "TNS-12514: TNS:listener does not currently know of service requested\n" for i in range(30))
    text += "01-DEZ-2026 10:05:00 * 12537\nTNS-12537: TNS:connection closed\n"
    res = analyse("listener", {"listener.log": text})                                  # month in Portuguese, as the old worker read it
    assert one(res, "failed", "TNS-12514").v.sum() == 30 and one(res, "failed", "TNS-12537").v.sum() == 1
    f = next(f for f in res.findings if "TNS-12514" in f["title"])
    assert "30 times" in f["detail"] and "192.0.2.9" in f["detail"]


def test_listener_with_iso_clock_and_a_storm(analyse):
    text = "".join(conn(f"2026-12-01T10:{m:02d}:{i % 60:02d}.123456-03:00") for m in range(5) for i in range(700 if m > 1 else 5))
    res = analyse("listener", {"listener.log": text})
    assert "Many new connections" in titles(res, "warning")


# ---- cell I/O -------------------------------------------------------------------------------------
def ecs(t, flash, disk=None, scrub=0):
    dev = [{"timestampFormatted": f"2026-12-01 {t}", "intendedDeviceType": "FD", "stats": {"reads": {"iops": flash, "bytes": flash * 1048576}}}]
    if disk is not None:
        dev.append({"timestampFormatted": f"2026-12-01 {t}", "intendedDeviceType": "HD", "stats": {"reads": {"iops": disk, "bytes": disk * 1048576}},
                    "IOReasons": {"readsIOReasons": {"SCRUB": {"iops": scrub, "bytes": scrub * 1048576}, "SMART SCAN": {"iops": disk - scrub, "bytes": (disk - scrub) * 1048576}}}})
    return f"zzz <12/01/2026 {t}> Count:1\n" + json.dumps({"celldisk stats": dev}, indent=1) + "\n"


HEAD = "# Starting Time:\t12/01/2026 10:00:00\n# Sample Interval(s):\t5\n# Collection Module:\tECStatJSONExaWatcher\n"


def test_cell_rates_use_the_real_time_and_leave_gaps(analyse):
    """The old tool divided by the interval in the heading and drew a missing disk type as zero."""
    a = HEAD + ecs("10:00:00", 1000, 100) + ecs("10:00:10", 3000, 200) + ecs("10:00:20", 5000)
    b = HEAD + ecs("10:00:30", 7000, 400) + ecs("10:00:40", 9000, 500)
    res = analyse("ecstat", {"2026_12_01_10_00_00_ECStatJSONExaWatcher_cel01.dat.xz": lzma.compress(a.encode()), "2026_12_01_10_00_30_ECStatJSONExaWatcher_cel01.dat": b})
    flash = one(res, "iops:reads", "flash (MD)", "cel01")
    assert flash.v.tolist() == [200, 200, 200, 200]                                   # over 10 s, not 5; also across the two files
    disk = one(res, "iops:reads", "hard disk (SD)")
    assert [clock(t, False) for t in disk.t] == ["10:00:10", "10:00:30", "10:00:40"]   # no sample at 10:00:20: no point, and no zero


def test_cell_restart_is_a_finding_and_not_a_rate(analyse):
    res = analyse("ecstat", {"x.dat": HEAD + ecs("10:00:00", 50_000) + ecs("10:00:10", 52_000) + ecs("10:00:20", 100) + ecs("10:00:30", 2100)})
    assert "Cell counters started again from zero" in titles(res, "warning")
    v = one(res, "iops:reads", "flash (MD)").v
    assert v[0] == 200 and np.isnan(v[1]) and v[2] == 200


def test_the_cells_of_the_sample(analyse, demo_logs):
    res = analyse("ecstat", {str(p.relative_to(demo_logs)): p.read_bytes() for p in demo_logs.rglob("*ECStatJSON*.xz")})
    assert titles(res) == ["Maintenance work uses the hard disks", "One cell does more work than the others"]
    assert res.findings[1]["host"] == "democel02"


# ---- cell metrics ---------------------------------------------------------------------------------
def test_every_metric_has_one_limit():
    """The old page judged CD_IO_BY_R_LG_SEC by 500/1000 on one tab and by 100/130 on the other."""
    r, w, t = (LIMITS[f"cellm.{m}"] for m in ("CD_IO_BY_R_LG_SEC", "CD_IO_BY_W_LG_SEC", "CD_IO_TM_R_LG_RQ"))
    assert (r.warn, r.crit, r.unit) == (w.warn, w.crit, w.unit) == (100, 130, "MB/s")
    assert (t.warn, t.crit, t.unit) == (500, 1000, "µs")
    page = {(x.tool, x.metric) for x in LIMITS.values()}
    assert len(page) == len(LIMITS)


def test_one_busy_disk_is_not_hidden_by_eleven_idle_ones(analyse):
    lines = [f"{i}\tCD_IO_BY_R_LG_SEC\tCD_{d:02d}_cel01\t{180 if d == 3 else 5}\t2026-12-01 10:{i:02d}:00" for i in range(20) for d in range(12)]
    res = analyse("cellmetrics", {"m.lst": "\n".join(lines)})
    row = rows(res, "status")[0]
    assert (row["severity"], row["where"], row["avg"] < 100) == ("critical", "cel01 CD_03_cel01", True)
    assert titles(res, "critical") == ["CD_IO_BY_R_LG_SEC is high"]


def test_units_exponents_and_order_of_the_lines(analyse):
    text = ("cel01: CD_IO_TM_R_LG_RQ\t FD_00_cel01\t 1.2E+00 ms/request\t 2026-12-01T10:02:00-03:00\n"
            "cel01: CD_IO_TM_R_LG_RQ\t FD_00_cel01\t 1,300 us/request\t 2026-12-01T10:01:00-03:00\n"
            "cel01: CD_IO_TM_R_LG_RQ\t FD_00_cel01\t 1,100.5 us/request\t 2026-12-01T10:00:00-03:00\n")
    s = one(analyse("cellmetrics", {"a.lst": text}), "CD_IO_TM_R_LG_RQ", "FD_00_cel01", "cel01")
    assert s.unit == "µs" and s.v.tolist() == [1100.5, 1300, 1200]


def test_low_flash_reads_of_an_idle_system_are_no_problem(analyse):
    def text(hd):
        return "".join(f"cel01: {m}\tSMARTIO\t{v} MB/sec\t2026-12-01T10:{i:02d}:00-03:00\n" for i in range(20) for m, v in (("SIO_IO_RD_FC_SEC", 1), ("SIO_IO_RD_HD_SEC", hd)))
    assert titles(analyse("cellmetrics", {"a.lst": text(0)})) == []
    assert any("SIO_IO_RD_FC_SEC is low" in t for t in titles(analyse("cellmetrics", {"a.lst": text(45)})))


# ---- ATP CPU --------------------------------------------------------------------------------------
def cpuman(usr, start=1796119200000):
    return json.dumps({"statNames": ["timestamp", "%usr", "%sys", "%idle", "%wio", "%steal"], "values": [[start + 60000 * i, u, 5, None if u is None else 95 - u, 0, 0] for i, u in enumerate(usr)]})


def test_atp_nodes_get_their_own_line_and_missing_is_not_zero(analyse):
    res = analyse("atpcpu", {"n1/CPUManager_20261201.json": cpuman([90, None, 92, 95]), "n2/CPUManager_20261201.json": cpuman([10, 11, 12, 13])})
    n1, n2 = one(res, "usr", host="n1"), one(res, "usr", host="n2")
    assert np.isnan(n1.v[1]) and n1.v[0] == 90 and n2.v.tolist() == [10, 11, 12, 13]
    assert [f["host"] for f in res.findings] == ["n1"]


def test_atp_nodes_without_a_name_are_told_apart_by_their_values(analyse):
    res = analyse("atpcpu", {"CPUManager_1.json": cpuman([90, 91, 92, 95]), "CPUManager_2.json": cpuman([10, 11, 12, 13])})
    assert len(res.of("busy")) == 2
    res = analyse("atpcpu", {"CPUManager_1.json": cpuman([90, 91]).replace("90,", ".5,")})       # not valid JSON, but that is what they write
    assert one(res, "usr").v.tolist() == [0.5, 91]


# ---- flash cache ----------------------------------------------------------------------------------
FC = "run_ts,cell_name,dbid,db_name,object_id,tablespace_id,cached_bytes,cached_keep_bytes,cached_write_bytes,columnar_cache_bytes,columnar_keep_bytes,hit_count,miss_count\n"


def test_hit_ratio_is_weighted(analyse):
    """The old page averaged the ratios of the objects: 50% here, although 99% of the reads were hits."""
    text = FC + "2026-12-01 10:00:00,cel01,1,DB,10,1,1048576,0,0,0,0,9900,0\n2026-12-01 10:00:00,cel01,1,DB,11,1,1048576,0,0,0,0,0,100\n"
    res = analyse("flashcache", {"fc.csv": text})
    assert next(k["value"] for k in res.kpis if k["label"] == "Hit ratio") == "99%"


def test_flashcache_script_keeps_the_columns_when_a_database_has_no_name(tmp_path, analyse):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "dcli").write_text("#!/bin/bash\ncat <<'X'\ncel01: 123\t DEMO\t 10\t 1\t 1048576\t 0\t 0\t 0\t 0\t 90\t 10\ncel01: 456\t \t 11\t 1\t 2097152\t 0\t 0\t 0\t 0\t 70\t 30\ncel02: ssh: connect to host cel02 port 22: Connection timed out after some time a b c\nX\n")
    (fake / "dcli").chmod(0o755)
    (tmp_path / "cells").write_text("cel01\ncel02\n")
    r = subprocess.run(["bash", str(ROOT / "scripts/extract_flashcache.sh"), "-g", str(tmp_path / "cells"), "-o", str(tmp_path / "out")], env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"}, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    text = (tmp_path / "out/flashcache_latest.csv").read_text()
    res = analyse("flashcache", {"fc.csv": text})
    got = {(x["db"], x["object"]): (x["mb"], x["hits"], x["misses"]) for x in rows(res, "objects")}
    assert got == {("DEMO", "(obj#10)"): (1, 90, 10), ("(no name)", "(obj#11)"): (2, 70, 30)}
    assert "timed out" in next((tmp_path / "out").glob("*.err")).read_text()


def test_flashcache_view_export_and_skew(analyse, demo_logs):
    res = analyse("flashcache", {"v.csv": "SQL> select * from fc_by_object;\nDATABASE_NAME,OWNER,OBJECT_NAME,OBJECT_TYPE,CACHED_MB,HITS,MISSES\nDB,A,T1,TABLE,600,10,90\n\n1 row selected.\n"})
    assert rows(res, "objects")[0]["mark"] == "cold"
    res = analyse("flashcache", {p.name: p.read_text() for p in demo_logs.glob("flashcache*.csv")})
    assert "Cells do not cache the same amount" in titles(res) and len(one(res, "cached_all").t) == 2


# ---- CSV ------------------------------------------------------------------------------------------
def test_csv_has_a_date_axis_and_takes_many_files(analyse, demo_logs):
    spool = (demo_logs / "ash_by_class.csv").read_text()
    res = analyse("csv", {"a.csv": spool, "b.csv": "ts;load\n01/12/2026 10:00;1.234,5\n13/12/2026 10:00;2,25\n", "c.tsv": "day\tn\n2026-12-01\t1\n2026-12-02\t2\n"})
    s = next(s for s in res.series if s.entity == "a · Cluster / 1")
    assert clock(int(s.t[0])) == "2026-12-01 09:00:00" and len(s.t) == 24
    s = next(s for s in res.series if s.entity == "b")
    assert s.v.tolist() == [1234.5, 2.25] and [clock(int(x))[:10] for x in s.t] == ["2026-12-01", "2026-12-13"]
    assert any(s.entity == "c" for s in res.series)


@pytest.mark.parametrize("order,day", [("dmy", "2026-05-01"), ("mdy", "2026-01-05"), ("", "2026-01-05")])
def test_csv_dates_that_can_be_read_both_ways(analyse, order, day):
    res = analyse("csv", {"a.csv": "d,x\n01/05/2026,1\n02/05/2026,2\n"}, order=order)
    assert clock(int(res.series[0].t[0]))[:10] == day
    assert bool([w for w in res.warnings if "day/month" in w]) == (order == "")


def test_csv_without_dates_becomes_bars(analyse):
    res = analyse("csv", {"a.csv": "EVENT,WAITS\ndb file sequential read,10\nlog file sync,30\n"})
    assert res.cards[0]["type"] == "bars" and res.cards[0]["rows"][0] == ["log file sync", 30.0]


def test_a_text_that_is_not_a_table_is_not_a_csv(tmp_path):
    for name, text in {"notes.txt": "Dear all,\nthis is a letter, with commas, here and there\nbye\n", "x.trc": "a,b\n1,2\n3,4\n"}.items():
        (tmp_path / name).write_text(text)
        assert detect(name, tmp_path / name)[0] == "unknown", name


# ---- in the app -----------------------------------------------------------------------------------
def test_old_log_entries_do_not_stretch_the_case(api, demo_logs):
    case = api.case()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in demo_logs.rglob("*"):
            if p.is_file():
                z.write(p, str(p.relative_to(demo_logs)))
    r = api.upload(case, "logs.zip", buf.getvalue())
    assert r["kinds"]["atpcpu"] == 2 and "unknown" not in r["kinds"], r
    assert api.post(f"/api/cases/{case}/analyze", {}).status_code < 300
    ov = api.wait(case)
    assert {k["kind"]: k["run"]["status"] for k in ov["kinds"]} == dict.fromkeys(["atpcpu", "ecstat", "cellmetrics", "flashcache", "alert", "listener", "csv"], "ok")
    assert clock(ov["start"]) == "2026-12-01 09:00:00" and clock(ov["end"])[:13] in ("2026-12-01 10", "2026-12-01 11")
    assert ov["apart"] == []
    assert ov["busiest"][0] >= ov["start"]
