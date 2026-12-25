"""FastAPI application factory."""
from __future__ import annotations

import hmac
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from . import validators as v
from .api import audit, auth as auth_api, awr, cases, files, runs, users
from .auth import AUTH_COOKIE, CSRF_HEADER, AuthStore
from .config import STATIC, Settings, load_settings
from .db import Database
from .jobs import JobManager

log = logging.getLogger("exatk")
PUBLIC = {"/api/health", "/api/auth/state", "/api/auth/login"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
SECURITY = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
    # every script comes from this server; ECharts sets inline styles and exports images as blob/data URLs
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                               "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.db = Database(settings.db_path)
        app.state.jobs = JobManager(settings, app.state.db)
        log.info("version %s, data in %s, %d worker(s)", __version__, settings.home, settings.workers)
        yield
        app.state.jobs.close()
        app.state.db.close()

    app = FastAPI(title="Exadata Troubleshooting Toolkit", version=__version__, lifespan=lifespan, docs_url=None,
                  openapi_url="/api/openapi.json", redoc_url=None)
    app.state.settings = settings
    app.state.auth = AuthStore()

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        """Every API call needs a login session, and every change needs the CSRF token."""
        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC:
            sess = request.app.state.auth.get(request.cookies.get(AUTH_COOKIE))
            role = request.app.state.db.user_role(sess.user) if sess else None
            if sess is None or role is None:             # no session, or the login was deleted meanwhile
                request.app.state.auth.drop(request.cookies.get(AUTH_COOKIE))
                return JSONResponse({"error": "login required"}, status_code=401)
            if request.method in UNSAFE and not hmac.compare_digest(
                    request.headers.get(CSRF_HEADER, "").encode(), sess.csrf.encode()):
                return JSONResponse({"error": "missing or invalid CSRF token; reload the page"}, status_code=403)
            request.state.session = sess
            request.state.user = sess.user
            request.state.role = role
        response = await call_next(request)
        for name, value in SECURITY.items():
            response.headers.setdefault(name, value)
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(v.ValidationError)
    async def _validation(_: Request, exc: v.ValidationError):
        return JSONResponse({"error": str(exc), "errors": exc.errors}, status_code=422)

    @app.exception_handler(RequestValidationError)
    async def _request_validation(_: Request, exc: RequestValidationError):
        errors = {".".join(str(p) for p in e["loc"][1:]) or "body": e["msg"] for e in exc.errors()}
        return JSONResponse({"error": "; ".join(f"{k}: {m}" for k, m in errors.items()), "errors": errors}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _internal(_: Request, exc: Exception):
        ref = uuid.uuid4().hex[:8]
        log.error("internal error ref=%s", ref, exc_info=exc)
        return JSONResponse({"error": f"internal error (reference {ref} in the server log)"}, status_code=500)

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    for module in (auth_api, users, audit, cases, files, runs, awr):
        app.include_router(module.router)
    app.include_router(files.browse)

    @app.get("/{path:path}", include_in_schema=False)
    async def page(path: str):
        if path.startswith("api/"):
            return JSONResponse({"error": "not found"}, status_code=404)
        root = STATIC.resolve()
        target = (root / (path or "index.html")).resolve()
        if root not in target.parents or not target.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        vendor = "/vendor/" in f"/{path}"                 # file names there carry their version
        return FileResponse(target, headers={"Cache-Control": "public, max-age=2592000" if vendor else "no-cache"})

    return app
