"""Audit log: logins, cases, files, runs, users and AWR connections."""
from __future__ import annotations

from fastapi import APIRouter, Request

from .deps import db

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def audit(request: Request, limit: int = 100, offset: int = 0, action: str = "", actor: str = "", case_id: int | None = None):
    entries, total = db(request).audit_entries(min(max(limit, 1), 1000), max(offset, 0), action or None,
                                               actor.strip()[:64] or None, case_id)
    return {"entries": entries, "total": total, "actions": db(request).audit_actions()}
