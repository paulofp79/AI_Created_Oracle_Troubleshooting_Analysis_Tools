"""Every limit in one place. The help page shows this table, and the analyzers read their numbers from it."""
from __future__ import annotations

from typing import NamedTuple


class Limit(NamedTuple):
    tool: str
    metric: str
    warn: float | None
    crit: float | None
    unit: str
    why: str


LIMITS: dict[str, Limit] = {
    "cpu.busy": Limit("CPU per core", "Host CPU busy", 80, 95, "%", "Above 80% short peaks start to queue; near 100% everything waits for CPU, clusterware included."),
    "cpu.steal": Limit("CPU per core", "Steal time", 2, 10, "%", "The hypervisor gave the CPU to another virtual machine."),
    "cpu.iowait": Limit("CPU per core", "I/O wait", 10, 20, "%", "CPUs were idle while local I/O was outstanding. Cell I/O does not show here."),
    "cpu.core": Limit("CPU per core", "One CPU busy", 95, None, "%", "A single-threaded process or an interrupt queue is at its ceiling while the host looks idle."),
    "cpu.soft": Limit("CPU per core", "Soft interrupts on one CPU", 30, 60, "%", "Network traffic is handled by few CPUs."),
    "vm.runq": Limit("VMStat", "Run queue per CPU", 1, 2, "× CPUs", "More runnable threads than CPUs. The limit follows the CPU count of the host."),
    "vm.blocked": Limit("VMStat", "Processes in uninterruptible wait", 10, 50, "", "Processes that wait for I/O and cannot be interrupted."),
    "vm.swap": Limit("VMStat", "Swap in + out", 100, 10240, "KB/s", "Any sustained swapping slows a database host down."),
    "mem.available": Limit("Memory", "MemAvailable", 10, 5, "% left", "Below 5% the kernel reclaims in the path of every allocation, and nodes can be evicted."),
    "mem.pagetables": Limit("Memory", "Page tables", 5, 10, "% of memory", "The usual cause is an SGA without huge pages."),
    "load.per_cpu": Limit("Top", "Load average per CPU", 1, 2, "× CPUs", "Load counts runnable and uninterruptible threads."),
    "io.flash": Limit("Iostat", "Latency, flash and NVMe", 5, 10, "ms", "Healthy flash answers below 1 ms. Set stricter limits under Options."),
    "io.disk": Limit("Iostat", "Latency, hard disks and other devices", 25, 50, "ms", "A hard disk needs 5 to 15 ms."),
    "io.md": Limit("Iostat", "Latency, md volumes", 15, 30, "ms", "System volumes of a cell."),
    "io.util": Limit("Iostat", "Device busy", 90, None, "%", "For flash this only says that it was never idle, so it counts there only together with a queue."),
    "nfs.exec": Limit("NFS", "Execution time", 50, 200, "ms", "Round trip plus the time spent queued on the client."),
    "nfs.retrans": Limit("NFS", "Retransmissions", 0.1, 1, "%", "Requests sent again because no answer came."),
    "acfs.used": Limit("ACFS", "Space used", 85, 95, "%", "A full file system stops the databases that write to it."),
    "net.retrans": Limit("Netstat", "TCP retransmissions", 1, 5, "%", "Share of segments sent again. A healthy LAN stays far below 0.1%."),
    "rds.ping": Limit("RDS", "RDS probe latency", 500, 2000, "µs", "The probe normally answers in tens to a few hundred microseconds."),
    "roce.util": Limit("RoCE ports", "Port utilisation", 80, 95, "%", "Of the port speed under Options."),
    "ps.blocked": Limit("Processes", "Processes in D state", 10, 50, "", "Processes that wait for I/O and cannot be interrupted."),
    "ps.zombie": Limit("Processes", "Zombie processes", 50, None, "", "Ended processes whose parent does not collect them."),
}


def warn(key: str) -> float:
    return LIMITS[key].warn                       # type: ignore[return-value]


def crit(key: str) -> float | None:
    return LIMITS[key].crit


def rows() -> list[list[str]]:
    def show(v: float | None, unit: str) -> str:
        return "" if v is None else f"{v:g}{'' if unit.startswith('%') else ' '}{unit}".strip()
    return [[x.tool, x.metric, show(x.warn, x.unit), show(x.crit, x.unit), x.why] for x in LIMITS.values()]
