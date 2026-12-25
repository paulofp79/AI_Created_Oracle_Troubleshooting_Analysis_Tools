"""Which tool reads this file? Decided from the ExaWatcher file name, then from the first part of the content."""
from __future__ import annotations

import bz2
import gzip
import io
import json
import lzma
import re
from pathlib import Path
from typing import Any

HEAD = 256 * 1024

# ExaWatcher module name -> tool
MODULES = {
    "mpstat": "mpstat", "vmstat": "vmstat", "meminfo": "meminfo", "numa": "numa", "top": "top", "toppid": "toppid",
    "ps": "ps", "lsof": "lsof", "iostat": "iostat", "diskinfo": "diskinfo", "nfsiostat": "nfsiostat", "acfs": "acfs",
    "edvstat": "edvstat", "netstat": "netstat", "rdsinfo": "rds", "rocestat": "rocestat", "ibprocs": "ibprocs",
    "ibcardinfo": "ibcardinfo", "netinfo": "netinfo", "roceaudit": "roceaudit",
}
NAME = re.compile(r"(\d{4}(?:_\d\d){5})_([A-Za-z]+?)ExaWatcher_([^/]+?)\.dat(?:\.(?:xz|bz2|gz))?$")
MODULE = re.compile(r"^#\s*Collection Module:\s*(\w+?)ExaWatcher\s*$", re.M)
LINUX = re.compile(r"^(?:Linux\s+\S+|.*EDV Base Version)\s+\(([^)\s]+)\)", re.M)
CPUS = re.compile(r"\((\d+) CPU\)")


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
