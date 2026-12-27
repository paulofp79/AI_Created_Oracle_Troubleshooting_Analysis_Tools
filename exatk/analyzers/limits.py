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
    "alert.switch": Limit("Alert log", "Log switches", 20, 60, "per hour", "Each switch starts a checkpoint. Three to six per hour is a common target."),
    "lsnr.rate": Limit("Listener", "New connections", 10, 50, "per second", "Every connection starts a server process. Applications should use a connection pool."),
    "lsnr.failed": Limit("Listener", "Refused connections", 1, 10, "% of a service", "Share of requests that ended with an error code."),
    "ecs.background": Limit("Cell I/O", "Scrub, rebalance and resync", 30, None, "% of the I/O", "Maintenance work competes with the databases for the same disks."),
    "ecs.skew": Limit("Cell I/O", "One cell against the others", 30, None, "% above the median", "ASM spreads the load evenly, so cells should do the same work."),
    "cellm.FC_IO_RQ_R_MISS_SEC": Limit("Cell metrics", "FC_IO_RQ_R_MISS_SEC", 100, 500, "IO/s", "Reads that flash cache could not serve."),
    "cellm.FC_IO_BY_W_POPULATE_SEC": Limit("Cell metrics", "FC_IO_BY_W_POPULATE_SEC", 100, 500, "MB/s", "Data copied into flash cache because of misses."),
    "cellm.FC_IO_RQ_W_SKIP_SEC": Limit("Cell metrics", "FC_IO_RQ_W_SKIP_SEC", 50, 200, "IO/s", "Writes that went around flash cache."),
    "cellm.FC_IO_RQ_BY_DISK_WRITER_SEC": Limit("Cell metrics", "FC_IO_RQ_BY_DISK_WRITER_SEC", 50, 200, "IO/s", "Dirty data written from flash to disk."),
    "cellm.SIO_IO_RD_FC_SEC": Limit("Cell metrics", "SIO_IO_RD_FC_SEC", 50, 20, "MB/s (low is bad)", "Smart scans served from flash. Judged only while smart scans read from hard disk."),
    "cellm.SIO_IO_RD_HD_SEC": Limit("Cell metrics", "SIO_IO_RD_HD_SEC", 20, 50, "MB/s", "Smart scans served from hard disk."),
    "cellm.SIO_IO_SI_SV_SEC": Limit("Cell metrics", "SIO_IO_SI_SV_SEC", 50, 20, "MB/s (low is bad)", "Reads avoided by storage indexes. Judged only while smart scans read from hard disk."),
    "cellm.SIO_IO_WR_FC_SEC": Limit("Cell metrics", "SIO_IO_WR_FC_SEC", 20, 50, "MB/s", "Smart scan data written into flash cache."),
    "cellm.CD_IO_BY_R_LG_SEC": Limit("Cell metrics", "CD_IO_BY_R_LG_SEC, hard disk", 100, 130, "MB/s", "Large reads of one hard disk. Flash disks are not judged: they do far more."),
    "cellm.CD_IO_BY_W_LG_SEC": Limit("Cell metrics", "CD_IO_BY_W_LG_SEC, hard disk", 100, 130, "MB/s", "Large writes of one hard disk. Flash disks are not judged."),
    "cellm.CD_IO_TM_R_LG_RQ": Limit("Cell metrics", "CD_IO_TM_R_LG_RQ, flash", 500, 1000, "µs", "Time of one large read from a flash disk."),
    "cellm.CD_IO_TM_R_LG_RQ.hd": Limit("Cell metrics", "CD_IO_TM_R_LG_RQ, hard disk", 25000, 50000, "µs", "Time of one large read from a hard disk. The same limits as for Iostat."),
    "fc.cold": Limit("Flash cache", "Hit ratio of a large object", 50, None, "%", "Objects above 50 MB (Options) that take room and are rarely read from it."),
    "fc.skew": Limit("Flash cache", "One cell against the average", 20, None, "% difference", "Cells of one rack should cache about the same amount."),
    "awr.aas": Limit("AWR", "Active sessions per CPU", 1, 2, "× CPUs", "DB time per second against the CPUs of the host. Above 1 sessions wait, for CPU or for something else."),
    "awr.hostcpu": Limit("AWR", "Host CPU busy", 80, 95, "%", "The same limits as for CPU per core, here as the average of a whole AWR interval."),
    "awr.rowlock": Limit("AWR", "Row locks, share of DB time", 5, 20, "%", "Time of enq: TX - row lock contention. The application blocks itself."),
    "awr.cluster": Limit("AWR", "Cluster waits, share of DB time", 15, 30, "%", "Time of all global cache waits."),
    "awr.congested": Limit("AWR", "Congested block transfers", 2, 5, "%", "Transfers that waited for a busy LMS process. The same limits as on the RAC transfer page."),
    "awr.lost": Limit("AWR", "Lost blocks", 1, None, "in the period", "gc cr/current block lost. A healthy interconnect loses none."),
    "awr.sql": Limit("AWR", "One SQL, share of DB time", 30, None, "%", "Tuning this SQL alone would change the load of the database."),
    "awr.plan": Limit("AWR SQL", "New plan against the old one", 2, None, "× elapsed time", "Elapsed time per execution of a plan against the plan before it."),
    "awr.wait.cell single block physical read": Limit("AWR", "cell single block physical read", 2, 10, "ms", "Flash answers well below 1 ms. More means reads from hard disk or a busy cell."),
    "awr.wait.cell multiblock physical read": Limit("AWR", "cell multiblock physical read", 10, 30, "ms", "Large reads that were not offloaded. More means reads from hard disk or a busy cell."),
    "awr.wait.db file sequential read": Limit("AWR", "db file sequential read", 5, 20, "ms", "One-block reads without Exadata storage."),
    "awr.wait.db file scattered read": Limit("AWR", "db file scattered read", 10, 30, "ms", "Large reads without Exadata storage."),
    "awr.wait.log file sync": Limit("AWR", "log file sync", 5, 20, "ms", "Every commit waits this long. Compare with log file parallel write: a large gap points to CPU or to too many commits."),
    "awr.wait.log file parallel write": Limit("AWR", "log file parallel write", 2, 10, "ms", "The write of the log writer itself. With Exadata smart flash log it stays below 1 ms."),
    "awr.wait.gc cr block 2-way": Limit("AWR", "gc cr block 2-way", 1, 5, "ms", "A block from another instance. More points to the network or to busy LMS processes."),
    "awr.wait.gc current block 2-way": Limit("AWR", "gc current block 2-way", 1, 5, "ms", "A block from another instance. More points to the network or to busy LMS processes."),
}


def warn(key: str) -> float:
    return LIMITS[key].warn                       # type: ignore[return-value]


def crit(key: str) -> float | None:
    return LIMITS[key].crit


def rows() -> list[list[str]]:
    def show(v: float | None, unit: str) -> str:
        return "" if v is None else f"{v:g}{'' if unit.startswith('%') else ' '}{unit}".strip()
    return [[x.tool, x.metric, show(x.warn, x.unit), show(x.crit, x.unit), x.why] for x in LIMITS.values()]
