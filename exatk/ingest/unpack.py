"""Take uploaded files and archives into a case.

Members are stored under a generated name, so nothing in an archive can choose where it is written; links and
devices are skipped; the number of files and the total unpacked size are limited (a small archive can hold a
very large one)."""
from __future__ import annotations

import hashlib
import os
import shutil
import tarfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Iterator

from .detect import detect

CHUNK = 1024 * 1024
SKIP_DIRS = ("Charts.ExaWatcher",)                 # ready-made HTML charts inside an ExaWatcher bundle
SKIP_NAMES = (".DS_Store", "Thumbs.db")


class IngestError(Exception):
    pass


class Limits:
    def __init__(self, max_bytes: int, max_files: int):
        self.left, self.files_left = max_bytes, max_files
        self.max_bytes, self.max_files = max_bytes, max_files

    def file(self) -> None:
        self.files_left -= 1
        if self.files_left < 0:
            raise IngestError(f"the archive holds more than {self.max_files:,} files")

    def take(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise IngestError(f"the content is larger than the limit of {self.max_bytes / 1024 ** 3:.3g} GiB when unpacked")


def clean_name(name: str) -> str:
    """A label for people: relative, no '..', no control characters, at most 400 characters."""
    parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in ("/", "..", ".")]
    text = "/".join(parts) or "file"
    return "".join(c for c in text if c.isprintable())[-400:]


def is_archive(path: Path) -> bool:
    if zipfile.is_zipfile(path):
        return True
    try:
        with tarfile.open(path) as tf:              # .tar, .tar.gz, .tar.bz2, .tar.xz; a plain .xz file raises
            return tf.next() is not None
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return False


def members(path: Path) -> Iterator[tuple[str, BinaryIO]]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                if info.flag_bits & 1:
                    raise IngestError("the zip file is password protected")
                with zf.open(info) as fh:
                    yield info.filename, fh
        return
    with tarfile.open(path) as tf:
        for m in tf:
            if m.isfile():
                fh = tf.extractfile(m)
                if fh is not None:
                    with fh:
                        yield m.name, fh


def _store(src: BinaryIO, folder: Path, limits: Limits) -> tuple[Path, int, str]:
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / uuid.uuid4().hex
    digest, size = hashlib.sha256(), 0
    try:
        with open(target, "xb", opener=lambda p, f: os.open(p, f, 0o600)) as out:
            while chunk := src.read(CHUNK):
                limits.take(len(chunk))
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target, size, digest.hexdigest()


def ingest(db: Any, case_id: int, folder: Path, path: Path, name: str, user: str, limits: Limits,
           archive: str | None = None, depth: int = 0) -> dict[str, Any]:
    """Add one file, or every file inside an archive, to the case. `path` itself is left alone."""
    report: dict[str, Any] = {"added": [], "duplicates": 0, "skipped": 0, "errors": []}
    name = clean_name(name)
    if is_archive(path):
        if depth >= 2:
            report["errors"].append(f"{name}: archives nested more than two deep are not opened")
            return report
        try:
            for member, fh in members(path):
                label = clean_name(member)
                if any(d in label for d in SKIP_DIRS) or PurePosixPath(label).name.startswith("._") \
                        or PurePosixPath(label).name in SKIP_NAMES:
                    report["skipped"] += 1
                    continue
                limits.file()
                stored, size, sha = _store(fh, folder, limits)
                try:
                    if is_archive(stored):
                        inner = ingest(db, case_id, folder, stored, label, user, limits, f"{archive or name}", depth + 1)
                        stored.unlink(missing_ok=True)
                        for key, value in inner.items():
                            report[key] += value
                    else:
                        _register(db, case_id, stored, label, archive or name, user, size, sha, report)
                except BaseException:
                    stored.unlink(missing_ok=True)
                    raise
        except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, NotImplementedError, RuntimeError) as exc:
            report["errors"].append(f"{name}: the archive is damaged or uses an unsupported method ({exc}); "
                                    f"{len(report['added'])} file(s) were read before the problem")
        return report
    limits.file()
    with open(path, "rb") as fh:
        stored, size, sha = _store(fh, folder, limits)
    _register(db, case_id, stored, name, archive, user, size, sha, report)
    return report


def _register(db: Any, case_id: int, stored: Path, name: str, archive: str | None, user: str, size: int, sha: str,
              report: dict[str, Any]) -> None:
    kind, host, meta = detect(name, stored)
    if archive:
        meta["archive"] = archive
    fid = db.add_file(case_id, name, kind, size, sha, stored.name, user, host, archive, meta)
    if fid is None:
        stored.unlink(missing_ok=True)
        report["duplicates"] += 1
    else:
        report["added"].append({"id": fid, "name": name, "kind": kind, "host": host, "size": size})


def ingest_folder(db: Any, case_id: int, folder: Path, source: Path, user: str, limits: Limits) -> dict[str, Any]:
    """Add a file or a whole folder that is already on the server."""
    total: dict[str, Any] = {"added": [], "duplicates": 0, "skipped": 0, "errors": []}
    root = source.parent
    paths = [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file() and not p.is_symlink())
    for p in paths:
        label = str(p.relative_to(root))
        if any(d in label for d in SKIP_DIRS) or p.name in SKIP_NAMES:
            total["skipped"] += 1
            continue
        try:
            one = ingest(db, case_id, folder, p, label, user, limits)
        except PermissionError:
            total["errors"].append(f"{label}: no permission to read it")
            continue
        for key, value in one.items():
            total[key] += value
    return total


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
