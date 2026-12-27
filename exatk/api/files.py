"""Files of a case: upload, import from the server, download, and starting the analyses."""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..analyzers import TOOLS, options
from ..ingest.unpack import IngestError, Limits, ingest, ingest_folder
from .deps import actor, db, get_case, jobs, settings

router = APIRouter(prefix="/api/cases/{case_id}", tags=["files"])
browse = APIRouter(prefix="/api/import", tags=["files"])


def _limits(request: Request) -> Limits:
    s = settings(request)
    return Limits(s.max_unpacked, s.max_members)


def _files_dir(request: Request, case_id: int) -> Path:
    return settings(request).case_dir(case_id) / "files"


def _done(request: Request, case_id: int, name: str, report: dict[str, Any]) -> dict[str, Any]:
    added = report["added"]
    kinds: dict[str, int] = {}
    for f in added:
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    if added:
        db(request).touch_case(case_id)
        db(request).audit(actor(request), "files_added", case_id, {"name": name, "files": len(added)})
    return {"added": len(added), "kinds": kinds, "duplicates": report["duplicates"], "skipped": report["skipped"],
            "errors": report["errors"][:20], "unknown": [f["name"] for f in added if f["kind"] == "unknown"][:20]}


@router.get("/files")
def list_files(case_id: int, request: Request):
    get_case(request, case_id)
    rows = db(request).files(case_id)
    return {"files": [{k: x for k, x in f.items() if k not in ("stored", "case_id")} for f in rows],
            "bytes": sum(f["size"] for f in rows)}


@router.post("/files", status_code=201)
async def upload(case_id: int, name: str, request: Request):
    """The request body is the file. Large files go straight to disk, never into memory."""
    get_case(request, case_id)
    limit = settings(request).max_upload
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > limit:
        raise HTTPException(status_code=413, detail=f"the file is larger than the limit of {limit / 1024 ** 3:.3g} GiB")
    folder = _files_dir(request, case_id)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = folder / f"upload-{uuid.uuid4().hex}.part"
    got = 0
    try:
        with open(part, "xb", opener=lambda p, f: os.open(p, f, 0o600)) as out:
            async for chunk in request.stream():
                got += len(chunk)
                if got > limit:
                    raise HTTPException(status_code=413, detail=f"the file is larger than the limit of {limit / 1024 ** 3:.3g} GiB")
                await run_in_threadpool(out.write, chunk) if len(chunk) > 1 << 20 else out.write(chunk)
        if not got:
            raise HTTPException(status_code=422, detail="the file is empty")
        report = await run_in_threadpool(ingest, db(request), case_id, folder, part, name, actor(request), _limits(request))
    except IngestError as exc:
        raise HTTPException(status_code=422, detail=f"{name}: {exc}") from exc
    except OSError as exc:
        if exc.errno == 28:
            raise HTTPException(status_code=507, detail="the server has no disk space left for this file") from exc
        raise
    finally:
        part.unlink(missing_ok=True)
    return _done(request, case_id, name, report)


# ---- folders on the server --------------------------------------------------------------------------
def _allowed(request: Request, raw: str) -> Path:
    path = Path(raw).expanduser().resolve()           # follows links first, so a link cannot lead out
    if not any(path == root or root in path.parents for root in settings(request).import_dirs):
        raise HTTPException(status_code=403, detail="this folder is not in EXATK_IMPORT_DIRS")
    if not path.exists():
        raise HTTPException(status_code=404, detail="no such file or folder")
    return path


@browse.get("")
def browse_folder(request: Request, path: str = ""):
    roots = settings(request).import_dirs
    if not path:
        return {"path": "", "parent": None, "entries": [{"name": str(r), "path": str(r), "dir": True} for r in roots if r.is_dir()]}
    folder = _allowed(request, path)
    if not folder.is_dir():
        raise HTTPException(status_code=422, detail="not a folder")
    entries = []
    try:
        for p in sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))[:2000]:
            if not p.name.startswith("."):
                entries.append({"name": p.name, "path": str(p), "dir": p.is_dir(), "size": p.stat().st_size if p.is_file() else None})
    except OSError as exc:
        raise HTTPException(status_code=403, detail=f"cannot read this folder: {exc.strerror}") from exc
    return {"path": str(folder), "parent": "" if folder in roots else str(folder.parent), "entries": entries}


class ImportIn(BaseModel):
    path: str


@router.post("/import", status_code=201)
def import_path(case_id: int, body: ImportIn, request: Request):
    get_case(request, case_id)
    path = _allowed(request, body.path)
    try:
        report = ingest_folder(db(request), case_id, _files_dir(request, case_id), path, actor(request), _limits(request))
    except IngestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _done(request, case_id, str(path), report)


# ---- one file ------------------------------------------------------------------------------------
def _file(request: Request, case_id: int, file_id: int) -> dict[str, Any]:
    f = db(request).get_file(case_id, file_id)
    if f is None:
        raise HTTPException(status_code=404, detail="this file is no longer in the case")
    return f


@router.get("/files/{file_id}")
def download(case_id: int, file_id: int, request: Request):
    f = _file(request, case_id, file_id)
    name = f["name"].rsplit("/", 1)[-1]
    return FileResponse(_files_dir(request, case_id) / f["stored"], media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


class FileChange(BaseModel):
    kind: str | None = None
    host: str | None = None


@router.patch("/files/{file_id}")
def change_file(case_id: int, file_id: int, body: FileChange, request: Request):
    """Correct what the detection decided."""
    _file(request, case_id, file_id)
    if body.kind is not None and body.kind != "unknown" and (body.kind not in TOOLS or TOOLS[body.kind].repository):
        raise HTTPException(status_code=422, detail="there is no such tool")
    if body.host is not None and not re.fullmatch(r"[\w.\-]{0,64}", body.host):
        raise HTTPException(status_code=422, detail="host: letters, digits, '.', '_' and '-'")
    db(request).set_file(file_id, body.kind, body.host)
    return {"ok": True}


@router.delete("/files/{file_id}")
def delete_file(case_id: int, file_id: int, request: Request):
    f = _file(request, case_id, file_id)
    db(request).delete_file(file_id)
    (_files_dir(request, case_id) / f["stored"]).unlink(missing_ok=True)
    db(request).audit(actor(request), "file_deleted", case_id, {"name": f["name"]})
    return {"ok": True}


# ---- analyses ------------------------------------------------------------------------------------
class AnalyzeIn(BaseModel):
    kinds: list[str] | None = None            # default: every tool that has files
    params: dict[str, Any] | None = None      # only with exactly one tool


@router.post("/analyze", status_code=202)
def analyze(case_id: int, body: AnalyzeIn, request: Request):
    get_case(request, case_id)
    have = [k for k in TOOLS if k in db(request).file_kinds(case_id)]
    kinds = have if body.kinds is None else [k for k in body.kinds if k in have]
    params = None
    if body.params is not None:
        if body.kinds is None or len(kinds) != 1:
            raise HTTPException(status_code=422, detail="options belong to one tool")
        known = {o["key"] for o in options(kinds[0])}
        params = {k: x for k, x in body.params.items() if k in known and x not in (None, "") and len(str(x)) <= 2000}
    ids = jobs(request).submit(case_id, kinds, actor(request), params)
    if ids:
        db(request).audit(actor(request), "analysis_started", case_id, {"tools": kinds, **({"options": params} if params else {})})
    return {"runs": ids}
