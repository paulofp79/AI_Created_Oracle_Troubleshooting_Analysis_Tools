from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import __version__
from ..auth import ABSOLUTE_S, AUTH_COOKIE, CSRF_COOKIE, AuthStore, check_new_password, hash_password, verify_password
from .deps import db, settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


def store(request: Request) -> AuthStore:
    return request.app.state.auth


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/state")
def state(request: Request):
    s = store(request).get(request.cookies.get(AUTH_COOKIE))
    role = db(request).user_role(s.user) if s else None
    return {"user": s.user if s and role else None, "role": role, "tls": settings(request).secure_cookies,
            "version": __version__, "setup": not db(request).list_users()}


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(body: LoginIn, request: Request):
    st, ip = store(request), client_ip(request)
    wait = st.locked_for(ip)
    if wait > 0:
        return JSONResponse({"error": f"Too many failed logins; try again in {int(wait) + 1} s."}, status_code=429)
    if not verify_password(body.password, db(request).user_hash(body.username)):
        st.failed(ip)
        db(request).audit(f"{body.username[:32]}@{ip}", "login_failed")
        return JSONResponse({"error": "Wrong user name or password."}, status_code=401)
    st.succeeded(ip)
    token, sess = st.create(body.username)
    db(request).audit(body.username, "login", params={"ip": ip})
    secure = settings(request).secure_cookies
    out = JSONResponse({"user": sess.user, "csrf": sess.csrf})
    # The cookies live as long as a session can. AuthStore.get() ends it earlier when nobody works.
    out.set_cookie(AUTH_COOKIE, token, max_age=ABSOLUTE_S, httponly=True, samesite="strict", secure=secure, path="/")
    # readable by the page on purpose: it sends the value back in X-CSRF-Token (double submit)
    out.set_cookie(CSRF_COOKIE, sess.csrf, max_age=ABSOLUTE_S, httponly=False, samesite="strict", secure=secure,
                   path="/")
    return out


@router.post("/logout")
def logout(request: Request):
    s = store(request).get(request.cookies.get(AUTH_COOKIE))
    store(request).drop(request.cookies.get(AUTH_COOKIE))
    if s:
        db(request).audit(s.user, "logout")
    out = JSONResponse({"user": None})
    out.delete_cookie(AUTH_COOKIE, path="/")
    out.delete_cookie(CSRF_COOKIE, path="/")
    return out


class PasswordIn(BaseModel):
    current: str
    new: str


@router.post("/password")
def change_password(body: PasswordIn, request: Request):
    """Change your own password. Your other sessions end; this one stays."""
    st, ip = store(request), client_ip(request)
    token = request.cookies.get(AUTH_COOKIE)
    s = st.get(token)
    if s is None:
        return JSONResponse({"error": "log in to change your password"},
                            status_code=400)
    wait = st.locked_for(ip)
    if wait > 0:
        return JSONResponse({"error": f"Too many failed attempts; try again in {int(wait) + 1} s."}, status_code=429)
    if not verify_password(body.current, db(request).user_hash(s.user)):
        st.failed(ip)
        db(request).audit(s.user, "password_change_failed", params={"ip": ip})
        return JSONResponse({"error": "The current password is wrong."}, status_code=401)
    st.succeeded(ip)
    try:
        check_new_password(body.new)
    except ValueError as exc:
        return JSONResponse({"error": "validation failed", "errors": {"new": str(exc)}}, status_code=422)
    db(request).set_user(s.user, hash_password(body.new))
    ended = st.drop_user(s.user, keep_token=token)
    db(request).audit(s.user, "password_changed", params={"user": s.user, "other_sessions_ended": ended})
    return {"ok": True, "other_sessions_ended": ended}
