"""The tools: what each one reads, where it comes from, and which module analyses it.

To add a tool, write a module with `analyze(files, ctx) -> Result` (see base.py), add an entry here, and teach
exatk/ingest/detect.py to recognise its files. The browser needs no change.

A tool with repository=True gets no files. It opens the AWR database itself with ctx.login (see awr.py)."""
from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Callable

GROUPS = ("Compute", "Storage", "Network", "Logs and CSV", "AWR")


@dataclass(frozen=True)
class Tool:
    kind: str
    title: str
    group: str
    summary: str
    accepts: str                         # files it reads, for a person
    module: str = ""
    options: tuple[dict[str, Any], ...] = field(default=())
    history: bool = False                # a log that can reach back months: it does not set the time range of the case
    repository: bool = False             # reads an AWR database instead of files: started on the AWR repository page

    @property
    def steps(self) -> int:
        """Progress steps of a tool that reads a database."""
        return import_module(f"exatk.analyzers.{self.module or self.kind}").STEPS if self.repository else 0

    def analyzer(self) -> Callable:
        return import_module(f"exatk.analyzers.{self.module or self.kind}").analyze

    def run(self, files: list, ctx: Any) -> Any:
        """Analyse the files and apply what every tool shares."""
        res = self.analyzer()(files, ctx)
        if self.repository:
            return res
        if not res.series and not any(t["rows"] for t in res.tables.values()) and not res.warnings:
            res.warn("These files hold no data this tool can read.")
        res.shift(ctx.number("shift_minutes", 0))
        return res


def _opt(key: str, label: str, help: str, type: str = "number", **extra: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "help": help, "type": type, **extra}


SHIFT = _opt("shift_minutes", "Clock shift (minutes)",
             "Added to every time, for files written in another time zone than the rest of the case. "
             "Example: -180 turns UTC into UTC-3.")
CPUS = _opt("cpus", "CPUs on the host", "Used for run-queue and load limits. Empty: read from the Mpstat or Iostat header.")


PERIOD = (_opt("from", "Only from", "Example: 2026-12-01 09:00. Empty: from the first line.", "text"),
          _opt("until", "Only until", "Example: 2026-12-01 18:00. Empty: to the last line.", "text"))


_DB = "A connection to a database with AWR data, its own or imported"


def _exa(name: str) -> str:
    return f"ExaWatcher {name}.ExaWatcher files (.dat, .dat.xz, .dat.bz2)"


_TOOLS = [
    # ---- Compute
    Tool("mpstat", "CPU per core", "Compute", "Busy, system, I/O wait and steal time, for the host and for every CPU.",
         _exa("Mpstat")),
    Tool("vmstat", "VMStat", "Compute", "Run queue, blocked processes, swapping, memory and CPU split.",
         _exa("Vmstat") + " or plain vmstat output with times", options=(CPUS,)),
    Tool("meminfo", "Memory", "Compute", "Available memory, page tables, huge pages, dirty pages and swap.", _exa("Meminfo")),
    Tool("numa", "NUMA", "Compute", "Memory balance between nodes, huge pages per node and remote allocations.", _exa("Numa")),
    Tool("top", "Top", "Compute", "Load average, task states and the threads that used most CPU.",
         _exa("Top"), options=(CPUS,)),
    Tool("toppid", "Top by process", "Compute", "Load average, task states and the processes that used most CPU.",
         _exa("TopPid"), module="top", options=(CPUS,)),
    Tool("ps", "Processes", "Compute", "Process counts by state and user, blocked processes and what they wait on.", _exa("Ps")),
    Tool("lsof", "Open files", "Compute", "Descriptors per process, growth over time and deleted files still held open.", _exa("Lsof")),
    Tool("atpcpu", "ATP CPU", "Compute", "CPU split of every node of an Autonomous Database, from CPUManager files.",
         "CPUManager_*.json, or the .zip with them"),
    # ---- Storage
    Tool("iostat", "Iostat", "Storage", "Throughput, IOPS, latency and queue of every device, with latency findings.",
         _exa("Iostat"), options=(
             _opt("flash_ms", "Flash latency limit (ms)", "Warning limit for flash and NVMe devices; twice this value is critical. Default 5."),
             _opt("disk_ms", "Disk latency limit (ms)", "Warning limit for hard disks and other devices; twice this value is critical. Default 25."))),
    Tool("diskinfo", "Disk counters", "Storage", "Rates from /proc/diskstats, for hosts without Iostat files.", _exa("Diskinfo")),
    Tool("nfsiostat", "NFS", "Storage", "Operations, throughput, retransmissions and latency per NFS mount.", _exa("Nfsiostat")),
    Tool("acfs", "ACFS", "Storage", "Space, state and changes of ACFS file systems.", _exa("Acfs")),
    Tool("edvstat", "EDV volumes", "Storage", "Exascale volume throughput and where reads were served from.", _exa("EdvStat")),
    Tool("ecstat", "Cell I/O", "Storage", "Requests and throughput of flash and hard disks inside the cells, by reason.",
         _exa("ECStatJSON"), options=(
             _opt("mode", "Values in the file", "Normally found from the data.", "select",
                  values=[["", "find out"], ["counters", "counters since start"], ["rates", "already per second"]]),)),
    Tool("cellmetrics", "Cell metrics", "Storage", "Output of `list metrichistory` against one table of limits, with the worst cell or disk of each metric.",
         "cellcli, exacli or dcli output with metric, object, value and time, separated by tabs or spaces"),
    Tool("flashcache", "Flash cache content", "Storage", "What fills the flash cache: databases, objects, hit ratio and balance between cells.",
         "CSV of scripts/extract_flashcache.sh, or an export of the view fc_by_object", options=(
             _opt("cold_mb", "Cold object: size from (MB)", "Default 50."),)),
    # ---- Network
    Tool("netstat", "Netstat", "Network", "Host throughput, TCP retransmissions, drops and interface errors.",
         _exa("Netstat"), options=(
             _opt("capacity_gbps", "Capacity, both directions (Gbps)", "Shows utilisation and warns near saturation."),)),
    Tool("rds", "RDS", "Network", "RDS counters per host, explained, and probe latency to every storage cell.", _exa("RDSinfo")),
    Tool("rocestat", "RoCE ports", "Network", "Traffic and error counters of every RoCE port.", _exa("Rocestat"), options=(
        _opt("port_gbps", "Port speed (Gbps)", "Used for utilisation. Default 100."),)),
    Tool("ibprocs", "Link state", "Network", "State and speed of every RDMA port, and what changed.", _exa("IBprocs")),
    Tool("ibcardinfo", "RDMA resources", "Network", "Queue pairs, memory regions and connections per adapter.", _exa("IBCardInfo")),
    Tool("netinfo", "Interfaces", "Network", "Addresses, MTU and state of every interface, and what changed.", _exa("Netinfo")),
    Tool("roceaudit", "RoCE audit", "Network", "Result of the infinicheck audit.", _exa("Roceaudit")),
    # ---- Logs and CSV
    Tool("alert", "Alert log", "Logs and CSV", "Errors grouped by code and explained, instance and cluster events, log switches and parameter changes.",
         "alert_<instance>.log and log.xml of databases, ASM and clusterware, also compressed", options=PERIOD, history=True),
    Tool("listener", "Listener", "Logs and CSV", "Connections per minute by service, clients, refused connections and TNS errors.",
         "listener.log and log.xml of the listener, also compressed", options=PERIOD, history=True),
    Tool("csv", "CSV charts", "Logs and CSV", "Any CSV or SQL*Plus spool as a chart: dates on the axis, one line per column or group.",
         ".csv, .tsv and spooled text with a heading; comma, semicolon, tab or |", module="csvchart", history=True, options=(
             _opt("time", "Time column", "Empty: the first column with dates.", "text"),
             _opt("values", "Columns to draw", "Names separated by commas. Empty: every numeric column.", "text"),
             _opt("group", "One line per", "A column such as INSTANCE_NUMBER or EVENT. Empty: found from the data.", "text"),
             _opt("order", "Dates like 05/08/2026", "Used only when a date can be read both ways.", "select",
                  values=[["", "find out"], ["dmy", "day/month/year"], ["mdy", "month/day/year"]]))),
    # ---- AWR
    Tool("awr", "AWR", "AWR", "Load, waits, SQL, active sessions and segments of one database and period, and a comparison with another period.",
         _DB, history=True, repository=True),
    Tool("awrsql", "AWR SQL", "AWR", "One SQL_ID: time per execution, plans, waits, services and instances.", _DB, history=True, repository=True),
    Tool("ractransfer", "RAC transfers", "AWR", "Blocks sent between instances, snapshot by snapshot, and how many were congested.", _DB, history=True, repository=True),
    Tool("awrquery", "AWR query", "AWR", "Your own SELECT over the DBA_HIST views, as a chart and a table.", _DB, history=True, repository=True),
]
TOOLS: dict[str, Tool] = {t.kind: t for t in _TOOLS}


def tool(kind: str) -> Tool:
    return TOOLS[kind]


def options(kind: str) -> list[dict[str, Any]]:
    return [] if TOOLS[kind].repository else [*TOOLS[kind].options, SHIFT]


def catalog() -> list[dict[str, Any]]:
    return [{"kind": t.kind, "title": t.title, "group": t.group, "summary": t.summary, "accepts": t.accepts,
             "options": options(t.kind), "repository": t.repository} for t in TOOLS.values()]
