from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from ..config import Settings
from ..db import ROLE_ADMIN, Database
from ..jobs import JobManager


def db(request: Request) -> Database:
    return request.app.state.db


def settings(request: Request) -> Settings:
    return request.app.state.settings


def jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def actor(request: Request) -> str:
    return request.state.user                # set by the login check in main.py; without it there is no request


def is_admin(request: Request) -> bool:
    return request.state.role == ROLE_ADMIN


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="only admins can do this")


def get_case(request: Request, case_id: int) -> dict[str, Any]:
    case = db(request).get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"there is no case #{case_id}")
    return case


def may_delete(request: Request, case: dict[str, Any]) -> bool:
    return is_admin(request) or case["owner"] == actor(request)
