"""Runs analyses in the background, a few at a time, each in its own process."""
from __future__ import annotations

import json
import logging
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .analyzers import TOOLS
from .config import ROOT, Settings
from .db import Database, utcnow
from .store import ResultCache, RunData

log = logging.getLogger("exatk.jobs")
KEEP_RESULTS = 3            # earlier results kept per tool, besides the one on show


class JobManager:
    def __init__(self, settings: Settings, db: Database):
        self.settings, self.db = settings, db
        self.cache = ResultCache()
        self._queue: queue.Queue[int | None] = queue.Queue()
        self._procs: dict[int, subprocess.Popen] = {}
        self._cancelled: set[int] = set()
        self._logins: dict[int, dict[str, Any]] = {}      # run -> database login, in memory until the run starts
        self._lock = threading.Lock()
        self._closing = False
        for r in db.active_runs():              # left behind by a stopped server
            db.update_run(r["id"], status="interrupted", ended_at=utcnow(), message="The server stopped during this run.")
            shutil.rmtree(self._tmp(r), ignore_errors=True)
        self._threads = [threading.Thread(target=self._work, name=f"job-{i}", daemon=True) for i in range(settings.workers)]
        for t in self._threads:
            t.start()

    # ---- where things are --------------------------------------------------------------------
    def folder(self, run: dict[str, Any]) -> Path:
        return self.settings.case_dir(run["case_id"]) / "runs" / str(run["id"])

    def _tmp(self, run: dict[str, Any]) -> Path:
        return self.settings.case_dir(run["case_id"]) / "runs" / f"{run['id']}.tmp"

    def data(self, run: dict[str, Any]) -> RunData:
        return self.cache.get(run["id"], self.folder(run))

    # ---- starting and stopping ---------------------------------------------------------------
    def submit(self, case_id: int, kinds: list[str], user: str, params: dict[str, Any] | None = None) -> list[int]:
        """Queue one run per tool. A run of the same tool that has not started yet is replaced."""
        counts = self.db.file_kinds(case_id)
        out = []
        for kind in kinds:
            if kind not in TOOLS or kind not in counts:
                continue
            for r in self.db.active_runs(case_id):
                if r["kind"] == kind:
                    self.cancel(r["id"], "Replaced by a newer run.")
            p = params
            if p is None:                       # files were added: keep the options chosen last time
                p = next((r["params"] for r in self.db.runs(case_id, current=True) if r["kind"] == kind), {})
            rid = self.db.add_run(case_id, kind, user, counts[kind]["files"], p)
            out.append(rid)
            self._queue.put(rid)
        return out

    def submit_awr(self, case_id: int, kind: str, user: str, params: dict[str, Any], login: dict[str, Any]) -> int:
        """Queue a run that reads an AWR database. It has steps instead of files."""
        for r in self.db.active_runs(case_id):
            if r["kind"] == kind:
                self.cancel(r["id"], "Replaced by a newer run.")
        rid = self.db.add_run(case_id, kind, user, TOOLS[kind].steps, params)
        self._logins[rid] = login
        self._queue.put(rid)
        return rid

    def cancel(self, run_id: int, why: str = "Stopped.") -> bool:
        with self._lock:
            run = self.db.get_run(run_id)
            if run is None or run["status"] not in ("queued", "running"):
                return False
            self._cancelled.add(run_id)
            self._logins.pop(run_id, None)
            proc = self._procs.get(run_id)
            self.db.update_run(run_id, status="cancelled", ended_at=utcnow(), message=why)
        if proc is not None:
            proc.terminate()
        return True

    def forget_case(self, case_id: int) -> None:
        for r in self.db.active_runs(case_id):
            self.cancel(r["id"])
        for r in self.db.runs(case_id):
            self.cache.drop(r["id"])

    def close(self) -> None:
        self._closing = True
        for _ in self._threads:
            self._queue.put(None)
        with self._lock:
            procs = dict(self._procs)
        for rid, proc in procs.items():
            self.db.update_run(rid, status="interrupted", ended_at=utcnow(), message="The server stopped during this run.")
            proc.terminate()
        for t in self._threads:
            t.join(timeout=5)

    # ---- the work ----------------------------------------------------------------------------
    def _work(self) -> None:
        while (rid := self._queue.get()) is not None and not self._closing:
            try:
                self._run(rid)
            except Exception as exc:
                log.exception("run %s", rid)
                if self.db.get_run(rid):
                    self.db.update_run(rid, status="failed", ended_at=utcnow(), message=f"{type(exc).__name__}: {exc}"[:500])

    def _run(self, rid: int) -> None:
        run = self.db.get_run(rid)
        if run is None or run["status"] != "queued":
            return
        case_id, tmp, login = run["case_id"], self._tmp(run), self._logins.pop(rid, None)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, mode=0o700)
        root = self.settings.case_dir(case_id) / "files"
        everything = self.db.files(case_id)
        files = [f for f in everything if f["kind"] == run["kind"]]
        cpus: dict[str, int] = {}
        for f in everything:
            if f["meta"].get("cpus"):
                cpus[f["host"]] = f["meta"]["cpus"]
        spec = {"kind": run["kind"], "params": run["params"], "cpus": cpus, "kinds": sorted({f["kind"] for f in everything}),
                "login": login is not None,
                "out": str(tmp / "result"),
                "files": [{"path": str(root / f["stored"]), "name": f["name"], "host": f["host"], "meta": f["meta"]} for f in files]}
        (tmp / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        started = time.monotonic()
        final: dict[str, Any] = {}
        with open(tmp / "worker.log", "wb") as err:
            with self._lock:
                if rid in self._cancelled or self._closing:
                    shutil.rmtree(tmp, ignore_errors=True)
                    return
                proc = subprocess.Popen([sys.executable, "-m", "exatk.worker", str(tmp / "spec.json")], cwd=ROOT,
                                        stdin=subprocess.PIPE if login else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, text=True)
                self._procs[rid] = proc
                self.db.update_run(rid, status="running", started_at=utcnow(), **({} if login else {"files": len(files)}))
            if login:
                try:
                    proc.stdin.write(json.dumps(login) + "\n")
                    proc.stdin.close()
                except OSError:                  # it ended before it read the login; its exit code says why
                    pass
            last = 0.0
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "ok" in msg:
                    final = msg
                elif time.monotonic() - last > 0.5:
                    last = time.monotonic()
                    self.db.update_run(rid, done=int(msg.get("done", 0)))
            code = proc.wait()
        with self._lock:
            self._procs.pop(rid, None)
            stopped = rid in self._cancelled
            self._cancelled.discard(rid)
        if stopped or self._closing or self.db.get_run(rid) is None:
            shutil.rmtree(tmp, ignore_errors=True)
            return
        if code == 0 and final.get("ok"):
            folder = self.folder(run)
            shutil.rmtree(folder, ignore_errors=True)
            (tmp / "result").rename(folder)
            findings = json.loads((folder / "findings.json").read_text(encoding="utf-8"))
            self.db.finish_run(rid, {**final["summary"], "seconds": round(time.monotonic() - started, 1)}, findings)
            self._prune(case_id, run["kind"])
        else:
            tail = (tmp / "worker.log").read_text(encoding="utf-8", errors="replace")[-4000:]
            if tail:
                log.warning("run %s (%s) failed:\n%s", rid, run["kind"], tail)
            why = final.get("error") or (
                "The analysis was killed, most likely because the server ran out of memory. Try fewer files at once."
                if code == -signal.SIGKILL else f"The analysis ended unexpectedly (exit code {code}).")
            self.db.update_run(rid, status="failed", ended_at=utcnow(), message=why)
        shutil.rmtree(tmp, ignore_errors=True)

    def _prune(self, case_id: int, kind: str) -> None:
        """Every run stays in the history; the stored results of all but the newest few are deleted."""
        old = [r for r in self.db.runs(case_id) if r["kind"] == kind and r["status"] == "ok" and not r["current"]]
        for r in old[KEEP_RESULTS:]:
            self.cache.drop(r["id"])
            shutil.rmtree(self.folder(r), ignore_errors=True)
