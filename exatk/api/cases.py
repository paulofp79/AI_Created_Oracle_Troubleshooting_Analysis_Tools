"""Cases and their notes. Every login sees and edits every case; only the owner or an admin deletes one."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .. import report, validators as v
from ..analyzers.base import clock
from ..ingest.unpack import remove_tree
from . import runs
from .deps import actor, db, get_case, is_admin, jobs, may_delete, settings

router = APIRouter(prefix="/api/cases", tags=["cases"])
MAX_NOTE = 20_000


@router.get("")
def list_cases(request: Request, q: str = "", status: str = "", owner: str = "", limit: int = 50, offset: int = 0):
    rows, total = db(request).list_cases(q[:200], status, owner, min(max(limit, 1), 200), max(offset, 0))
    return {"cases": rows, "total": total}


@router.post("", status_code=201)
def create_case(body: dict[str, Any], request: Request):
    fields = v.case_fields(body, creating=True)
    cid = db(request).create_case(actor(request), **fields)
    db(request).audit(actor(request), "case_created", cid, {"title": fields["title"]})
    return get_case(request, cid)


@router.get("/{case_id}")
def read_case(case_id: int, request: Request):
    case = get_case(request, case_id)
    return {**case, "can_delete": may_delete(request, case)}


@router.patch("/{case_id}")
def update_case(case_id: int, body: dict[str, Any], request: Request):
    old = get_case(request, case_id)
    fields = {k: x for k, x in v.case_fields(body).items() if x != old[k]}
    if fields:
        db(request).update_case(case_id, **fields)
        db(request).audit(actor(request), "case_changed", case_id, {
            k: x if k in ("status", "title", "system", "sr", "tags") else "…" for k, x in fields.items()})
    return read_case(case_id, request)


@router.delete("/{case_id}")
def delete_case(case_id: int, request: Request):
    case = get_case(request, case_id)
    if not may_delete(request, case):
        raise HTTPException(status_code=403, detail=f"only {case['owner']} or an admin can delete this case")
    jobs(request).forget_case(case_id)
    db(request).delete_case(case_id)
    remove_tree(settings(request).case_dir(case_id))
    db(request).audit(actor(request), "case_deleted", case_id, {"title": case["title"], "owner": case["owner"]})
    return {"ok": True}


# ---- notes ---------------------------------------------------------------------------------------
class NoteIn(BaseModel):
    body: str
    t_from: int | None = None
    t_to: int | None = None
    page: str | None = None


def _note_text(body: str) -> str:
    text = body.strip()
    if not text or len(text) > MAX_NOTE:
        raise v.ValidationError({"body": f"write something, up to {MAX_NOTE:,} characters"})
    return text


def _own_note(request: Request, case_id: int, note_id: int) -> dict[str, Any]:
    note = db(request).get_note(case_id, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="this note no longer exists")
    if note["author"] != actor(request) and not is_admin(request):
        raise HTTPException(status_code=403, detail=f"only {note['author']} or an admin can change this note")
    return note


@router.get("/{case_id}/notes")
def list_notes(case_id: int, request: Request):
    get_case(request, case_id)
    me, admin = actor(request), is_admin(request)
    return {"notes": [{**n, "mine": n["author"] == me or admin} for n in db(request).notes(case_id)]}


@router.post("/{case_id}/notes", status_code=201)
def add_note(case_id: int, body: NoteIn, request: Request):
    get_case(request, case_id)
    text = _note_text(body.body)
    db(request).add_note(case_id, actor(request), text, body.t_from, body.t_to, (body.page or "")[:40] or None)
    return list_notes(case_id, request)


@router.put("/{case_id}/notes/{note_id}")
def edit_note(case_id: int, note_id: int, body: NoteIn, request: Request):
    _own_note(request, case_id, note_id)
    db(request).edit_note(note_id, _note_text(body.body))
    return list_notes(case_id, request)


@router.delete("/{case_id}/notes/{note_id}")
def delete_note(case_id: int, note_id: int, request: Request):
    note = _own_note(request, case_id, note_id)
    db(request).delete_note(note_id)
    db(request).audit(actor(request), "note_deleted", case_id, {"author": note["author"]})
    return list_notes(case_id, request)


# ---- report --------------------------------------------------------------------------------------
@router.get("/{case_id}/report")
def case_report(case_id: int, request: Request, start: int | None = None, end: int | None = None, notes: bool = True, download: bool = False):
    """The case as one HTML file. With start and end it covers that time only."""
    case, d = get_case(request, case_id), db(request)
    if (start is None) != (end is None) or (start is not None and end <= start):
        raise HTTPException(status_code=422, detail="the window ends before it starts")
    ov = runs.overview(case_id, request)
    window = (start, end) if start is not None else None
    moved = window or ov["busiest"]
    changed = runs.changes(case_id, moved[0], moved[1], request, 15)["changes"] if moved else []
    page = report.render(case, ov, d.notes(case_id) if notes else None, changed, moved, jobs(request).data, d.files(case_id), window, actor(request))
    d.audit(actor(request), "report_made", case_id, {"notes": notes, **({"window": [clock(start), clock(end)]} if window else {})})
    headers = {"Content-Security-Policy": report.POLICY}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{report.file_name(case)}"'
    return HTMLResponse(page, headers=headers)
