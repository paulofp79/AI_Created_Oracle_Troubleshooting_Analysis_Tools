"""Which tool reads this file? Decided from the ExaWatcher file name, then from the first part of the content."""
from __future__ import annotations

import bz2
import gzip
import lzma
import re
from pathlib import Path, PurePosixPath
from typing import Any

from ..analyzers.cellmetrics import LINE as CELL_METRIC
from ..parsers import table

HEAD = 256 * 1024

# ExaWatcher module name -> tool
MODULES = {
    "mpstat": "mpstat", "vmstat": "vmstat", "meminfo": "meminfo", "numa": "numa", "top": "top", "toppid": "toppid",
    "ps": "ps", "lsof": "lsof", "iostat": "iostat", "diskinfo": "diskinfo", "nfsiostat": "nfsiostat", "acfs": "acfs",
    "edvstat": "edvstat", "netstat": "netstat", "rdsinfo": "rds", "rocestat": "rocestat", "ibprocs": "ibprocs",
    "ibcardinfo": "ibcardinfo", "netinfo": "netinfo", "roceaudit": "roceaudit", "ecstatjson": "ecstat",
}
NAME = re.compile(r"(\d{4}(?:_\d\d){5})_([A-Za-z]+?)ExaWatcher_([^/]+?)\.dat(?:\.(?:xz|bz2|gz))?$")
MODULE = re.compile(r"^#\s*Collection Module:\s*(\w+?)ExaWatcher\s*$", re.M)
LINUX = re.compile(r"^(?:Linux\s+\S+|.*EDV Base Version)\s+\(([^)\s]+)\)", re.M)
CPUS = re.compile(r"\((\d+) CPU\)")

STAMP = re.compile(r"^(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d|[A-Z][a-z]{2} [A-Z][a-z]{2} +\d\d? \d\d:\d\d:\d\d (?:[A-Z]{2,5} )?\d{4})", re.M)
RULES = (
    ("ecstat", re.compile(r'ECStatJSONExaWatcher|"celldisk stats"|"readsIOReasons"')),
    ("atpcpu", re.compile(r'"statNames"\s*:\s*\[')),
    ("listener", re.compile(r"\* \(CONNECT_DATA|^TNSLSNR for |\* service_(?:register|update|died) \*|comp_id='tnslsnr'", re.M)),
    ("cellmetrics", CELL_METRIC),
    ("alert", re.compile(r"^Starting ORACLE instance|^Thread \d+ advanced to log sequence|^Completed: ALTER DATABASE|\[[A-Z]+\(\d+\)\]\s?CRS-\d+|comp_id='(?:rdbms|asm|crs)'", re.M)),
    ("vmstat", re.compile(r"^\s*(?:\S+ )?\s*r\s+b\s+swpd\s+free", re.M)),
    ("iostat", re.compile(r"^Device:?\s+.*\br/s\b", re.M)),
    ("mpstat", re.compile(r"\bCPU\s+%usr\s+%nice\s+%sys")),
    ("meminfo", re.compile(r"^MemTotal:\s+\d+ kB\s+MemFree:", re.M)),
)


def head_of(path: Path, size: int = HEAD) -> bytes:
    """The first bytes of the content, decompressed."""
    with open(path, "rb") as fh:
        magic = fh.read(6)
        fh.seek(0)
        opener: Any = lzma.open if magic == b"\xfd7zXZ\x00" else bz2.open if magic[:3] == b"BZh" else \
            gzip.open if magic[:2] == b"\x1f\x8b" else None
        try:
            return (opener(fh) if opener else fh).read(size)
        except (lzma.LZMAError, OSError, EOFError, ValueError):
            return b""


def _by_content(name: str, text: str) -> str:
    """The tool for a file without an ExaWatcher name or heading. The narrow rules come first."""
    base = PurePosixPath(name).name.lower()
    for kind, rule in RULES:
        if rule.search(text):
            return kind
    if base.startswith("alert") and STAMP.search(text):
        return "alert"
    if re.search(r"\.(?:csv|tsv)(?:\.\w+)?$", base) or not re.search(r"\.(?:trc|trm|sql|sh|py|html?|js|json|xml)$", base):
        found = table.read(text if len(text) < HEAD else text[:text.rfind("\n") + 1])
        if found is not None and len(found[0]):
            names = {c.lower().replace(" ", "_") for c in found[0].columns}
            if {"cached_bytes", "cell_name"} <= names or {"cached_mb", "object_name"} <= names or {"tot_mb", "object_name"} <= names:
                return "flashcache"
            if any(table.numbers(found[0][c]) is not None for c in found[0].columns):
                return "csv"
    return ""


def detect(name: str, path: Path) -> tuple[str, str, dict[str, Any]]:
    """(tool or 'unknown', host, facts about the file)."""
    raw = head_of(path)
    meta: dict[str, Any] = {}
    if b"\x00" in raw[:4096] and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        return "unknown", "", {"why": "binary file"}
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="replace").lstrip("\ufeff")
    host, kind = "", ""
    m = NAME.search(name)
    if m:
        host = m.group(3)
        kind = MODULES.get(m.group(2).lower(), "")
        meta["collected"] = m.group(1)
    mod = MODULE.search(text[:4000])
    if mod:
        kind = MODULES.get(mod.group(1).lower(), kind)
    h = LINUX.search(text)
    if h and not host:
        host = h.group(1)
    c = CPUS.search(text)
    if c:
        meta["cpus"] = int(c.group(1))
    if not kind:
        kind = _by_content(name, text)
    if not kind:
        meta["why"] = "empty or damaged file" if not raw else "format not recognised"
    return kind or "unknown", host.split(".")[0], meta
