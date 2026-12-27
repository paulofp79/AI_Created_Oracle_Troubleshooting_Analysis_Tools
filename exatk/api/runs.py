"""Results: the case overview, series, heat maps, tables and findings."""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from ..analyzers import GROUPS, TOOLS, catalog, options
from ..analyzers.base import from_ms
from ..analyzers.limits import rows as limit_rows
from ..store import RunData
from .deps import actor, db, get_case, jobs

router = APIRouter(prefix="/api", tags=["runs"])


@router.get("/tools")
def tools():
    return {"tools": catalog(), "groups": GROUPS, "limits": limit_rows()}


def _data(request: Request, run_id: int) -> tuple[dict[str, Any], RunData]:
    run = db(request).get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="this run no longer exists")
    try:
        return run, jobs(request).data(run)
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail="this run has no stored result") from exc


def busiest_window(findings: list[dict[str, Any]], start: int | None = None, end: int | None = None) -> list[int] | None:
    """The time where most serious findings overlap: a good first place to look."""
    spans = [(a, b, 3 if f["severity"] == "critical" else 1, f["id"]) for f in findings
             if f["severity"] != "info" and f["mark"] != "ignore" for a, b in f["spans"]
             if start is None or (b >= start and a <= end)]
    if not spans:
        return None
    edges = sorted({x for a, b, _, _ in spans for x in (a, b)})
    best, at = 0, None
    for x in edges:
        score = sum({fid: w for a, b, w, fid in spans if a <= x <= b}.values())
        if score > best:
            best, at = score, x
    hit = [(a, b) for a, b, _, _ in spans if a <= at <= b]
    # the core of the overlap: from the median start to the median end
    lo, hi = sorted(a for a, _ in hit)[len(hit) // 2], sorted(b for _, b in hit)[len(hit) // 2]
    pad = max((hi - lo) // 5, 60_000)
    return [lo - pad, hi + pad]


@router.get("/cases/{case_id}/overview")
def overview(case_id: int, request: Request):
    get_case(request, case_id)
    counts = db(request).file_kinds(case_id)
    runs = db(request).runs(case_id)
    current = {r["kind"]: r for r in runs if r["current"]}
    latest: dict[str, dict[str, Any]] = {}
    for r in runs:                              # newest first
        latest.setdefault(r["kind"], r)
    kinds = [k for k in TOOLS if k in counts or k in current or (TOOLS[k].repository and k in latest)]
    headline = []
    for k in kinds:
        if k not in current:
            continue
        try:
            meta = jobs(request).data(current[k]).meta
        except (FileNotFoundError, KeyError):
            continue
        headline += [{"run": current[k]["id"], "kind": k, **{x: s[x] for x in ("id", "metric", "label", "unit", "entity", "host", "max", "avg", "max_t")}}
                     for s in meta["series"] if s["headline"]]
    findings = db(request).findings(case_id)
    # a log can reach back months. When there are samples of the problem, they set the time range of the case
    spans = {k: (r["summary"]["start"], r["summary"]["end"]) for k, r in current.items() if r["summary"] and r["summary"].get("start") is not None}
    main = {k: v for k, v in spans.items() if not TOOLS[k].history} or spans
    start, end = (min(a for a, _ in main.values()), max(b for _, b in main.values())) if main else (None, None)
    apart = [{"kind": k, "start": a, "end": b} for k, (a, b) in spans.items() if k not in main and (b < start or a > end)]
    return {"kinds": [{"kind": k, "files": counts.get(k, {}).get("files", 0), "run": current.get(k), "latest": latest.get(k),
                       "critical": sum(1 for f in findings if f["kind"] == k and f["severity"] == "critical" and f["mark"] != "ignore"),
                       "warning": sum(1 for f in findings if f["kind"] == k and f["severity"] == "warning" and f["mark"] != "ignore")}
                      for k in kinds],
            "unknown": counts.get("unknown", {}).get("files", 0), "findings": findings, "headline": headline,
            "start": start, "end": end, "apart": apart, "busiest": busiest_window(findings, start, end),
            "active": [{k: r[k] for k in ("id", "kind", "status", "done", "files")} for r in db(request).active_runs(case_id)]}


@router.get("/cases/{case_id}/progress")
def progress(case_id: int, request: Request):
    get_case(request, case_id)
    return {"active": [{k: r[k] for k in ("id", "kind", "status", "done", "files")} for r in db(request).active_runs(case_id)]}


@router.get("/cases/{case_id}/runs")
def list_runs(case_id: int, request: Request):
    get_case(request, case_id)
    rows = db(request).runs(case_id)
    for r in rows:
        r["stored"] = r["status"] == "ok" and jobs(request).folder(r).is_dir()
    return {"runs": rows}


@router.get("/cases/{case_id}/changes")
def changes(case_id: int, start: int, end: int, request: Request, limit: int = 40):
    """Which metrics moved most inside the window, across every tool of the case."""
    get_case(request, case_id)
    if end <= start:
        raise HTTPException(status_code=422, detail="the window ends before it starts")
    out = []
    for r in db(request).runs(case_id, current=True):
        try:
            out += [{"run": r["id"], "kind": r["kind"], **c} for c in jobs(request).data(r).changes(start, end, 200)]
        except (FileNotFoundError, KeyError):
            continue
    out.sort(key=lambda c: -c["score"])
    return {"changes": out[:min(max(limit, 1), 200)], "total": len(out)}


@router.get("/runs/{run_id}")
def read_run(run_id: int, request: Request):
    run, data = _data(request, run_id)
    return {**run, "result": data.meta, "findings": db(request).findings(run["case_id"], run_id), "options": options(run["kind"])}


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: int, request: Request):
    run = db(request).get_run(run_id)
    if run is None or not jobs(request).cancel(run_id, f"Stopped by {actor(request)}."):
        raise HTTPException(status_code=409, detail="this run is not in progress")
    db(request).audit(actor(request), "analysis_stopped", run["case_id"], {"tool": run["kind"]})
    return {"ok": True}


@router.get("/runs/{run_id}/series")
def series(run_id: int, ids: str, request: Request, start: int | None = None, end: int | None = None, points: int = 1200,
           stack: bool = False):
    _, data = _data(request, run_id)
    try:
        wanted = [int(x) for x in ids.split(",") if x][:100]
        if stack:
            return {"series": data.stacked([i for i in wanted if 0 <= i], start, end, min(max(points, 50), 5000))}
        return {"series": [data.points(i, start, end, min(max(points, 50), 5000)) for i in wanted if 0 <= i]}
    except (ValueError, IndexError) as exc:
        raise HTTPException(status_code=422, detail="unknown series") from exc


@router.get("/runs/{run_id}/heat")
def heat(run_id: int, metric: str, request: Request, start: int | None = None, end: int | None = None, cols: int = 160,
         rows: int = 40, host: str = ""):
    _, data = _data(request, run_id)
    return data.heat(metric, start, end, min(max(cols, 10), 400), min(max(rows, 1), 400), host)


@router.get("/runs/{run_id}/tables/{name}")
def table(run_id: int, name: str, request: Request, q: str = "", sort: str = "", desc: bool = False, limit: int = 100,
          offset: int = 0, start: int | None = None, end: int | None = None, only: str = ""):
    _, data = _data(request, run_id)
    key, _, value = only.partition("=")
    try:
        return data.page(name, q[:200], sort, desc, min(max(limit, 1), 5000), max(offset, 0), start, end, {key: value} if key else None)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="there is no such table") from exc


@router.get("/runs/{run_id}/extra/{name}")
def extra(run_id: int, name: str, request: Request):
    run, _ = _data(request, run_id)
    path = jobs(request).folder(run) / f"extra-{name}.json.gz"
    if not name.isidentifier() or not path.is_file():
        raise HTTPException(status_code=404, detail="this run has no such data")
    return Response(path.read_bytes(), media_type="application/json", headers={"Content-Encoding": "gzip"})


def csv_lines(header: list[str], rows: Any) -> Iterator[str]:
    """Cells that a spreadsheet would run as a formula get a leading apostrophe."""
    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(header)
    for n, row in enumerate(rows, 1):
        out.writerow(["" if x is None else "'" + x if isinstance(x, str) and x[:1] in "=+-@\t\r" else x for x in row])
        if n % 500 == 0:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()


def csv_response(name: str, header: list[str], rows: Any) -> StreamingResponse:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
    return StreamingResponse(csv_lines(header, rows), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{safe}.csv"'})


@router.get("/runs/{run_id}/tables/{name}/csv")
def table_csv(run_id: int, name: str, request: Request, q: str = "", start: int | None = None, end: int | None = None, only: str = ""):
    run, data = _data(request, run_id)
    key, _, value = only.partition("=")
    try:
        page = data.page(name, q[:200], "", False, 10 ** 9, 0, start, end, {key: value} if key else None)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="there is no such table") from exc
    times = [i for i, c in enumerate(page["columns"]) if c["type"] == "time"]
    rows = ([from_ms(x).isoformat(sep=" ") if i in times and x is not None else x for i, x in enumerate(r)] for r in page["rows"])
    return csv_response(f"case{run['case_id']}_{run['kind']}_{name}", [c["label"] for c in page["columns"]], rows)


@router.get("/runs/{run_id}/series/csv")
def series_csv(run_id: int, ids: str, request: Request, start: int | None = None, end: int | None = None):
    """Every sample of the chosen series, not the reduced ones the chart shows."""
    run, data = _data(request, run_id)
    try:
        wanted = [int(x) for x in ids.split(",") if x][:100]
        infos = [data.meta["series"][i] for i in wanted]
    except (ValueError, IndexError) as exc:
        raise HTTPException(status_code=422, detail="unknown series") from exc

    def rows() -> Iterator[list[Any]]:
        for i, s in zip(wanted, infos):
            t, v = data.series(i)
            for a, b in zip(t.tolist(), v.tolist()):
                if (start is None or a >= start) and (end is None or a <= end):
                    yield [from_ms(a).isoformat(sep=" "), s["host"], s["entity"], s["label"], s["unit"], None if b != b else float(f"{b:.7g}")]
    return csv_response(f"case{run['case_id']}_{run['kind']}_series", ["time", "host", "entity", "metric", "unit", "value"], rows())


class MarkIn(BaseModel):
    mark: str | None = None


@router.patch("/cases/{case_id}/findings/{finding_id}")
def mark_finding(case_id: int, finding_id: int, body: MarkIn, request: Request):
    get_case(request, case_id)
    if body.mark not in (None, "cause", "ignore"):
        raise HTTPException(status_code=422, detail="mark a finding as 'cause', 'ignore' or nothing")
    if not db(request).mark_finding(case_id, finding_id, body.mark, actor(request)):
        raise HTTPException(status_code=404, detail="this finding no longer exists; the tool was run again")
    db(request).audit(actor(request), "finding_marked", case_id, {"finding": finding_id, "mark": body.mark})
    return {"ok": True}
