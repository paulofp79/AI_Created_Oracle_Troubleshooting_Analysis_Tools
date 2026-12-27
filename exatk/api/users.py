"""Logins, managed by admins on the Users page (the command `./app.sh set-password` does the same on the
server and stays the way back in if every admin password is lost).

Guards: nobody deletes their own login, and the last admin can neither be deleted nor made an operator.
Deleting a login, resetting its password or changing its role ends that user's sessions.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import validators as v
from ..auth import AUTH_COOKIE, check_new_password, check_username, hash_password
from ..db import ROLE_ADMIN, ROLES
from .deps import actor, db, require_admin

router = APIRouter(prefix="/api/users", tags=["users"], dependencies=[Depends(require_admin)])


class UserIn(BaseModel):
    username: Any = None
    password: Any = None
    role: Any = "operator"


class UserChange(BaseModel):
    password: Any = None
    role: Any = None


def _check_password(pw: Any, errors: dict[str, str]) -> str:
    if not isinstance(pw, str):
        errors["password"] = "required"
        return ""
    try:
        return check_new_password(pw)
    except ValueError as exc:
        errors["password"] = str(exc)
        return ""


def _check_role(role: Any, errors: dict[str, str]) -> str:
    if role not in ROLES:
        errors["role"] = f"one of {', '.join(ROLES)}"
        return ""
    return role


def _me(request: Request) -> str | None:
    return getattr(request.state, "user", None)


def _existing(request: Request, name: str) -> str:
    role = db(request).user_role(name)
    if role is None:
        raise HTTPException(status_code=404, detail=f"no login '{name}'")
    return role


def _view(request: Request) -> dict[str, Any]:
    me = _me(request)
    rows = db(request).user_rows()
    return {"users": [{**r, "me": r["username"] == me} for r in rows],
            "admins": sum(1 for r in rows if r["role"] == ROLE_ADMIN)}


@router.get("")
def list_users(request: Request):
    return _view(request)


@router.post("", status_code=201)
def create_user(body: UserIn, request: Request):
    errors: dict[str, str] = {}
    name = ""
    try:
        name = check_username(body.username if isinstance(body.username, str) else "")
    except ValueError as exc:
        errors["username"] = str(exc)
    pw = _check_password(body.password, errors)
    role = _check_role(body.role, errors)
    if errors:
        raise v.ValidationError(errors)
    if db(request).user_role(name) is not None:
        raise HTTPException(status_code=409, detail=f"login '{name}' already exists")
    db(request).set_user(name, hash_password(pw), role)
    db(request).audit(actor(request), "user_created", params={"user": name, "role": role})
    return _view(request)


@router.put("/{name}")
def change_user(name: str, body: UserChange, request: Request):
    old_role = _existing(request, name)
    errors: dict[str, str] = {}
    pw = _check_password(body.password, errors) if body.password not in (None, "") else None
    role = _check_role(body.role, errors) if body.role is not None else None
    if pw is None and role is None and not errors:
        errors["body"] = "give a new password, a role, or both"
    if errors:
        raise v.ValidationError(errors)
    if role and role != ROLE_ADMIN and old_role == ROLE_ADMIN and db(request).count_admins() <= 1:
        raise HTTPException(status_code=409, detail=f"'{name}' is the last admin; make another user admin first")
    me, token = _me(request), request.cookies.get(AUTH_COOKIE)
    store = request.app.state.auth
    if pw is not None:
        db(request).set_user(name, hash_password(pw))
        db(request).audit(actor(request), "password_changed", params={"user": name})
    if role is not None and role != old_role:
        db(request).set_role(name, role)
        db(request).audit(actor(request), "role_changed", params={"user": name, "from": old_role, "to": role})
    if pw is not None or (role is not None and role != old_role):
        store.drop_user(name, keep_token=token if name == me else None)
    return _view(request)


@router.delete("/{name}")
def delete_user(name: str, request: Request):
    role = _existing(request, name)
    if name == _me(request):
        raise HTTPException(status_code=409, detail="you cannot delete your own login")
    if role == ROLE_ADMIN and db(request).count_admins() <= 1:
        raise HTTPException(status_code=409, detail=f"'{name}' is the last admin")
    db(request).delete_user(name)
    request.app.state.auth.drop_user(name)
    db(request).audit(actor(request), "user_deleted", params={"user": name, "role": role})
    return _view(request)
