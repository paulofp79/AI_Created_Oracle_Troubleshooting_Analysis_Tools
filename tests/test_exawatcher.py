"""The ExaWatcher analyzers. Most tests here fail on the behaviour of the tools they replace."""
import re

import numpy as np

HEAD = "# Starting Time:\t{start}\n# Sample Interval(s):\t5\n# Collection Module:\t{mod}ExaWatcher\n"
VM = "--time-- procs -----------memory---------- ---swap-- -----io---- -system-- ------cpu-----\n          r  b   swpd   free   buff  cache   si   so    bi    bo   in   cs us sy id wa st\n"


def ms(text):
    return int(np.datetime64(text.replace(" ", "T"), "ms").astype("int64"))


def of(res, metric, entity="", host=None):
    return next(s for s in res.series if s.metric == metric and s.entity == entity and (host is None or s.host == host))


def titles(res):
    return [f["title"] for f in res.findings]


def vmstat(start, rows):
    return HEAD.format(start=start, mod="Vmstat") + VM + "".join(f"{t} {r}  0      0 900000   1000   2000    {si}    0     1     2  100  200 10  5 85  0  0\n" for t, r, si in rows)


def name(mod, host="hosta", at="2026_12_01_09_00_00"):
    return f"{at}_{mod}ExaWatcher_{host}.dat"


# ---- clocks, gaps, hosts ----------------------------------------------------------------------
def test_times_go_on_after_midnight(analyse):
    res = analyse("vmstat", {name("Vmstat"): vmstat("12/01/2026 23:59:50", [("23:59:50", 1, 0), ("23:59:55", 2, 0), ("00:00:00", 3, 0), ("00:00:05", 4, 0)])})
    r = of(res, "r")
    assert r.t.tolist() == [ms("2026-12-01 23:59:50") + 5000 * i for i in range(4)]


def test_a_file_whose_first_sample_is_after_midnight(analyse):
    res = analyse("vmstat", {name("Vmstat"): vmstat("12/01/2026 23:59:58", [("00:00:03", 1, 0), ("00:00:08", 2, 0)])})
    assert of(res, "r").t[0] == ms("2026-12-02 00:00:03")


def test_two_hosts_stay_two_lines(analyse):
    res = analyse("vmstat", {name("Vmstat", "hosta"): vmstat("12/01/2026 09:00:00", [("09:00:00", 1, 0), ("09:00:05", 1, 0)]),
                             name("Vmstat", "hostb"): vmstat("12/01/2026 09:00:00", [("09:00:00", 9, 0), ("09:00:05", 9, 0)])})
    assert of(res, "r", host="hosta").v.tolist() == [1, 1] and of(res, "r", host="hostb").v.tolist() == [9, 9]


def test_the_run_queue_limit_follows_the_cpu_count(analyse):
    files = {name("Vmstat"): vmstat("12/01/2026 09:00:00", [(f"09:00:{s:02d}", 40, 0) for s in range(0, 60, 5)])}
    assert "More runnable threads than CPUs" not in titles(analyse("vmstat", files, cpus={"hosta": 340}))
    assert "More runnable threads than CPUs" in titles(analyse("vmstat", files, cpus={"hosta": 16}))


def test_swap_is_kilobytes_not_pages(analyse):
    res = analyse("vmstat", {name("Vmstat"): vmstat("12/01/2026 09:00:00", [("09:00:00", 1, 500), ("09:00:05", 1, 500)])})
    assert of(res, "si").unit == "KB/s"


# ---- iostat -----------------------------------------------------------------------------------
IO = "\n{t}\navg-cpu:  %user   %nice %system %iowait  %steal   %idle\n           1.00    0.00    1.00    0.00    0.00   98.00\n\n"


def test_iostat_reads_the_columns_the_file_has(analyse):
    old = "Device:         rrqm/s   wrqm/s     r/s     w/s    rkB/s    wkB/s avgrq-sz avgqu-sz   await r_await w_await  svctm  %util\nsda               0.00     0.00  100.00   50.00  2048.00  1024.00     8.00     0.10    1.00    2.00    3.00   0.10  10.00\n"
    new = "Device            r/s     w/s     rMB/s     wMB/s   rrqm/s   wrqm/s  %rrqm  %wrqm r_await w_await aqu-sz rareq-sz wareq-sz  svctm  %util\nsda            100.00   50.00      2.00      1.00     0.00     0.00   0.00   0.00    2.00    3.00   0.10     8.00     8.00   0.10  10.00\n"
    for table in (old, new):
        text = HEAD.format(start="12/01/2026 11:59:50 PM", mod="Iostat") + "".join(IO.format(t=t) + table for t in ("12/01/2026 11:59:50 PM", "12/01/2026 11:59:55 PM", "12/02/2026 12:00:00 AM"))
        res = analyse("iostat", {name("Iostat"): text})
        assert of(res, "mbps", "sda").v[-1] == 3 and of(res, "iops", "sda").v[-1] == 150 and of(res, "r_await", "sda").v[-1] == 2
        assert of(res, "iops", "sda").t[-1] == ms("2026-12-02 00:00:00")


# ---- counters ---------------------------------------------------------------------------------
def rds(host, rows, mod="RDSinfo"):
    text = HEAD.format(start="12/01/2026 09:00:00", mod=mod)
    for t, values in rows:
        text += f"zzz <12/01/2026 {t}> Count:0\n===/usr/bin/rds-info -c===\nCounters:\n" + "".join(f"   {k}   {v}\n" for k, v in values.items())
    return {name("RDSinfo", host): text}


def test_rds_counters_of_two_hosts_do_not_mix(analyse):
    """Taken together the values look like huge jumps; each host alone did not move."""
    files = {**rds("hosta", [(f"09:0{i}:00", {"send_queue_full": 5}) for i in range(5)]), **rds("hostb", [(f"09:0{i}:30", {"send_queue_full": 900000}) for i in range(5)])}
    res = analyse("rds", files)
    assert res.findings == [] and not res.of("counter")


def test_an_rds_reset_is_not_an_increase(analyse):
    values = [100, 200, 300, 5, 105, 205]
    res = analyse("rds", rds("hosta", [(f"09:0{i}:00", {"ib_tx_ring_full": v}) for i, v in enumerate(values)]))
    row = res.tables["counters"]["rows"][0]
    assert row[1:3] == ["ib_tx_ring_full", 400.0] and any("reset 1 time" in w for w in res.warnings)
    assert np.isnan(res.of("counter")[0].v[2])


def test_an_rds_level_is_not_a_counter(analyse):
    res = analyse("rds", rds("hosta", [(f"09:{i:02d}:00", {"ib_rx_total_frags": 1000 + 400 * (i % 2)}) for i in range(20)]))
    assert not res.of("counter") and res.of("level")[0].v.max() == 1400 and not res.warnings


PING = "zzz <12/01/2026 {t}> Count:0\n===/usr/bin/rds-info -c===\n   x_y   1\n"


def test_rds_probes_overlapping_files_and_unknown_addresses(analyse):
    line = "[INFO:2026-12-01-09:00:01] numactl rds-ping -c 1 -i 5 -Q {q} -I 192.0.2.1 192.0.2.2:   1: {us} usec\n"
    text = HEAD.format(start="12/01/2026 09:00:00", mod="RDSinfo") + PING.format(t="09:00:00") + line.format(q=0, us=100) + line.format(q=2, us=300) + "[INFO:2026-12-01-09:00:02] rds-ping -Q 0 broken line\n" + PING.format(t="09:01:00")
    res = analyse("rds", {name("RDSinfo"): text, name("RDSinfo", at="2026_12_01_09_00_01"): text})
    probes = res.extras["probes"]
    assert probes["routes"] == [("192.0.2.1", "192.0.2.2")] and probes["rows"] == [[[0, 0, 100.0], [0, 1, 300.0]]]
    assert res.tables["routes"]["rows"][0][3:7] == [2, 200.0, np.percentile([100, 300], 95), 300.0]


def netstat(rows):
    text = HEAD.format(start="12/01/2026 09:00:00", mod="Netstat")
    for t, octets, sent, again, drops in rows:
        text += (f"zzz <12/01/2026 {t}> Count:0\nKernel Interface table\nIface             MTU    RX-OK RX-ERR RX-DRP RX-OVR    TX-OK TX-ERR TX-DRP TX-OVR Flg\nbondeth0         1500 100      0      {drops} 0      100      0      0      0 BMRU\n"
                 f"Tcp:\n    {sent} segments sent out\n    {again} segments retransmitted\nIpExt:\n    InOctets: {octets}\n    OutOctets: {octets}\n"
                 f"Active UNIX domain sockets (only servers)\nProto RefCnt Flags       Type       State         I-Node   Path\nunix  2      [ ACC ]     STREAM     LISTENING     {octets % 99991}    /run/x\n")
    return {name("Netstat"): text}


def test_netstat_rates_gaps_and_socket_lines(analyse):
    rows = [(f"09:0{i}:00", 10 ** 9 * i, 10 ** 6 * i, 100 * i, 0) for i in range(5)] + [("09:40:00", 10 ** 12, 10 ** 9, 10 ** 8, 0), ("09:41:00", 10 ** 12 + 10 ** 9, 10 ** 9 + 10 ** 6, 10 ** 8 + 100, 0)]
    res = analyse("netstat", netstat(rows))
    total = of(res, "total")
    assert abs(total.v[0] - 2 * 8e9 / 60 / 1e6) < 1e-6
    assert np.isnan(total.v[4])                                # half an hour without samples is unknown, not a rate
    assert not res.of("if_errors") and "TCP segments are sent again" not in titles(res)
    assert {s.entity for s in res.series if s.metric in ("rx_ok", "if_errors")} <= {"bondeth0"}


def test_netstat_finds_retransmissions_and_drops(analyse):
    res = analyse("netstat", netstat([(f"09:0{i}:00", 10 ** 9 * i, 10 ** 6 * i, 20_000 * i, 700 * i) for i in range(6)]))
    assert {"TCP segments are sent again", "Interface errors or drops"} <= set(titles(res))


# ---- the rest ---------------------------------------------------------------------------------
def test_edvstat_without_data_is_a_gap_not_zero(analyse):
    row = "  Total 0.00 |  0.00  0.00 0.00 0.00 |  0.00 0.00 (  0.00%)  (  0.00%) |  0.00  0.00 0.00 0.00  (  0.00%) |  0.00  0.00 0.00 0.00  (  0.00%) |  0.00  0.00 0.00 0.00  (  0.00%)\n"
    text = HEAD.format(start="12/01/2026 09:00:00", mod="EdvStat") + "# Collection Command:\tedvstat -t 60 30\nzzz <12/01/2026 09:00:00> Count:30\n" + ("ERROR: cellsrvstat returned NULL data\n12/31/1969 09:00:00 PM\navg-cpu:   %user %nice %system %iowait %steel  %idle\n  10.0 0.0 5.0 0.0 0.0 85.0\n\n" + row) * 3
    res = analyse("edvstat", {name("EdvStat"): text})
    assert not res.of("iops") and of(res, "cpu", "user").t.tolist() == [ms("2026-12-01 09:00:00") + 60_000 * i for i in range(3)]


def test_top_tells_threads_from_processes(analyse):
    """The command line of top itself, with -H in it, is one of the processes listed."""
    head = "zzz <12/01/2026 09:00:0{i}> Count:1\ntop - 09:00:0{i} up 1 day,  1:00,  0 users,  load average: 1.00, 1.00, 1.00\n{what}: 10 total,   1 running, 9 sleeping,   0 stopped,   0 zombie\n%Cpu(s):  1.6 us,  0.9 sy,  0.0 ni, 97.4 id,  0.0 wa,  0.0 hi,  0.1 si,  0.0 st\n\n   PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND\n  100 oracle    20   0   1g 1000 1000 R 334.0   0.0   0:00.88 ora_lms0_demo1\n  101 root      20   0   1g 1000 1000 R  10.0   0.0   0:00.88 /usr/bin/top -b -c -H -n 1\n\n"
    limit = [t for t in titles(analyse("toppid", {name("TopPid"): HEAD.format(start="12/01/2026 09:00:00", mod="TopPid") + "".join(head.format(i=i, what="Tasks") for i in range(9))})) if "one CPU" in t]
    assert limit == []
    limit = [t for t in titles(analyse("top", {name("Top"): HEAD.format(start="12/01/2026 09:00:00", mod="Top") + "".join(head.format(i=i, what="Threads") for i in range(9))})) if "one CPU" in t]
    assert limit != []


def test_files_that_hold_nothing_give_a_result_that_says_so(analyse):
    from exatk.ingest.detect import MODULES
    silent = []
    for mod, kind in MODULES.items():
        for content in ("", HEAD.format(start="12/01/2026 09:00:00", mod=mod), HEAD.format(start="", mod=mod) + "zzz <garbage> Count:x\n\x00\xff broken | line ( 5\n" * 3):
            res = analyse(kind, {name(mod): content})
            if not res.warnings or res.findings:
                silent.append(kind)
    assert silent == []


def test_the_order_of_files_does_not_matter(analyse, demo):
    from exatk.ingest.detect import MODULES
    for folder in sorted(demo.iterdir()):
        mod = folder.name.split(".")[0]
        files = {p.name: p.read_bytes() for p in sorted(folder.iterdir())}
        a, b = analyse(MODULES[mod.lower()], files), analyse(MODULES[mod.lower()], dict(reversed(files.items())))
        assert [f["title"] + f["detail"] for f in a.findings] == [f["title"] + f["detail"] for f in b.findings], mod
        key = lambda s: (s.metric, s.host, s.entity)  # noqa: E731
        for x, y in zip(sorted(a.series, key=key), sorted(b.series, key=key), strict=True):
            assert key(x) == key(y) and np.array_equal(x.t, y.t) and np.array_equal(x.v, y.v, equal_nan=True), (mod, key(x))


def test_no_finding_on_a_quiet_host(tmp_path, analyse):
    """The first 45 minutes of the sample are healthy."""
    from datetime import datetime

    from exatk.ingest.detect import MODULES
    from tools.make_sample import Sample
    root = Sample(tmp_path, datetime(2026, 12, 1, 22, 0), 45).exawatcher()
    found = {}
    for folder in sorted(root.iterdir()):
        res = analyse(MODULES[re.sub(r"\..*", "", folder.name).lower()], {p.name: p.read_bytes() for p in folder.iterdir()}, cpus={"demodb01": 16})
        serious = [f["title"] for f in res.findings if f["severity"] != "info"]
        if serious:
            found[folder.name] = serious
    assert found == {}


def test_vmstat_file_that_is_still_being_written(analyse):
    """It holds `vmstat 5 2` per marker without clocks; the first row of each run is the average since boot."""
    text = HEAD.format(start="12/01/2026 09:00:00", mod="Vmstat")
    for i in range(6):
        text += f"zzz <12/01/2026 09:00:{i * 5:02d}> Count:{i}\n" + "\n".join(VM.split("\n")[0:2]).replace("--time-- ", "") + "\n99  0      0 1 1 1    0    0     1     2  100  200 10  5 85  0  0\n" + (f" {i}  0      0 1 1 1    0    0     1     2  100  200 10  5 85  0  0\n" if i < 5 else "")
    r = of(analyse("vmstat", {name("Vmstat"): text}), "r")
    assert r.v.tolist() == [0, 1, 2, 3, 4] and r.t.tolist() == [ms("2026-12-01 09:00:00") + 5000 * i for i in range(5)]


def test_a_date_that_does_not_exist_is_never_guessed(analyse):
    """02-30 must not turn into the 2nd of March. A sample between good ones is left out, not moved."""
    good = [f"zzz <12/01/2026 09:0{i}:00> Count:0\n===/usr/bin/rds-info -c===\nCounters:\n   send_queue_full   {5 + i}\n" for i in range(3)]
    bad = "zzz <02/30/2026 09:05:00> Count:0\n===/usr/bin/rds-info -c===\nCounters:\n   send_queue_full   900\n"
    res = analyse("rds", {name("RDSinfo"): HEAD.format(start="12/01/2026 09:00:00", mod="RDSinfo") + "".join(good) + bad})
    assert max(int(t) for s in res.series for t in s.t) == ms("2026-12-01 09:02:00")
