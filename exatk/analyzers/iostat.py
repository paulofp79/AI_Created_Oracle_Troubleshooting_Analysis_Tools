"""Iostat: every device, with latency judged against limits for its kind."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..parsers import exawatcher as ew
from .base import WARNING, Context, Result, SourceFile, each_text, num
from .limits import crit, warn

# iostat column (any version) -> metric
COLUMN = {
    "r/s": "riops", "w/s": "wiops", "rmb/s": "rmb", "wmb/s": "wmb", "rkb/s": "rkb", "wkb/s": "wkb", "rsec/s": "rsec", "wsec/s": "wsec",
    "await": "await", "r_await": "r_await", "w_await": "w_await", "aqu-sz": "queue", "avgqu-sz": "queue", "%util": "util",
    "mb_read/s": "rmb", "mb_wrtn/s": "wmb", "kb_read/s": "rkb", "kb_wrtn/s": "wkb", "tps": "iops", "f_await": "f_await", "d/s": "diops", "dmb/s": "dmb",
}
METRICS = {
    "r_await": ("Read latency", "ms", 0.5), "w_await": ("Write latency", "ms", 0.5), "iops": ("IOPS", "/s", 20), "mbps": ("Throughput", "MB/s", 5),
    "riops": ("Reads", "/s", 10), "wiops": ("Writes", "/s", 10), "rmb": ("Read throughput", "MB/s", 5), "wmb": ("Write throughput", "MB/s", 5),
    "queue": ("Queue depth", "", 1), "util": ("Device busy", "%", 5),
}
TIME = re.compile(r"^(?:(\d\d/\d\d/\d{2,4}|\d{4}-\d\d-\d\d)[ T])?(\d\d?:\d\d:\d\d)(?:[+-]\d{4}|Z)?(?: ([AP]M))?\s*$")
PARTITION = re.compile(r"^(?:sd[a-z]+\d+|md\d+p\d+|nvme\d+n\d+p\d+|vd[a-z]+\d+|xvd[a-z]+\d+)$")


def device_class(name: str, flash: set[str], hard: set[str]) -> str:
    if name in flash or name.startswith("nvme") or name.startswith("pmem"):
        return "flash"
    if name in hard:
        return "hard disk"
    return "md" if re.fullmatch(r"md\d+", name) else "other"


def disks(text: str, kind: str) -> set[str]:
    """Cells list their disks in the header: 'HardDisk: sda sdb ... FlashDisk: nvme0n1 ...'."""
    m = re.search(kind + r"\s*[:=]\s*([^:=\n]*?)(?=\s*(?:HardDisk|FlashDisk)|$)", text[:20_000], re.M)
    return set(re.findall(r"[a-z]+\d*[a-z]?\d*(?:n\d+)?", m.group(1))) if m else set()


def parse(text: str, start: int | None) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """(devices, cpu, dropped): one row per device and report. The first report of an iostat run is an average
    since boot and is dropped."""
    head: list[str] | None = None
    rows: list[list] = []
    cpu: list[dict] = []
    cpu_names: list[str] = []
    t: int | None = None
    first = True                                # nothing after the banner yet: the coming report is the one since boot
    skip = False
    dropped = 0
    last_clock: tuple[int, int] | None = None
    width = 0
    dev_blocks: list[tuple[list[str], list[list]]] = []
    for line in text.split("\n"):
        if not line or line[0] in "#":
            head = None if not line else head
            continue
        c = line[0]
        if line.startswith("Linux "):
            first, head = True, None
            continue
        if c.isdigit() and (m := TIME.match(line)):
            date, clock, pm = m.groups()
            if date:
                stamp = ew.stamp(f"{date} {clock}{' ' + pm if pm else ''}")
            else:
                sec = ew.clock_ms([clock], start or 0, [pm] if pm else None)[0] % ew.DAY
                day = last_clock[0] if last_clock else (start or 0) // ew.DAY
                if last_clock and sec < last_clock[1] - ew.DAY // 2:
                    day += 1
                last_clock = (day, int(sec))
                stamp = day * ew.DAY + int(sec) if start is not None else None
            t, skip, first, head = stamp, first, False, None
            dropped += skip
            continue
        if line.startswith("zzz"):
            m2 = ew.MARK.match(line)
            t = ew.stamp(m2.group(1)) if m2 else t
            continue
        if line.startswith("avg-cpu"):
            cpu_names = [x.strip("%") for x in line.split()[1:]]
            head = []
            continue
        if line.startswith("Device"):
            names = [w.lower() for w in line.replace("Device:", "Device ").split()[1:]]
            head = names
            width = len(names) + 1
            dev_blocks.append((names, []))
            continue
        if t is None or skip or head is None:
            continue
        words = line.split()
        if not head:
            if len(words) == len(cpu_names):
                cpu.append({"t": t, **{k: ew.numbers(pd.DataFrame([[v]]), [0]).iat[0, 0] if "," in v else float(v) for k, v in zip(cpu_names, words)}})
                head = None
        elif len(words) == width:
            dev_blocks[-1][1].append([t, *words])
    frames: dict[tuple[str, ...], list[list]] = {}
    for names, body in dev_blocks:
        frames.setdefault(tuple(names), []).extend(body)
    out = []
    for names, body in frames.items():
        if not body:
            continue
        df = pd.DataFrame(body, columns=["t", "device", *names])
        keep = {n: COLUMN[n] for n in names if n in COLUMN}
        df = ew.numbers(df[["t", "device", *keep]].rename(columns=keep), list(keep.values()))
        out.append(df)
    devices = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["t", "device"])
    for mb, kb, sec in (("rmb", "rkb", "rsec"), ("wmb", "wkb", "wsec")):
        if mb not in devices and kb in devices:
            devices[mb] = devices[kb] / 1024
        elif mb not in devices and sec in devices:
            devices[mb] = devices[sec] / 2048
    if "riops" in devices and "wiops" in devices:
        devices["iops"] = devices.riops + devices.wiops
    if "rmb" in devices and "wmb" in devices:
        devices["mbps"] = devices.rmb + devices.wmb
    if "await" in devices and "r_await" not in devices:          # old iostat: one latency for both
        devices["r_await"] = devices["w_await"] = devices["await"]
    # an idle device has no latency; iostat prints 0.00 for it
    for lat, n in (("r_await", "riops"), ("w_await", "wiops")):
        if lat in devices and n in devices:
            devices[lat] = devices[lat].where(devices[n] >= 1)
    return devices, pd.DataFrame(cpu), dropped


def analyze(files: list[SourceFile], ctx: Context) -> Result:
    res = Result()
    dev, cpu, kinds = [], [], {}
    dropped = 0
    for f, text in each_text(files, ctx, res):
        host = ew.host_of(f, text)
        d, c, n = parse(text, ew.start_of(f, text))
        dropped += n
        if d.empty:
            res.warn(f"{f.name}: no device rows found.")
            continue
        flash, hard = disks(text, "FlashDisk"), disks(text, "HardDisk")
        for name in d.device.unique():
            kinds[(host, name)] = device_class(name, flash, hard)
        dev.append((host, d))
        if len(c):
            cpu.append((host, c))
    build(res, dev, kinds)
    for host, c in ew.of_each_host(cpu):
        for k, label in (("user", "User"), ("system", "System"), ("iowait", "I/O wait"), ("steal", "Steal")):
            if k in c:
                res.add("cpu_" + k, label, "%", c.t, c[k], host=host, floor=2)
    findings(res, kinds, ctx)
    if "mpstat" not in ctx.kinds:
        res.check("cpu_iowait", "CPUs idle while waiting for local I/O", warn("cpu.iowait"), crit("cpu.iowait"), "Compare with the latency of the devices for the same time.")
    cards(res)
    if res.of("cpu_user"):
        res.card("chart", "CPU", "From the same reports.", metrics=["cpu_user", "cpu_system", "cpu_iowait", "cpu_steal"], pick="entity", stack=True, height="h260")
    return res


def build(res: Result, frames: list[tuple[str, pd.DataFrame]], kinds: dict[tuple[str, str], str]) -> None:
    """Series and the device table from rows of (t, device, metrics)."""
    table = []
    for host, df in ew.of_each_host(frames):
        whole = df[~df.device.map(lambda d: bool(PARTITION.match(d)) or d.startswith(("dm-", "loop")))]
        sums = whole.groupby("t")[[m for m in ("riops", "wiops", "rmb", "wmb") if m in df]].sum(min_count=1)
        for m, label, unit in (("riops", "Reads", "/s"), ("wiops", "Writes", "/s"), ("rmb", "Read", "MB/s"), ("wmb", "Written", "MB/s")):
            if m in sums:
                res.add("host_" + m, f"{label}, all devices", unit, sums.index, sums[m], host=host, floor=20)
        if "rmb" in sums and "wmb" in sums:
            res.add("host_mbps", "Local disk throughput", "MB/s", sums.index, sums.rmb + sums.wmb, host=host, headline=True, floor=5)
        for name, g in df.groupby("device", sort=False):
            part = bool(PARTITION.match(name))
            busy = g[[m for m in ("iops", "mbps") if m in g]].max().max()
            if part or not busy or busy < 0.5:
                if part:
                    continue
            if busy and busy >= 0.5:
                for m, (label, unit, floor) in METRICS.items():
                    if m in g and g[m].notna().any() and g[m].max() > 0:
                        res.add(m, label, unit, g.t, g[m], name, host, floor=floor)

            def stat(m: str, q: float | None = None) -> float | None:
                if m not in g or g[m].isna().all():
                    return None
                return float(g[m].quantile(q)) if q else float(g[m].max())
            table.append([host, name, kinds.get((host, name), ""), stat("iops", 0.95), stat("iops"), stat("mbps", 0.95), stat("mbps"), stat("r_await", 0.95), stat("r_await"),
                          stat("w_await", 0.95), stat("w_await"), stat("queue"), stat("util", 0.95)])
    table.sort(key=lambda r: -(r[6] or 0))
    res.tables["devices"] = {"title": "Devices", "rows": table, "columns": [{"key": k, "label": label, "type": ty} for k, label, ty in (
        ("host", "Host", "text"), ("device", "Device", "text"), ("class", "Kind", "text"), ("iops95", "IOPS p95", "num"), ("iops", "IOPS max", "num"), ("mb95", "MB/s p95", "num"), ("mb", "MB/s max", "num"),
        ("r95", "Read ms p95", "num"), ("r", "Read ms max", "num"), ("w95", "Write ms p95", "num"), ("w", "Write ms max", "num"), ("queue", "Queue max", "num"), ("util95", "Busy % p95", "num"))]}


def findings(res: Result, kinds: dict[tuple[str, str], str], ctx: Context) -> None:
    fw, dw = ctx.number("flash_ms", warn("io.flash")), ctx.number("disk_ms", warn("io.disk"))
    limits = {"flash": (fw, fw * crit("io.flash") / warn("io.flash")), "md": (warn("io.md"), crit("io.md"))}
    other = (dw, dw * crit("io.disk") / warn("io.disk"))
    words = {"flash": "flash", "md": "md volumes", "hard disk": "hard disks", "other": "local disks"}
    for metric, what in (("r_await", "Read"), ("w_await", "Write")):
        for kind in ("flash", "hard disk", "md", "other"):
            group = [s for s in res.of(metric) if kinds.get((s.host, s.entity), "other") == kind]
            w, c = limits.get(kind, other)
            res.check(metric, f"{what} latency on {words[kind]} is high", w, c,
                      "Compare with the queue depth and throughput of the same device: a long queue means demand, a short queue with high latency points at the device. On cells, check the cell alert history.", series=group)
    for host in dict.fromkeys(s.host for s in res.of("util")):
        # a busy percentage near 100 is normal for flash, which serves many requests at once
        busy = [s for s in res.of("util", host) if kinds.get((host, s.entity)) != "flash"]
        res.check("util", "A device is busy all the time", warn("io.util"), None, "Little room is left for more I/O on this device. High latency at the same time confirms it.", min_samples=6, series=busy)
    for host in dict.fromkeys(s.host for s in res.of("queue")):
        deep = [s for s in res.of("queue", host) if kinds.get((host, s.entity)) != "flash"]
        res.check("queue", "Requests queue on a device", 4, 32, "Requests arrive faster than the device serves them.", min_samples=6, series=deep)


def cards(res: Result) -> None:
    n = len(res.tables["devices"]["rows"])
    top = max(res.of("host_mbps"), key=lambda s: float(np.nanmax(s.v)), default=None)
    if top is not None:
        k = int(np.nanargmax(top.v))
        res.kpi("Highest throughput", f"{num(float(top.v[k]))} MB/s", f"{top.host} at {pd.Timestamp(int(top.t[k]), unit='ms'):%Y-%m-%d %H:%M:%S}")
    for m, label in (("r_await", "Slowest reads"), ("w_await", "Slowest writes")):
        s = max(res.of(m), key=lambda s: float(np.nanpercentile(s.v[~np.isnan(s.v)], 95)), default=None)
        if s is not None:
            res.kpi(label, f"{num(float(np.nanpercentile(s.v, 95)), 3)} ms", f"95th percentile of {s.entity}, highest {num(float(np.nanmax(s.v)), 3)} ms")
    res.kpi("Devices", num(n), f"on {len({r[0] for r in res.tables['devices']['rows']})} host(s)")
    res.card("chart", "Throughput and IOPS of the host", "Sum of the physical devices, without partitions and dm devices.", metrics=["host_rmb", "host_wmb"], pick="entity", stack=True)
    res.card("heat", "Every device", "The highest devices first. Latency is left out while a device does less than one I/O per second.", metrics=["r_await", "w_await", "mbps", "iops", "queue", "util"], rows=40)
    res.card("chart", "Devices compared", "", metrics=["r_await", "w_await", "mbps", "iops", "queue", "util"])
    res.card("table", "Devices", "Sorted by throughput.", table="devices", fixed=True)
