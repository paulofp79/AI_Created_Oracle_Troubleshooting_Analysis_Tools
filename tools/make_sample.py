#!/usr/bin/env python3
"""Makes a synthetic capture: an invented database server and its cells, two hours, one incident.

    python tools/make_sample.py [folder] [--start "2026-12-01 09:00"] [--minutes 120]

Every name and address is made up (192.0.2.x and 198.51.100.x are reserved for documentation).

The story, minutes after the start:
  50 to 80   a batch job starts: CPU goes to 97%, the run queue grows, memory runs low and the host swaps
  55 to 75   the local disk sdb gets slow (40 ms), NFS retransmits
  60 to 70   packets are lost: TCP retransmissions, RoCE out_of_sequence, slow RDS probes, reassembly failures
  70         RDS counters restart from zero (a driver reload), a RoCE port is down for one sample, a VIP moves away
The logs and cell files tell the same story: a connection storm fills PROCESSES, redo logs switch too often, and an
instance loses contact with the other one. The alert log also holds an ORA-600 from some days before.
"""
from __future__ import annotations

import argparse
import json
import lzma
import random
import tarfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

HOST, CPUS = "demodb01", 16
MEM = 128 * 1024 * 1024                          # kB
LINUX = f"Linux 5.15.0-300.0.0.el8uek.x86_64 ({HOST}) \t{{:%m/%d/%Y}} \t_x86_64_\t({CPUS} CPU)\n"
CELLS = ["192.0.2.21", "192.0.2.22", "192.0.2.23"]
NODES = ["192.0.2.11", "192.0.2.12"]


class Sample:
    def __init__(self, folder: Path, start: datetime, minutes: int, seed: int = 7) -> None:
        self.start, self.minutes, self.rnd = start, minutes, random.Random(seed)
        self.host = HOST
        self.root = folder / f"ExaWatcher_{HOST}_{start:%Y-%m-%d_%H_%M_%S}_{minutes // 60}h{minutes % 60:02d}m00s"

    # ---- the story ---------------------------------------------------------------------------
    def during(self, t: datetime, a: float, b: float) -> bool:
        return a <= (t - self.start).total_seconds() / 60 < b

    def at(self, minutes: float) -> datetime:
        return self.start + timedelta(minutes=minutes)

    def near(self, v: float, share: float = 0.1) -> float:
        return max(0.0, v * (1 + self.rnd.uniform(-share, share)))

    # ---- files: one per hour, as ExaWatcher writes them --------------------------------------
    def write(self, name: str, every: int, body, command: str = "", misc: str = "") -> None:
        folder = self.root / f"{name}.ExaWatcher"
        folder.mkdir(parents=True, exist_ok=True)
        for first in range(0, self.minutes, 60):
            t0 = self.at(first) + timedelta(seconds=self.rnd.randrange(1, 4))
            n = min(60, self.minutes - first) * 60 // every
            text = "\n".join([
                "#" * 60, f"# Starting Time:\t{t0:%m/%d/%Y %H:%M:%S}", f"# Sample Interval(s):\t{every}", "# Version:\t\t26.1.0.0.0.000000", f"# Archive Count:\t{n}",
                f"# Collection Module:\t{name}ExaWatcher", f"# Collection Command:\t{command or name.lower()}", *([f"# Misc Info: {misc}"] if misc else []), "#" * 60, ""])
            text += body(t0, [t0 + timedelta(seconds=every * i) for i in range(n)])
            (folder / f"{t0:%Y_%m_%d_%H_%M_%S}_{name}ExaWatcher_{self.host}.dat.xz").write_bytes(lzma.compress(text.encode(), preset=1))

    def each(self, name: str, every: int, block, command: str = "") -> None:
        """A collector that writes one `zzz` marker per sample."""
        self.write(name, every, lambda t0, times: "".join(f"zzz <{t:%m/%d/%Y %H:%M:%S}> Count:{i}\n{block(t)}\n" for i, t in enumerate(times)), command)

    def nested(self, name: str, every: int, block, command: str = "") -> None:
        self.write(name, every, lambda t0, times: f"zzz <{t0:%m/%d/%Y %H:%M:%S}> Count:{len(times)}\n[INFO] Flexible sampling model enabled. The sampling interval and count is subject to change due to system workload.\n"
                   + "".join(f"   zzz <{t:%m/%d/%Y %H:%M:%S}> subcount: {i}\n{block(t)}\n" for i, t in enumerate(times)), command)

    # ---- compute -----------------------------------------------------------------------------
    def cpu(self, t: datetime) -> tuple[float, float, float, float, float]:
        """user, system, I/O wait, soft, steal of the whole host"""
        if self.during(t, 50, 80):
            return self.near(74, .04), self.near(18, .05), self.near(1.5), self.near(2.5), self.near(0.4)
        return self.near(22), self.near(7), self.near(0.6), self.near(0.9), 0.0

    def mpstat(self, t0: datetime, times: list[datetime]) -> str:
        out = [f"zzz <{t0:%m/%d/%Y %H:%M:%S}> Count:{len(times)}\n" + LINUX.format(t0) + "\n"]
        for t in times:
            u, s, w, soft, steal = self.cpu(t)
            t += timedelta(seconds=10)
            out.append(f"{t:%I:%M:%S %p}  CPU    %usr   %nice    %sys %iowait    %irq   %soft  %steal  %guest  %gnice   %idle\n")
            rows = [("all", u, s, w, soft, steal)]
            for c in range(CPUS):
                k = self.rnd.uniform(.85, 1.15)
                rows.append((str(c), min(u * k, 78), min(s * k, 18), w, soft * 6 if c == 2 else soft * .6, steal))
            for name, *v in rows:
                a, b, c_, d, e = v
                out.append(f"{t:%I:%M:%S %p}  {name:>3} {a:7.2f}    0.00 {b:7.2f} {c_:7.2f}    0.00 {d:7.2f} {e:7.2f}    0.00    0.00 {max(0, 100 - a - b - c_ - d - e):7.2f}\n")
            out.append("\n")
        return "".join(out)

    def vmstat(self, t0: datetime, times: list[datetime]) -> str:
        out = ["--time-- procs -----------memory---------- ---swap-- -----io---- -system-- ------cpu-----\n          r  b   swpd   free   buff  cache   si   so    bi    bo   in   cs us sy id wa st\n"]
        for t in times:
            u, s, w, _, st = self.cpu(t)
            busy, swap = self.during(t, 50, 80), self.during(t, 62, 74)
            free, _, used = self.memory(t)
            out.append(f"{t:%H:%M:%S} {int(self.near(46 if busy else 5, .3)):2d} {int(self.near(14 if self.during(t, 55, 75) else .4, .5)):2d} {used:6d} {free:8d} 820000 9400000 "
                       f"{int(self.near(2600 if swap else 0)):4d} {int(self.near(5200 if swap else 0)):4d} {int(self.near(900)):5d} {int(self.near(1800)):5d} {int(self.near(52000)):6d} {int(self.near(71000)):6d} {u:.0f} {s:.0f} {max(0, 100 - u - s - w - st):.0f} {w:.0f} {st:.0f}\n")
        return "".join(out)

    def memory(self, t: datetime) -> tuple[int, int, int]:
        """free, available, swap used (kB)"""
        if self.during(t, 55, 80):
            return int(self.near(1.3e6, .05)), int(self.near(4.6e6, .05)), 5_200_000
        return int(self.near(16e6, .02)), int(self.near(24e6, .02)), 5_200_000 if self.during(t, 80, 1e9) else 0

    def meminfo(self, t: datetime) -> str:
        free, avail, swap = self.memory(t)
        rows = {"MemTotal": MEM, "MemFree": free, "MemAvailable": avail, "Buffers": 820000, "Cached": 9400000, "SwapCached": 0, "Active": 6100000, "Inactive": 11200000, "SwapTotal": 16777212, "SwapFree": 16777212 - swap,
                "Dirty": int(self.near(3100)), "Writeback": 0, "AnonPages": 98_000_000 - 67_000_000 - avail // 2, "Mapped": 2100000, "Shmem": 1900000, "Slab": 1700000, "SReclaimable": 1100000, "SUnreclaim": 600000,
                "KernelStack": 48000, "PageTables": int(self.near(1.9e6, .03)), "Committed_AS": 41000000, "VmallocTotal": 34359738367, "AnonHugePages": 0}
        text = "".join(f"{k + ':':<16}{v:>10} kB\n" for k, v in rows.items())
        return text + "HugePages_Total:   32768\nHugePages_Free:      512\nHugePages_Rsvd:      256\nHugePages_Surp:        0\nHugepagesize:       2048 kB\n"

    def numa(self, t: datetime) -> str:
        n = int((t - self.start).total_seconds())
        free = self.memory(t)[0] / 1024
        rows = {"MemTotal": (65536, 65536), "MemFree": (free * .3, free * .7), "MemUsed": (65536 - free * .3, 65536 - free * .7), "FilePages": (4700, 4500), "AnonPages": (9000, 8000), "Shmem": (900, 950),
                "PageTables": (980, 900), "Slab": (800, 860), "HugePages_Total": (32768, 32768), "HugePages_Free": (100, 924), "HugePages_Surp": (0, 0)}
        stat = {"Numa_Hit": (9e6 + n * 40, 9e6 + n * 36), "Numa_Miss": (n * .2, 0), "Numa_Foreign": (0, n * .2), "Interleave_Hit": (450, 451), "Local_Node": (9e6 + n * 39, 9e6 + n * 35), "Other_Node": (7e4 + n * .4, 7e4 + n * .2)}
        head = "                          Node 0          Node 1           Total\n                 --------------- --------------- ---------------\n"

        def lines(d: dict) -> str:
            return "".join(f"{k:<16} {a:15.2f} {b:15.2f} {a + b:15.2f}\n" for k, (a, b) in d.items())
        return "===== numastat -m -n =====\nPer-node system memory usage (in MBs):\n" + head + lines(rows) + "\nPer-node numastat info (in MBs):\n" + head + lines(stat)

    def _procs(self, t: datetime) -> list[tuple[int, str, str, str, float, str]]:
        """pid, user, state, command, CPU %, wait"""
        busy = self.during(t, 50, 80)
        rows = [(1, "root", "S", "/usr/lib/systemd/systemd --switched-root", .1, "ep_poll"), (2210, "root", "S", "/u01/app/23.0.0/grid/bin/ohasd.bin reboot", 1.2, "futex_wait"),
                (2410, "grid", "S", "asm_lmon_+ASM1", .6, "poll_schedule"), (2990, "grid", "S", "/u01/app/23.0.0/grid/bin/tnslsnr LISTENER -no_crs_notify -inherit", .4, "ep_poll"),
                (3101, "oracle", "S", "ora_pmon_demo1", .2, "ep_poll"), (3180, "oracle", "S", "ora_lgwr_demo1", 6 if busy else 2, "read_events"), (3190, "oracle", "S", "ora_ckpt_demo1", .5, "read_events")]
        rows += [(3200 + i, "oracle", "S", f"ora_lms{i}_demo1", self.near(28 if busy else 9), "poll_schedule") for i in range(2)]
        rows += [(3300 + i, "oracle", "S", f"ora_dbw{i}_demo1", self.near(9 if busy else 3), "read_events") for i in range(2)]
        rows += [(8000 + i, "oracle", "R" if busy or i % 4 == 0 else "S", "oracledemo1 (LOCAL=NO)", self.near(52 if busy else 26, .5), "-") for i in range(24 if busy else 12)]
        rows += [(9000 + i, "oracle", "S", "oracledemo1 (LOCAL=NO)", 0, "sk_wait_data") for i in range(60)]
        if busy:
            rows += [(9500 + i, "oracle", "R", f"ora_p00{i}_demo1", self.near(48), "-") for i in range(8)] + [(9700, "root", "R", "/usr/bin/gzip /backup/demo/export.dmp", 99.2, "-")]
        if self.during(t, 55, 75):
            rows += [(9800 + i, "root", "D", "tar cf /nfs/backup/logs.tar /var/log", .3, "nfs_wait_bit_killable") for i in range(3)]
        return rows

    def top(self, threads: bool):
        def block(t: datetime) -> str:
            u, s, w, soft, st = self.cpu(t)
            procs, free = self._procs(t), self.memory(t)
            load = self.near(58 if self.during(t, 52, 80) else 6, .08)
            n = 1400 if threads else 760
            head = (f"top - {t:%H:%M:%S} up 41 days,  3:12,  2 users,  load average: {load:.2f}, {load * .95:.2f}, {load * .8:.2f}\n{'Threads' if threads else 'Tasks'}: {n} total, {sum(p[2] == 'R' for p in procs)} running, {n - 40} sleeping,   0 stopped,   1 zombie\n"
                    f"%Cpu(s): {u:4.1f} us, {s:4.1f} sy,  0.0 ni, {max(0, 100 - u - s - w - soft - st):4.1f} id, {w:4.1f} wa,  0.0 hi, {soft:4.1f} si, {st:4.1f} st\n"
                    f"MiB Mem : {MEM / 1024:8.1f} total, {free[0] / 1024:8.1f} free, {(MEM - free[1]) / 1024:8.1f} used,  9980.0 buff/cache\nMiB Swap:  16384.0 total, {16384 - free[2] / 1024:8.1f} free, {free[2] / 1024:8.1f} used. {free[1] / 1024:8.1f} avail Mem\n\n"
                    "   PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND\n")
            return head + "".join(f"{pid:6d} {user:<8}  20   0   66.1g 128476 112712 {state} {cpu:5.1f}   0.1  12:01.31 {cmd}\n" for pid, user, state, cmd, cpu, _ in sorted(procs, key=lambda p: -p[4]) if cpu > .3)
        return block

    def ps(self, t: datetime) -> str:
        head = "F S RUSER       PID   PPID  C PSR PRI  NI ADDR   RSS    SZ WIDE-WCHAN-COLUMN STIME TT           TIME COMMAND              PIDNS CMD\n"
        return head + "".join(f"0 {s} {user:<8} {pid:6d}      1  {min(int(cpu), 99):d}   3  19   0    - 128476 60621 {wait[:17]:<17} Nov20 ?        00:12:01 {cmd.split('/')[-1].split(' ')[0][:15]:<15} 4026531836 {cmd}\n" for pid, user, s, cmd, cpu, wait in self._procs(t))

    def lsof(self, t: datetime) -> str:
        leak = 40 + int((t - self.start).total_seconds() / 60) * 6
        rows = [("java", 5100, "grid", f"{i}u", "IPv4", f"TCP 192.0.2.11:{20000 + i}->198.51.100.7:443 (CLOSE_WAIT)") for i in range(leak)]
        rows += [(f"oracle_{9000 + i}_d", 9000 + i, "oracle", "26u", "IPv4", f"TCP 192.0.2.11:1521->198.51.100.{i + 1}:{40000 + i} (ESTABLISHED)") for i in range(60)]
        rows += [("rsyslogd", 1450, "root", "8w", "REG", "/var/log/messages-old (deleted)")]
        return "COMMAND            PID   PPID   USER   FD   TYPE    DEVICE SIZE/OFF NLINK NODE NAME\n" + "".join(f"{c[:15]:<15} {pid:6d}      1 {u:<6} {fd:>4} {ty:>5} 523329255      0t0        {name}\n" if ty != "REG"
                       else f"{c[:15]:<15} {pid:6d}      1 {u:<6} {fd:>4} {ty:>5}     249,3 734003200     0 1201 {name}\n" for c, pid, u, fd, ty, name in rows)

    # ---- storage -----------------------------------------------------------------------------
    def _disk(self, t: datetime, dev: str) -> tuple[float, float, float, float, float, float]:
        """reads/s, writes/s, MB/s read, MB/s written, ms per read, ms per write"""
        if dev == "nvme0n1":
            return self.near(900), self.near(400), self.near(7.0), self.near(6.2), self.near(.2), self.near(.1)
        slow = dev == "sdb" and self.during(t, 55, 75)
        k = 4 if slow else 1
        return self.near(6 * k), self.near(38 * k), self.near(.3 * k), self.near(.9 * k), self.near(41 if slow else 1.2, .25), self.near(58 if slow else 2.1, .25)

    def iostat(self, t0: datetime, times: list[datetime]) -> str:
        out = [f"zzz <{t0:%m/%d/%Y %H:%M:%S}> Count:{len(times)}\n" + LINUX.format(t0)]
        for t in times:
            u, s, w, _, st = self.cpu(t)
            out.append(f"\n{t:%m/%d/%Y %I:%M:%S %p}\navg-cpu:  %user   %nice %system %iowait  %steal   %idle\n          {u:6.2f}    0.00  {s:6.2f}  {w:6.2f}  {st:6.2f}  {max(0, 100 - u - s - w - st):6.2f}\n\n"
                       "Device            r/s     w/s     rMB/s     wMB/s   rrqm/s   wrqm/s  %rrqm  %wrqm r_await w_await aqu-sz rareq-sz wareq-sz  svctm  %util\n")
            for dev in ("sda", "sdb", "nvme0n1"):
                r, w_, rmb, wmb, ra, wa = self._disk(t, dev)
                queue = (r * ra + w_ * wa) / 1000
                out.append(f"{dev:<14} {r:7.2f} {w_:7.2f} {rmb:9.2f} {wmb:9.2f}     0.00     1.20   0.00   3.10 {ra:7.2f} {wa:7.2f} {queue:6.2f} {rmb * 1024 / max(r, .01):8.2f} {wmb * 1024 / max(w_, .01):8.2f}   0.20 {min(100, 12 * queue + 1):6.2f}\n")
        return "".join(out)

    def diskinfo(self):
        total = {d: [0.0] * 8 for d in ("sda", "sdb", "nvme0n1")}

        def block(t: datetime) -> str:
            out = []
            for i, (dev, c) in enumerate(total.items()):
                r, w, rmb, wmb, ra, wa = self._disk(t, dev)
                for k, v in enumerate((r * 30, rmb * 30 * 2048, r * 30 * ra, w * 30, wmb * 30 * 2048, w * 30 * wa, min(30000, (r * ra + w * wa) * 3), (r * ra + w * wa) * 30)):
                    c[k] += v
                a = [int(x) for x in c]
                out.append(f"   8 {i * 16:7d} {dev} {a[0]} 0 {a[1]} {a[2]} {a[3]} 0 {a[4]} {a[5]} 0 {a[6]} {a[7]} 0 0 0 0 0 0\n")
            return "".join(out)
        return block

    def nfs(self, t: datetime) -> str:
        bad = self.during(t, 55, 75)
        ops, rtt = self.near(120 if bad else 25), self.near(180 if bad else 3)
        again = int(ops * .03) if bad else 0
        line = "{:<6}             ops/s            kB/s           kB/op         retrans    avg RTT (ms)    avg exe (ms)  avg queue (ms)          errors\n"

        def row(o: float) -> str:
            return f"{o:24.3f}{o * 64:16.3f}{64.0:16.3f}{again:9d} ({100 * again / max(o, 1):.1f}%){rtt:16.3f}{rtt * 1.4:16.3f}{rtt * .1:16.3f}        0 (0.0%)\n"
        return f"\nnas01.example.com:/export/backup mounted on /nfs/backup:\n\n           ops/s       rpc bklog\n{ops + 2:16.3f}           0.000\n\n" + line.format("read:") + row(ops * .1) + line.format("write:") + row(ops)

    def acfs(self, t: datetime) -> str:
        size = 500 * 1024 ** 3
        free = int(size * (.17 - .0004 * (t - self.start).total_seconds() / 60))
        return ("====== acfsutil info fs ======\n/acfs01\n    ACFS Version: 23.0.0.0.0\n    on-disk version:       53.0\n    flags:        MountPoint,Available\n    mount time:      Tue Nov  3 08:11:02 2026\n    number of nodes:       2\n"
                f"    total size:   {size}  ( 500.00 GB )\n    total free:   {free}  ( {free / 1024 ** 3:.2f} GB ) ( {100 * free / size:.2f}% free )\n    primary volume: /dev/asm/acfsvol01-100\n        state:                 Available\n        ADVM redundancy:       high\n    number of snapshots:  0\n    replication status: Disabled\n    compression status: Disabled\n")

    def edvstat(self, t0: datetime, times: list[datetime]) -> str:
        out = [f"zzz <{t0:%m/%d/%Y %H:%M:%S}> Count:{len(times)}\n", f"Linux 5.15.0-300.0.0.el8uek.x86_64 EDV Base Version  ({HOST}) Online Version  {t0:%m/%d/%Y %I:%M:%S %p} _x86_64_ ({CPUS} CPU)\n"]
        for t in times:
            u, s, w, _, st = self.cpu(t)
            k = 5 if self.during(t, 50, 80) else 1
            out.append(f"\n{t:%m/%d/%Y %I:%M:%S %p}\navg-cpu:   %user %nice %system %iowait %steal  %idle\n           {u:.2f}  0.00   {s:.2f}    {w:.2f}   {st:.2f}  {max(0, 100 - u - s - w - st):.2f}\n\n"
                       "                        |         Total         |               RDMA              |            XRMEMCache            |            FlashCache            |               Disk              \n"
                       "Kernel_device_file  tps | rMB/s wMB/s  rMB  wMB | rMB/s  rMB  Hit_Rate Usage_Rate | rMB/s wMB/s  rMB  wMB Usage_Rate | rMB/s wMB/s  rMB  wMB Usage_Rate | rMB/s wMB/s  rMB  wMB Usage_Rate\n")
            for dev, share in (("edv1!vol1", .6), ("edv1!vol2", .4), ("Total", 1.0)):
                r, w_ = self.near(80 * k * share), self.near(30 * k * share)
                out.append(f"{dev} {self.near(900 * k * share):.2f} | {r:.2f} {w_:.2f} {r * 60:.2f} {w_ * 60:.2f} | {r * .5:.2f} {r * 30:.2f} ( 71.00%)  ( 50.00%) | {r * .1:.2f} 0.00 0.00 0.00  ( 10.00%) | {r * .35:.2f} {w_:.2f} 0.00 0.00  ( 35.00%) | {r * .05:.2f} 0.00 0.00 0.00  (  5.00%)\n")
            out.append("\nShowing 2 of 2 devices\n")
        return "".join(out)

    # ---- network -----------------------------------------------------------------------------
    def netstat(self):
        c = dict.fromkeys(("in", "out", "sin", "sout", "again", "frag", "udp", "time", "rx", "tx", "drop"), 0.0)

        def block(t: datetime) -> str:
            bad, busy = self.during(t, 60, 70), self.during(t, 50, 80)
            mb = self.near(180 if busy else 60)
            seg = self.near(90000 if busy else 30000)
            for k, v in {"in": mb * 30e6, "out": mb * 24e6, "sin": seg * 30, "sout": seg * 28, "again": seg * 28 * (.021 if bad else .00004), "frag": 90 if bad else 0, "udp": 400 if bad else 0, "time": 800 if bad else 3, "rx": seg * 30, "tx": seg * 28, "drop": 1500 if bad else 0}.items():
                c[k] += v
            i = {k: int(v) for k, v in c.items()}
            return ("Kernel Interface table\nIface             MTU    RX-OK RX-ERR RX-DRP RX-OVR    TX-OK TX-ERR TX-DRP TX-OVR Flg\n"
                    f"bondeth0         1500 {i['rx']}      0      {i['drop']} 0      {i['tx']}      0      0      0 BMmRU\nlo              65536 {i['rx'] // 9}      0      0 0      {i['rx'] // 9}      0      0      0 LRU\nre0              2300 {i['rx'] // 2}      0      0 0      {i['tx'] // 2}      0      0      0 BMRU\n"
                    f"Ip:\n    Forwarding: 2\n    {i['rx']} total packets received\n    0 incoming packets discarded\n    {i['tx']} requests sent out\n    {i['frag']} packet reassembles failed\nTcp:\n    {i['sin'] // 900} active connection openings\n    {i['sin']} segments received\n    {i['sout']} segments sent out\n    {i['again']} segments retransmitted\n"
                    f"    0 bad segments received\nUdp:\n    {i['udp']} packet receive errors\n    {i['udp']} receive buffer errors\nTcpExt:\n    TCPTimeouts: {i['time']}\nIpExt:\n    InOctets: {i['in']}\n    OutOctets: {i['out']}\nActive Internet connections (servers and established)\nProto Recv-Q Send-Q Local Address           Foreign Address         State\n"
                    + "tcp        0      0 0.0.0.0:1521            0.0.0.0:*               LISTEN\n" + "".join(f"tcp        0      0 192.0.2.11:1521         198.51.100.{n + 1}:{40000 + n}    ESTABLISHED\n" for n in range(60))
                    + "Active UNIX domain sockets (servers and established)\nProto RefCnt Flags       Type       State         I-Node   Path\nunix  2      [ ACC ]     STREAM     LISTENING     21973    /run/systemd/private\n")
        return block

    def rds(self):
        c = dict.fromkeys(("conn_reset", "recv_drop_no_sock", "send_queue_full", "ib_rx_ring_empty", "cong_update_received", "send_rdma_bytes"), 0)

        def block(t: datetime) -> str:
            bad = self.during(t, 60, 70)
            if self.during(t, 70, 71):
                for k in c:
                    c[k] = 0                               # driver reload
            for k, v in {"conn_reset": 6 if bad else 0, "recv_drop_no_sock": 3, "send_queue_full": 900 if bad else 0, "ib_rx_ring_empty": 70 if bad else 0, "cong_update_received": 4, "send_rdma_bytes": 40_000_000}.items():
                c[k] += int(self.near(v, .2))
            out = ["===/usr/bin/rds-info -c===\n\nCounters:\n CounterName                                            Value\n", *(f"{k:>40} {v:>20}\n" for k, v in c.items()), f"{'ib_rx_total_frags':>40} {int(self.near(52000, .2)):>20}\n"]
            for q in (0, 4):
                for n, dst in enumerate(CELLS + NODES[1:]):
                    us = self.near(4200 if bad and dst == CELLS[1] else 1400 if bad else 120, .4)
                    out.append(f"[INFO:{t + timedelta(seconds=n):%Y-%m-%d-%H:%M:%S}] numactl --cpunodebind=0 rds-ping -c 1 -i 5 -Q {q} -I {NODES[0]} {dst}:    1: {us:.0f} usec\n")
            out.append(f"[INFO:{t:%Y-%m-%d-%H:%M:%S}] numactl --cpunodebind=0 ping -W 1 -c 1 -I {NODES[0]} {CELLS[0]}: {self.near(.12):.3f} ms\n")
            return "".join(out)
        return block

    def roce(self, t0: datetime, times: list[datetime]) -> str:
        ports = ("mlx5_0_1", "mlx5_0_2")
        if not hasattr(self, "_roce"):
            self._roce = {p: {"out_of_sequence": 0, "packet_seq_err": 0, "link_downed": 0, "port_rcv_packets": 10 ** 9} for p in ports}
        out = [f"zzz <{t0:%m/%d/%Y %H:%M:%S}> Count:{len(times)}\n"]
        for t in times:
            bad, busy = self.during(t, 60, 70), self.during(t, 50, 80)
            rate = {p: self.near(38 if busy else 6) for p in ports}
            for p in ports:
                c = self._roce[p]
                c["port_rcv_packets"] += int(rate[p] * 3e5)
                if p == "mlx5_0_2" and bad:
                    c["out_of_sequence"] += 420
                    c["packet_seq_err"] += 160
                if p == "mlx5_0_2" and self.during(t, 70, 70.17):
                    c["link_downed"] += 1
            out.append(f"RoCE HW counter stats: port_rcv/xmit_data are total_counts(Gbps), others are total_counts(delta_counts_per_sec)\ntime: {t:%Y-%m-%d %H:%M:%S}\ndiff: 10.02\n{'':35}" + "".join(f"{p:<40}" for p in ports) + "\n")
            for k in ("link_downed", "out_of_sequence", "packet_seq_err", "port_rcv_packets"):
                out.append(f"{k:<35}" + "".join(f"{str(self._roce[p][k]) + '(0)':<40}" for p in ports) + "\n")
            for k, f in (("port_rcv_data", 1), ("port_xmit_data", .6)):
                out.append(f"{k:<35}" + "".join(f"{f'123456789({rate[p] * f:.2f})':<40}" for p in ports) + "\n")
            out.append(f"\nExadata RoCE NIC stats: {t:%Y-%m-%d %H:%M:%S}\n\n")
        return "".join(out)

    def ibprocs(self, t: datetime) -> str:
        out = ["===/opt/oracle.ExaWatcher/IBprocsExaWatcher.sh===\n===/usr/sbin/ibstatus===\n"]
        for port in (1, 2):
            down = port == 2 and self.during(t, 68, 78)
            out.append(f"Infiniband device 'mlx5_0' port {port} status:\n\tdefault gid:\t fe80:0000:0000:0000:0000:00ff:fe00:000{port}\n\tstate:\t\t {'1: DOWN' if down else '4: ACTIVE'}\n\tphys state:\t {'3: Disabled' if down else '5: LinkUp'}\n\trate:\t\t 100 Gb/sec (4X EDR)\n\tlink_layer:\t Ethernet\n\n")
        return "".join(out) + "===/usr/bin/ibv_devinfo===\nhca_id:\tmlx5_0\n\tfw_ver:\t\t\t\t28.40.1000\n\t\t\tactive_mtu:\t\t2048 (4)\n"

    def ibcard(self, t: datetime) -> str:
        n = int((t - self.start).total_seconds() / 60)
        return f"===== rdma resource =====\n0: mlx5_0: pd {200 + n} cq {320 + n} qp {900 + n * 12} cm_id 410 mr 59 ctx 190 srq 3 \n"

    def netinfo(self, t: datetime) -> str:
        vip = "" if self.during(t, 70, 1e9) else "    inet 192.0.2.13/24 brd 192.0.2.255 scope global secondary bondeth0:1\n       valid_lft forever preferred_lft forever\n"
        return ("1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN group default qlen 1000\n    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n    inet 127.0.0.1/8 scope host lo\n"
                "2: bondeth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc mq state UP group default qlen 1000\n    link/ether 02:00:00:00:00:01 brd ff:ff:ff:ff:ff:ff\n    inet 192.0.2.11/24 brd 192.0.2.255 scope global bondeth0\n" + vip
                + "3: re0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 2300 qdisc mq state UP group default qlen 1000\n    link/ether 02:00:00:00:00:02 brd ff:ff:ff:ff:ff:ff\n    inet 198.51.100.11/24 brd 198.51.100.255 scope global re0\n")

    def audit(self, t: datetime) -> str:
        bad = f"FAILED: {CELLS[1]} is not reachable through re1\n" if self.during(t, 60, 80) else "All links verified: no errors\n"
        return "\n\t\t\tINFINICHECK\n\t\t[Network Connectivity, Configuration and Performance]\n\nSystem type identified: RoCE\n" + bad

    # ---- everything --------------------------------------------------------------------------
    def exawatcher(self) -> Path:
        self.write("Mpstat", 10, self.mpstat, "/usr/bin/mpstat -P ALL  10  360")
        self.write("Vmstat", 10, self.vmstat, "/usr/bin/vmstat  10  2")
        self.each("Meminfo", 10, self.meminfo, "/bin/cat /proc/meminfo")
        self.each("Numa", 600, self.numa)
        self.nested("Top", 10, self.top(True), "/usr/bin/top -b -c -H -n 1 -w512")
        self.nested("TopPid", 30, self.top(False), "/usr/bin/top -b -c -n 1 -w512")
        self.nested("Ps", 60, self.ps)
        self.nested("Lsof", 300, self.lsof)
        self.write("Iostat", 10, self.iostat, "/usr/bin/iostat -t -x -p -N -m  10  360", "HardDisk: /dev/sda /dev/sdb; FlashDisk: /dev/nvme0n1")
        self.each("Diskinfo", 30, self.diskinfo(), "/bin/cat /proc/diskstats")
        self.each("Nfsiostat", 60, self.nfs)
        self.nested("Acfs", 600, self.acfs)
        self.write("EdvStat", 60, self.edvstat, "edvstat --skip-idle --top --batch -t 60 60")
        self.nested("Netstat", 30, self.netstat(), "/bin/netstat -a -i -n -s -e")
        self.nested("RDSinfo", 60, self.rds())
        self.write("Rocestat", 10, self.roce, "/opt/oracle.ExaWatcher/roce_stat.py")
        self.each("IBprocs", 300, self.ibprocs)
        self.each("IBCardInfo", 300, self.ibcard)
        self.each("Netinfo", 600, self.netinfo, "/sbin/ip addr show")
        self.each("Roceaudit", 300, self.audit)
        return self.root


    # ---- logs and cell files -----------------------------------------------------------------
    def alert(self) -> str:
        out: list[tuple[datetime, str]] = []
        put = lambda m, text: out.append((self.at(m), text))  # noqa: E731
        day = 1440
        put(-5 * day, "Starting ORACLE instance (normal) (OS id: 4711)\nNode name:\t" + HOST + "\nRelease:\t5.15.0")
        put(-5 * day + 1, "Completed: ALTER DATABASE OPEN")
        put(-3 * day - 77, "Errors in file /u01/app/oracle/diag/rdbms/demo/DEMO1/trace/DEMO1_ora_1234.trc  (incident=12345):\nORA-00600: internal error code, arguments: [demo_sample_1], [2], [3], [], [], [], [], [], [], [], [], []\nUse ADRCI or Support Workbench to package the incident.")
        seq = 1000
        m = -5.0 * day
        while m < self.minutes:
            m += 1.0 if 50 <= m < 80 else self.rnd.uniform(8, 14)
            seq += 1
            if 50 <= m < 80 and seq % 3 == 0:
                put(m - 0.05, f"Thread 1 cannot allocate new log, sequence {seq}\nCheckpoint not complete\n  Current log# 2 seq# {seq - 1} mem# 0: +REDOC1/DEMO/ONLINELOG/group_2.262.1")
            put(m, f"Thread 1 advanced to log sequence {seq} (LGWR switch)\n  Current log# {seq % 4 + 1} seq# {seq} mem# 0: +REDOC1/DEMO/ONLINELOG/group_{seq % 4 + 1}.26{seq % 4}.1")
        put(12, "ALTER SYSTEM SET parallel_max_servers=128 SCOPE=BOTH SID='*';")
        put(52, "ORA-01555 caused by SQL statement below (SQL ID: 9babjv8yq8ru3, Query Duration=5402 sec, SCN: 0x0000000012345678):")
        put(58, "ORA-00060: Deadlock detected. See Note 60.1 at My Oracle Support for Troubleshooting ORA-60 Errors. More info in file /u01/app/oracle/diag/rdbms/demo/DEMO1/trace/DEMO1_ora_77.trc.")
        for i in range(12):
            put(61 + i * 0.7, "ORA-00020: maximum number of processes (2000) exceeded\n ORA-20 errors will not be written to the alert log for\n the next minute. Please look at trace files to see all\n the ORA-20 errors.")
        put(66, "IPC Send timeout detected. Sender: ospid 4242 [oracle@demodb01 (LMS0)]\nReceiver: inst 2 binc 1 ospid 5151")
        put(67, "Reconfiguration started (old inc 4, new inc 6)\nList of instances (total 1) :\n 1")
        out.sort(key=lambda x: x[0])
        return "".join(f"{t:%Y-%m-%dT%H:%M:%S}.{self.rnd.randrange(10**6):06d}-03:00\n{text}\n" for t, text in out)

    def listener(self) -> str:
        out = [f"{self.at(-600):%d-%b-%Y %H:%M:%S} * service_register * DEMO1 * 0".upper().replace("SERVICE_REGISTER", "service_register")]
        apps = [("app01.example.com", "192.0.2.101", "JDBC Thin Client", "appuser", "DEMO_APP.example.com"), ("app02.example.com", "192.0.2.102", "JDBC Thin Client", "appuser", "DEMO_APP.example.com"),
                ("batch01.example.com", "192.0.2.110", "sqlplus", "batch", "DEMO_BATCH.example.com"), ("mon01.example.com", "192.0.2.120", "perl", "monitor", "DEMO1")]
        for m in range(-600, self.minutes):
            t = self.at(m)
            storm = self.during(t, 60, 70)
            for i in range(900 if storm else self.rnd.randrange(2, 9)):
                host, ip, prog, user, svc = apps[0] if storm and i % 10 else apps[self.rnd.randrange(4)]
                bad = storm and i % 4 == 0
                key = "SID" if svc == "DEMO1" else "SERVICE_NAME"
                stamp = f"{t + timedelta(seconds=i % 60):%d-%b-%Y %H:%M:%S}".upper()
                out.append(f"{stamp} * (CONNECT_DATA=({key}={svc})(CID=(PROGRAM={prog})(HOST={host})(USER={user}))) * (ADDRESS=(PROTOCOL=tcp)(HOST={ip})(PORT={40000 + i})) * establish * {svc} * {12519 if bad else 0}")
                if bad:
                    out.append("TNS-12519: TNS:no appropriate service handler found")
        return "\n".join(out) + "\n"

    def ecstat(self, cell: int):
        total = {(d, g, n): [0.0, 0.0] for d in ("FD", "HD") for g, names in (("stats", ("reads", "writes")), ("readsIOReasons", ("SMART SCAN", "BUFFER CACHE READS", "SCRUB")), ("writesIOReasons", ("REDO LOG WRITE", "BUFFER CACHE WRITES"))) for n in names}

        def block(t: datetime) -> str:
            hot = 4 if self.during(t, 50, 80) else 1
            for (d, g, n), v in total.items():
                size = 1048576 if n in ("SMART SCAN", "SCRUB") else 16384
                rate = {"SMART SCAN": 300 * hot, "BUFFER CACHE READS": 9000, "SCRUB": 0, "REDO LOG WRITE": 1500, "BUFFER CACHE WRITES": 2500}.get(n, 0) * (0.05 if d == "HD" else 1)
                if n == "SCRUB" and d == "HD":
                    rate = 60 if self.during(t, 20, 40) else 0
                if g != "stats":
                    rate = self.near(rate) * (1.5 if cell == 2 else 1)
                    v[0] += rate * 30
                    v[1] += rate * 30 * size
                    s = total[d, "stats", "reads" if g[0] == "r" else "writes"]
                    s[0], s[1] = s[0] + rate * 30, s[1] + rate * 30 * size
            pick = lambda d, g: {n: {"iops": round(v[0]), "bytes": round(v[1])} for (a, b, n), v in total.items() if a == d and b == g}  # noqa: E731
            return json.dumps({"celldisk stats": [{"timestampFormatted": f"{t:%Y-%m-%d %H:%M:%S}", "intendedDeviceType": d, "stats": pick(d, "stats"),
                                                   "IOReasons": {"readsIOReasons": pick(d, "readsIOReasons"), "writesIOReasons": pick(d, "writesIOReasons")}} for d in ("FD", "HD")]}, indent=1)
        return block

    def metrics(self) -> str:
        rows = []
        for i in range(self.minutes):
            t = self.at(i)
            hot = self.during(t, 50, 80)
            for c in (1, 2, 3):
                cell = f"democel{c:02d}"
                for name, obj, v, unit in (
                        ("FC_IO_RQ_R_MISS_SEC", "FLASHCACHE", 900 if hot else 40, "IO/sec"), ("FC_IO_BY_W_POPULATE_SEC", "FLASHCACHE", 60, "MB/sec"),
                        ("SIO_IO_RD_HD_SEC", "SMARTIO", 80 if hot else 2, "MB/sec"), ("SIO_IO_RD_FC_SEC", "SMARTIO", 1200 if hot else 1, "MB/sec"), ("SIO_IO_SI_SV_SEC", "SMARTIO", 10 if hot else 0, "MB/sec"),
                        *((("CD_IO_BY_R_LG_SEC", f"CD_{d:02d}_{cell}", (170 if hot and d == 3 and c == 2 else 25), "MB/sec") for d in range(4))),
                        *((("CD_IO_TM_R_LG_RQ", f"FD_{d:02d}_{cell}", (1400 if hot and d == 1 and c == 3 else 210), "us/request") for d in range(2)))):
                    rows.append(f"{cell}: {name}\t {obj}\t {self.near(v):,.3f} {unit}\t {t:%Y-%m-%dT%H:%M:%S}-03:00")
        return "\n".join(rows) + "\n"

    def cpumanager(self, node: int) -> dict:
        rows = []
        for i in range(self.minutes):
            t = self.at(i)
            usr = 88 if node == 1 and self.during(t, 50, 80) else 20 + 5 * node
            usr = self.near(usr, 0.05)
            sys_, wio = self.near(5), self.near(1)
            rows.append([int((t - datetime(1970, 1, 1)).total_seconds() * 1000), round(usr, 2), 0.0, round(sys_, 2), round(max(100 - usr - sys_ - wio, 0), 2), round(wio, 2), 0.0, 0.2, 0.0])
        return {"statNames": ["timestamp", "%usr", "%nice", "%sys", "%idle", "%wio", "%irq", "%softirq", "%steal"], "values": rows}

    def flashcache(self, run: int) -> str:
        out = ["run_ts,cell_name,dbid,db_name,object_id,tablespace_id,cached_bytes,cached_keep_bytes,cached_write_bytes,columnar_cache_bytes,columnar_keep_bytes,hit_count,miss_count"]
        rnd = random.Random(3)
        for c in (1, 2, 3):
            for obj in range(40):
                size = rnd.randrange(1, 900) * 1048576 * (2 if c == 1 else 1)
                hits, cold = rnd.randrange(10_000, 900_000), obj % 13 == 0
                miss = hits * 4 if cold else hits // 20
                out.append(f"{self.at(60 * run):%Y-%m-%d %H:%M:%S},democel{c:02d},1234567890,{'DEMO' if obj % 3 else ''},{70000 + obj},{obj % 5},{size},{size if obj == 7 else 0},{size // 10},0,0,{hits * (run + 1)},{miss * (run + 1)}")
        return "\n".join(out) + "\n"

    def spool(self) -> str:
        rows = ["SQL> select to_char(sample_time,'DD-MON-YYYY HH24:MI:SS') sample_time, inst_id, wait_class, aas from my_ash;", "", "SAMPLE_TIME,INST_ID,WAIT_CLASS,AAS"]
        for i in range(0, self.minutes, 5):
            t = self.at(i)
            for inst in (1, 2):
                for cls, v in (("User I/O", 3), ("Cluster", 9 if self.during(t, 60, 70) else 1), ("CPU", 14 if self.during(t, 50, 80) else 4)):
                    rows.append(f"{f'{t:%d-%b-%Y %H:%M:%S}'.upper()},{inst},{cls},{self.near(v):.2f}")
        return "\n".join([*rows, "", f"{len(rows) - 3} rows selected."]) + "\n"

    def logs(self) -> Path:
        out = self.root.parent / "logs"
        out.mkdir(parents=True, exist_ok=True)
        (out / "alert_DEMO1.log").write_text(self.alert())
        (out / "listener.log").write_text(self.listener())
        (out / "metrichistory.lst").write_text(self.metrics())
        (out / "ash_by_class.csv").write_text(self.spool())
        for run in (0, 1):
            (out / f"flashcache_{run + 1}.csv").write_text(self.flashcache(run))
        with zipfile.ZipFile(out / "CPUManager.zip", "w", zipfile.ZIP_DEFLATED) as z:
            for node in (1, 2):
                z.writestr(f"demoatp{node}/CPUManager_{self.start:%Y%m%d}.json", json.dumps(self.cpumanager(node)).replace(" 0.", " ."))
        root, host = self.root, HOST
        for c in (1, 2, 3):
            self.root = out / f"ExaWatcher_democel{c:02d}"
            self.host = f"democel{c:02d}"
            self.each("ECStatJSON", 30, self.ecstat(c), "cellsrvstat")
        self.root, self.host = root, host
        return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", nargs="?", default="samples/demo", type=Path)
    p.add_argument("--start", default="2026-12-01 09:00", type=lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M"))
    p.add_argument("--minutes", default=120, type=int)
    a = p.parse_args()
    a.folder.mkdir(parents=True, exist_ok=True)
    sample = Sample(a.folder, a.start, a.minutes)
    root, logs = sample.exawatcher(), sample.logs()
    bundle = a.folder / f"{root.name}.tar.gz"
    with tarfile.open(bundle, "w:gz", compresslevel=1) as tar:
        tar.add(root, root.name)
        tar.add(logs, logs.name)
    print(f"{sum(1 for _ in root.rglob('*.xz'))} files in {root}\nOne file to upload: {bundle} ({bundle.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
