"""The AWR repository: connecting, choosing database and period, starting an analysis, and the transfer report."""
from __future__ import annotations

import gzip
import json
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from ..analyzers import TOOLS
from ..awr import report
from ..awr.history import parse_time
from ..awr.oracle import Login, check_sql, connect
from ..awr.transfer import DataUnavailable, Repository, counter_bounds, dataset_csvs, wall
from ..validators import ValidationError
from .deps import actor, db, get_case, jobs

router = APIRouter(prefix="/api", tags=["awr"])
COMMON = {"dbid": 20, "start": 30, "end": 30, "context": 10}
PARAMS = {  # tool -> options and their longest text
    "awr": {"compare": 30, "events": 1000, "top": 3},
    "awrsql": {"sql_id": 13},
    "ractransfer": {"scope": 60, "unit": 20, "evidence": 500},
    "awrquery": {"sql": 20_000, "time": 200, "values": 1000, "group": 200, "order": 3},
}


def current(request: Request) -> Login:
    if request.state.session.awr is None:
        raise HTTPException(status_code=409, detail="Connect to the AWR repository first. The password is kept in memory only, so it is asked again after a restart or a new login.")
    return request.state.session.awr


def ask(login: Login, work: Any) -> Any:
    """Run a few quick queries now, with the message of the database when they fail."""
    try:
        with connect(login) as conn:
            return work(Repository(conn))
    except Exception as exc:
        raise HTTPException(status_code=422, detail=login.explain(exc)) from None


def _databases(repo: Repository) -> list[dict[str, Any]]:
    names = {r["dbid"]: r for r in repo.query("Database names", "SELECT dbid, MAX(db_name) db_name, COUNT(DISTINCT instance_number) instances FROM dba_hist_database_instance GROUP BY dbid")}
    out = [{"dbid": int(r["dbid"]), "first": wall(r["first_time"]).isoformat(sep=" ", timespec="seconds"), "last": wall(r["last_time"]).isoformat(sep=" ", timespec="seconds"),
            "name": names.get(r["dbid"], {}).get("db_name") or "", "instances": names.get(r["dbid"], {}).get("instances") or 0} for r in repo.dbids()]
    return sorted(out, key=lambda d: d["last"], reverse=True)


def _state(request: Request) -> dict[str, Any]:
    s = request.state.session
    saved = []
    for c in db(request).connections(actor(request)):
        address, _, service = c["dsn"].partition("/")
        host, _, port = address.rpartition(":")
        saved.append({"id": c["id"], "name": c["name"], "host": host, "port": int(port), "service": service, "username": c["username"], "mode": c["mode"]})
    return {"connected": {"username": s.awr.username, "dsn": s.awr.dsn, "mode": s.awr.mode} if s.awr else None, "databases": s.awr_databases if s.awr else [], "saved": saved}


@router.get("/awr")
def state(request: Request):
    return _state(request)


class ConnectIn(BaseModel):
    host: str
    port: int = 1521
    service: str
    username: str
    password: str
    mode: str = ""
    remember: bool = False


@router.post("/awr/connect")
def open_connection(body: ConnectIn, request: Request):
    s = request.state.session
    s.awr, s.awr_databases = None, []
    login = Login(body.host.strip(), body.port, body.service.strip(), body.username.strip(), body.password, body.mode)
    if bad := login.errors():
        raise ValidationError(bad)
    found = ask(login, _databases)
    if not found:
        raise HTTPException(status_code=422, detail="Connected, but DBA_HIST_SNAPSHOT is empty for this user. Check that AWR data was imported and that the service is the right container.")
    s.awr, s.awr_databases = login, found
    if body.remember:
        db(request).save_connection(actor(request), f"{login.username}@{login.dsn}{' as SYSDBA' if login.mode else ''}", login.dsn, login.username, login.mode)
    db(request).audit(actor(request), "awr_connected", params={"database": login.dsn, "user": login.username})
    return _state(request)


@router.post("/awr/disconnect")
def disconnect(request: Request):
    request.state.session.awr, request.state.session.awr_databases = None, []
    return _state(request)


@router.delete("/awr/connections/{conn_id}")
def forget(conn_id: int, request: Request):
    db(request).delete_connection(actor(request), conn_id)
    return _state(request)


@router.get("/awr/events")
def events(dbid: int, request: Request):
    """Names of the wait events in the newest snapshots, to choose from."""
    rows = ask(current(request), lambda r: r.query("Event names", """SELECT DISTINCT event_name
FROM dba_hist_system_event
WHERE dbid = :dbid AND event_name IS NOT NULL
  AND snap_id > (SELECT MAX(snap_id) - 8 FROM dba_hist_snapshot WHERE dbid = :dbid)
ORDER BY event_name""", {"dbid": dbid}))
    return {"events": [r["event_name"] for r in rows]}


@router.get("/awr/containers")
def containers(dbid: int, start: str, end: str, request: Request):
    """Containers with block transfers in the period. Their numbers are never added together."""
    def work(repo: Repository) -> dict[str, Any]:
        a, b = parse_time(start), parse_time(end)
        contexts = repo.snapshot_contexts(dbid)
        context = next((c for c in (0, 1) if c in contexts), contexts[0] if contexts else None)
        low, high = counter_bounds(repo.snapshots(dbid, a, b, context), a, b)
        found = sorted(repo.scopes(dbid, low, high), key=lambda s: (s["con_id"] is None, s["con_id"] or 0))
        return {"contexts": contexts, "scopes": [f"{s['con_dbid']}/{s['con_id']}" for s in found]}
    return ask(current(request), work)


class RunIn(BaseModel):
    kind: str
    params: dict[str, Any]


def check_params(kind: str, raw: dict[str, Any]) -> dict[str, str]:
    known, bad = {**COMMON, **PARAMS[kind]}, {}
    p = {k: str(raw[k]).strip() for k in known if raw.get(k) not in (None, "")}
    for k, v in p.items():
        if len(v) > known[k]:
            bad[k] = f"at most {known[k]} characters"
    if not p.get("dbid", "").isdigit():
        bad["dbid"] = "choose a database"
    times: dict[str, datetime] = {}
    for k in ("start", "end", "compare"):
        if k in p or k != "compare":
            try:
                times[k] = parse_time(p.get(k, ""))
            except DataUnavailable as exc:
                bad[k] = str(exc)
    if "start" in times and "end" in times and times["start"] >= times["end"]:
        bad["end"] = "the period ends before it starts"
    if kind == "awrsql" and not re.fullmatch(r"[0-9a-z]{13}", p.get("sql_id", "").lower()):
        bad["sql_id"] = "a SQL_ID has 13 letters and digits, such as 7ws837zynp1zv"
    if kind == "ractransfer" and p.get("unit"):
        if p["unit"] not in ("microseconds", "milliseconds", "centiseconds"):
            bad["unit"] = "microseconds, milliseconds or centiseconds"
        elif not p.get("evidence"):
            bad["evidence"] = "say how the unit was verified"
    if kind == "awrquery":
        try:
            check_sql(p.get("sql", ""))
        except ValueError as exc:
            bad["sql"] = str(exc)
    if bad:
        raise ValidationError(bad)
    return p


@router.post("/cases/{case_id}/awr", status_code=202)
def start(case_id: int, body: RunIn, request: Request):
    get_case(request, case_id)
    if body.kind not in PARAMS:
        raise HTTPException(status_code=422, detail="there is no such analysis")
    login = current(request)
    params = check_params(body.kind, body.params)
    params["repository"] = f"{login.username}@{login.dsn}"
    rid = jobs(request).submit_awr(case_id, body.kind, actor(request), params, login.secret())
    db(request).audit(actor(request), "analysis_started", case_id, {"tools": [body.kind], "options": params})
    return {"run": rid}


# ---- the transfer report ---------------------------------------------------------------------------
def _transfer(request: Request, run_id: int) -> tuple[dict[str, Any], dict[str, Any], str]:
    run = db(request).get_run(run_id)
    path = jobs(request).folder(run) / "extra-report.json.gz" if run and run["kind"] == "ractransfer" else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="this run has no transfer report")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        stored = json.load(fh)
    return run, stored["dataset"], stored["sql"]


@router.get("/runs/{run_id}/transfer")
def transfer_report(run_id: int, request: Request, theme: str = ""):
    _, data, sql = _transfer(request, run_id)
    return HTMLResponse(report.render_report(data, sql, theme), headers={"Content-Security-Policy": report.POLICY})


@router.get("/runs/{run_id}/transfer/{name}")
def transfer_file(run_id: int, name: str, request: Request):
    run, data, sql = _transfer(request, run_id)
    if name == "report.html":
        body, media = report.render_report(data, sql).encode(), "text/html; charset=utf-8"
    elif name == "report.zip":
        body, media = report.report_bundle(data, sql), "application/zip"
    elif name == "queries.sql":
        body, media = sql.encode(), "text/plain; charset=utf-8"
    elif name in ("transfers.csv", "cache.csv"):
        body, media = dataset_csvs(data)[name].encode(), "text/csv; charset=utf-8"
    else:
        raise HTTPException(status_code=404, detail="there is no such file")
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="case{run["case_id"]}_rac_{name}"', "Content-Security-Policy": report.POLICY})


assert set(PARAMS) == {k for k, t in TOOLS.items() if t.repository}
