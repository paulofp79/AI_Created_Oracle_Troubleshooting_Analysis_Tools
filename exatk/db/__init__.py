"""SQLite access (stdlib sqlite3, WAL).

One connection, shared by the event loop, FastAPI's threadpool and the job threads, so every use of it is
serialised: see _LockedConnection."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SCHEMA_FILE = Path(__file__).with_name("schema.sql")
ROLE_ADMIN, ROLE_OPERATOR = "admin", "operator"
ROLES = (ROLE_ADMIN, ROLE_OPERATOR)
CASE_STATUS = ("open", "waiting", "resolved")
ACTIVE = ("queued", "running")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        raw.row_factory = sqlite3.Row
        self.conn = _LockedConnection(raw)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        if str(path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
            os.chmod(self.path, 0o600)
        self.migrate()

    def migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"Database {self.path} has schema {version}, newer than this program "
                               f"({SCHEMA_VERSION}). Upgrade the program.")
        if version < SCHEMA_VERSION:
            self.conn.executescript(SCHEMA_FILE.read_text())     # idempotent: IF NOT EXISTS
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def tx(self):
        return _Tx(self.conn)

    def close(self) -> None:
        self.conn.close()

    def _one(self, sql: str, args: Any = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _all(self, sql: str, args: Any = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, args)]

    # ---- cases ----------------------------------------------------------------------------
    CASE_FIELDS = ("title", "system", "sr", "status", "tags", "description", "conclusion")

    @staticmethod
    def _case(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is not None:
            row["tags"] = json.loads(row.pop("tags_json"))
        return row

    def create_case(self, owner: str, **f: Any) -> int:
        now = utcnow()
        return self.conn.execute(
            "INSERT INTO cases(title, system, sr, status, tags_json, description, conclusion, owner, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f["title"], f.get("system", ""), f.get("sr", ""), f.get("status", "open"), json.dumps(f.get("tags", [])),
             f.get("description", ""), f.get("conclusion", ""), owner, now, now)).lastrowid

    def update_case(self, case_id: int, **f: Any) -> None:
        bad = set(f) - set(self.CASE_FIELDS)
        if bad:
            raise ValueError(f"unknown case fields {bad}")
        if "tags" in f:
            f["tags_json"] = json.dumps(f.pop("tags"))
        cols = "".join(f"{k} = ?, " for k in f)
        self.conn.execute(f"UPDATE cases SET {cols}updated_at = ? WHERE id = ?", (*f.values(), utcnow(), case_id))

    def touch_case(self, case_id: int) -> None:
        self.update_case(case_id)

    def get_case(self, case_id: int) -> dict[str, Any] | None:
        return self._case(self._one("SELECT * FROM cases WHERE id = ?", (case_id,)))

    def list_cases(self, q: str = "", status: str = "", owner: str = "", limit: int = 50,
                   offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Most recently changed first. q matches title, system, SR, tags, description, conclusion and notes."""
        where, args = ["1 = 1"], []
        if status:
            where.append("c.status = ?")
            args.append(status)
        if owner:
            where.append("c.owner = ?")
            args.append(owner)
        for word in q.split()[:8]:
            if word.startswith("#") and word[1:].isdigit():
                where.append("c.id = ?")
                args.append(int(word[1:]))
                continue
            cols = ("title", "system", "sr", "tags_json", "description", "conclusion", "owner")
            where.append("(" + " OR ".join(f"c.{c} LIKE ? ESCAPE '\\'" for c in cols)
                         + " OR EXISTS (SELECT 1 FROM notes n WHERE n.case_id = c.id AND n.body LIKE ? ESCAPE '\\'))")
            args += [_like(word)] * (len(cols) + 1)
        clause = " AND ".join(where)
        total = self.conn.execute(f"SELECT COUNT(*) FROM cases c WHERE {clause}", args).fetchone()[0]
        rows = self._all(f"""
            SELECT c.*, (SELECT COUNT(*) FROM files f WHERE f.case_id = c.id) AS files,
                   (SELECT COALESCE(SUM(size), 0) FROM files f WHERE f.case_id = c.id) AS bytes,
                   (SELECT COUNT(*) FROM notes n WHERE n.case_id = c.id) AS notes,
                   (SELECT COUNT(*) FROM runs r WHERE r.case_id = c.id AND r.status IN ('queued','running')) AS active,
                   (SELECT COUNT(*) FROM findings x JOIN runs r ON r.id = x.run_id WHERE x.case_id = c.id AND r.current = 1
                      AND x.severity = 'critical' AND COALESCE(x.mark, '') <> 'ignore') AS critical,
                   (SELECT COUNT(*) FROM findings x JOIN runs r ON r.id = x.run_id WHERE x.case_id = c.id AND r.current = 1
                      AND x.severity = 'warning' AND COALESCE(x.mark, '') <> 'ignore') AS warning
            FROM cases c WHERE {clause} ORDER BY c.updated_at DESC, c.id DESC LIMIT ? OFFSET ?""",
                         (*args, limit, offset))
        return [self._case(r) for r in rows], total

    def delete_case(self, case_id: int) -> bool:
        return self.conn.execute("DELETE FROM cases WHERE id = ?", (case_id,)).rowcount > 0

    # ---- notes ----------------------------------------------------------------------------
    def add_note(self, case_id: int, author: str, body: str, t_from: int | None = None, t_to: int | None = None,
                 page: str | None = None) -> int:
        with self.tx():
            nid = self.conn.execute(
                "INSERT INTO notes(case_id, author, body, t_from, t_to, page, created_at) VALUES (?,?,?,?,?,?,?)",
                (case_id, author, body, t_from, t_to, page, utcnow())).lastrowid
            self.touch_case(case_id)
        return nid

    def notes(self, case_id: int) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM notes WHERE case_id = ? ORDER BY id", (case_id,))

    def get_note(self, case_id: int, note_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM notes WHERE case_id = ? AND id = ?", (case_id, note_id))

    def edit_note(self, note_id: int, body: str) -> None:
        self.conn.execute("UPDATE notes SET body = ?, edited_at = ? WHERE id = ?", (body, utcnow(), note_id))

    def delete_note(self, note_id: int) -> None:
        self.conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))

    # ---- files ----------------------------------------------------------------------------
    @staticmethod
    def _file(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is not None:
            row["meta"] = json.loads(row.pop("meta_json"))
        return row

    def add_file(self, case_id: int, name: str, kind: str, size: int, sha256: str, stored: str, uploaded_by: str,
                 host: str = "", archive: str | None = None, meta: dict[str, Any] | None = None) -> int | None:
        """None when the same file is already in the case, whatever folder or archive it came from. Two files with the
        same content and other names are both kept: the name says which host it is."""
        base = name.rsplit("/", 1)[-1]
        if any(r["name"].rsplit("/", 1)[-1] == base for r in self._all("SELECT name FROM files WHERE case_id = ? AND sha256 = ?", (case_id, sha256))):
            return None
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO files(case_id, name, archive, kind, host, size, sha256, stored, meta_json, uploaded_by, "
            "uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, name, archive, kind, host, size, sha256, stored, json.dumps(meta or {}), uploaded_by, utcnow()))
        return cur.lastrowid if cur.rowcount else None

    def files(self, case_id: int, kind: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM files WHERE case_id = ?", [case_id]
        if kind:
            sql, args = sql + " AND kind = ?", args + [kind]
        return [self._file(r) for r in self._all(sql + " ORDER BY kind, host, name", args)]

    def get_file(self, case_id: int, file_id: int) -> dict[str, Any] | None:
        return self._file(self._one("SELECT * FROM files WHERE case_id = ? AND id = ?", (case_id, file_id)))

    def set_file(self, file_id: int, kind: str | None = None, host: str | None = None) -> None:
        if kind is not None:
            self.conn.execute("UPDATE files SET kind = ? WHERE id = ?", (kind, file_id))
        if host is not None:
            self.conn.execute("UPDATE files SET host = ? WHERE id = ?", (host, file_id))

    def delete_file(self, file_id: int) -> None:
        self.conn.execute("DELETE FROM files WHERE id = ?", (file_id,))

    def file_kinds(self, case_id: int) -> dict[str, dict[str, Any]]:
        return {r["kind"]: r for r in self._all(
            "SELECT kind, COUNT(*) AS files, SUM(size) AS bytes FROM files WHERE case_id = ? GROUP BY kind", (case_id,))}

    # ---- runs and findings ------------------------------------------------------------------
    @staticmethod
    def _run(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is not None:
            row["params"] = json.loads(row.pop("params_json"))
            row["summary"] = json.loads(row.pop("summary_json") or "null")
        return row

    def add_run(self, case_id: int, kind: str, created_by: str, files: int, params: dict[str, Any] | None = None,
                status: str = "queued") -> int:
        return self.conn.execute(
            "INSERT INTO runs(case_id, kind, status, params_json, files, created_by, created_at) VALUES (?,?,?,?,?,?,?)",
            (case_id, kind, status, json.dumps(params or {}, sort_keys=True), files, created_by, utcnow())).lastrowid

    RUN_FIELDS = {"status", "done", "message", "summary", "started_at", "ended_at", "files"}

    def update_run(self, run_id: int, **f: Any) -> None:
        bad = set(f) - self.RUN_FIELDS
        if bad:
            raise ValueError(f"unknown run fields {bad}")
        if "summary" in f:
            f["summary_json"] = json.dumps(f.pop("summary"))
        cols = ", ".join(f"{k} = ?" for k in f)
        self.conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*f.values(), run_id))

    def finish_run(self, run_id: int, summary: dict[str, Any], findings: list[dict[str, Any]]) -> None:
        """Store a good result and make it the one shown for its tool. Marks on the same finding carry over."""
        with self.tx():
            run = self._one("SELECT case_id, kind FROM runs WHERE id = ?", (run_id,))
            if run is None:
                return
            marks = {(m["title"], m["host"], m["entity"]): (m["mark"], m["marked_by"]) for m in self._all(
                "SELECT x.* FROM findings x JOIN runs r ON r.id = x.run_id WHERE r.case_id = ? AND r.kind = ? "
                "AND r.current = 1 AND x.mark IS NOT NULL", (run["case_id"], run["kind"]))}
            self.conn.execute("UPDATE runs SET current = 0 WHERE case_id = ? AND kind = ?", (run["case_id"], run["kind"]))
            self.conn.execute("UPDATE runs SET status = 'ok', current = 1, done = files, ended_at = ?, summary_json = ?, "
                              "message = NULL WHERE id = ?", (utcnow(), json.dumps(summary), run_id))
            rows = []
            for f in findings:
                mark, by = marks.get((f["title"], f.get("host", ""), f.get("entity", "")), (None, None))
                rows.append((run["case_id"], run_id, run["kind"], f["severity"], f["title"], f["detail"],
                             f.get("advice", ""), f.get("host", ""), f.get("entity", ""), f.get("metric", ""),
                             f.get("t_from"), f.get("t_to"), json.dumps(f.get("spans", [])), mark, by))
            self.conn.executemany(
                "INSERT INTO findings(case_id, run_id, kind, severity, title, detail, advice, host, entity, metric, "
                "t_from, t_to, spans_json, mark, marked_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.touch_case(run["case_id"])

    def runs(self, case_id: int, current: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM runs WHERE case_id = ?" + (" AND current = 1" if current else "") + " ORDER BY id DESC"
        return [self._run(r) for r in self._all(sql, (case_id,))]

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        return self._run(self._one("SELECT * FROM runs WHERE id = ?", (run_id,)))

    def active_runs(self, case_id: int | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM runs WHERE status IN ('queued','running')", []
        if case_id is not None:
            sql, args = sql + " AND case_id = ?", [case_id]
        return [self._run(r) for r in self._all(sql + " ORDER BY id", args)]

    def delete_run(self, run_id: int) -> None:
        self.conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))

    def findings(self, case_id: int, run_id: int | None = None) -> list[dict[str, Any]]:
        """Findings of the results on show (or of one run), most severe first."""
        sql = "SELECT x.* FROM findings x JOIN runs r ON r.id = x.run_id WHERE x.case_id = ? AND "
        rows = self._all(sql + ("x.run_id = ?" if run_id else "r.current = ?")
                         + " ORDER BY CASE x.severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, x.id",
                         (case_id, run_id or 1))
        for r in rows:
            r["spans"] = json.loads(r.pop("spans_json"))
        return rows

    def mark_finding(self, case_id: int, finding_id: int, mark: str | None, by: str) -> bool:
        ok = self.conn.execute("UPDATE findings SET mark = ?, marked_by = ? WHERE id = ? AND case_id = ?",
                               (mark, by if mark else None, finding_id, case_id)).rowcount > 0
        if ok:
            self.touch_case(case_id)
        return ok

    # ---- AWR repository connections (never a password) -----------------------------------------
    def save_connection(self, owner: str, name: str, dsn: str, username: str, mode: str) -> None:
        self.conn.execute(
            "INSERT INTO awr_connections(owner, name, dsn, username, mode, updated_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(owner, name) DO UPDATE SET dsn = excluded.dsn, username = excluded.username, "
            "mode = excluded.mode, updated_at = excluded.updated_at", (owner, name, dsn, username, mode, utcnow()))

    def connections(self, owner: str) -> list[dict[str, Any]]:
        return self._all("SELECT id, name, dsn, username, mode FROM awr_connections WHERE owner = ? "
                         "ORDER BY updated_at DESC LIMIT 20", (owner,))

    def delete_connection(self, owner: str, conn_id: int) -> bool:
        return self.conn.execute("DELETE FROM awr_connections WHERE owner = ? AND id = ?", (owner, conn_id)).rowcount > 0

    # ---- users ----------------------------------------------------------------------------
    def set_user(self, username: str, password_hash: str, role: str | None = None) -> bool:
        """Create or change the password (and the role, when given); returns True when the user is new.
        A new user without a role is an admin when it is the first login or is named admin, else an operator."""
        now = utcnow()
        new = self.conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is None
        if new:
            if role is None:
                first = self.conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
                role = ROLE_ADMIN if first or username == "admin" else ROLE_OPERATOR
            self.conn.execute(
                "INSERT INTO users(username, password_hash, role, created_at, updated_at) VALUES (?,?,?,?,?)",
                (username, password_hash, role or ROLE_OPERATOR, now, now))
        else:
            self.conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE username = ?",
                              (password_hash, now, username))
            if role:
                self.set_role(username, role)
        return new

    def set_role(self, username: str, role: str) -> bool:
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return self.conn.execute("UPDATE users SET role = ?, updated_at = ? WHERE username = ?",
                                 (role, utcnow(), username)).rowcount > 0

    def user_role(self, username: str) -> str | None:
        r = self.conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
        return r["role"] if r else None

    def count_admins(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]

    def user_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(
            "SELECT username, role, created_at, updated_at FROM users ORDER BY username")]

    def user_hash(self, username: str) -> str | None:
        r = self.conn.execute("SELECT password_hash FROM users WHERE username = ?", (username,)).fetchone()
        return r["password_hash"] if r else None

    def list_users(self) -> list[str]:
        return [r["username"] for r in self.conn.execute("SELECT username FROM users ORDER BY username")]

    def delete_user(self, username: str) -> bool:
        return self.conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount > 0

    # ---- audit ----------------------------------------------------------------------------
    def audit(self, actor: str, action: str, case_id: int | None = None, params: dict[str, Any] | None = None) -> None:
        self.conn.execute("INSERT INTO audit_log(ts, actor, action, case_id, params_json) VALUES (?,?,?,?,?)",
                          (utcnow(), actor, action, case_id, json.dumps(params or {}, sort_keys=True)))

    def audit_entries(self, limit: int = 100, offset: int = 0, action: str | None = None, actor: str | None = None,
                      case_id: int | None = None) -> tuple[list[dict[str, Any]], int]:
        where, args = ["1 = 1"], []
        if action:
            where.append("action = ?")
            args.append(action)
        if actor:
            where.append("actor LIKE ? ESCAPE '\\'")
            args.append(_like(actor))
        if case_id:
            where.append("case_id = ?")
            args.append(case_id)
        clause = " AND ".join(where)
        total = self.conn.execute(f"SELECT COUNT(*) FROM audit_log WHERE {clause}", args).fetchone()[0]
        rows = self._all(f"SELECT * FROM audit_log WHERE {clause} ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
        for r in rows:
            r["params"] = json.loads(r.pop("params_json") or "{}")
        return rows, total

    def audit_actions(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT action FROM audit_log ORDER BY action")]


class _Result:
    """A statement's rows, fetched in full while the connection lock was held, plus its cursor's metadata."""
    __slots__ = ("_rows", "_next", "lastrowid", "rowcount", "description")

    def __init__(self, cur: sqlite3.Cursor):
        self._rows = cur.fetchall()
        self._next = 0
        self.lastrowid = cur.lastrowid
        self.rowcount = cur.rowcount
        self.description = cur.description

    def fetchone(self) -> Any:
        if self._next >= len(self._rows):
            return None
        self._next += 1
        return self._rows[self._next - 1]

    def fetchall(self) -> list[Any]:
        rows, self._next = self._rows[self._next:], len(self._rows)
        return rows

    def __iter__(self):
        while (row := self.fetchone()) is not None:
            yield row


class _LockedConnection:
    """A sqlite3 connection that several threads can share.

    check_same_thread=False only turns off Python's check: one connection used by two threads at once still
    breaks (InterfaceError "bad parameter or other API misuse", rows read half-way, a BEGIN landing inside
    another thread's transaction). Every statement here runs and is fetched in full under one re-entrant
    lock, and a transaction (Database.tx) holds that lock from BEGIN to COMMIT, so other threads wait for it
    to finish rather than run statements inside it."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.lock = threading.RLock()

    def execute(self, sql: str, params: Any = ()) -> _Result:
        with self.lock:
            return _Result(self._conn.execute(sql, params))

    def executemany(self, sql: str, seq: Any) -> _Result:
        with self.lock:
            return _Result(self._conn.executemany(sql, seq))

    def executescript(self, script: str) -> _Result:
        with self.lock:
            return _Result(self._conn.executescript(script))

    def close(self) -> None:
        with self.lock:
            self._conn.close()

    def __getattr__(self, name: str) -> Any:     # row_factory, in_transaction, total_changes, ...
        return getattr(self._conn, name)


class _Tx:
    def __init__(self, conn: _LockedConnection):
        self.conn = conn

    def __enter__(self):
        self.conn.lock.acquire()
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.conn.lock.release()
            raise
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                try:
                    self.conn.execute("COMMIT")
                    return False
                except BaseException:
                    # Never leave the shared connection inside a transaction: every later BEGIN would fail.
                    if self.conn.in_transaction:
                        self.conn.execute("ROLLBACK")
                    raise
            self.conn.execute("ROLLBACK")
            return False
        finally:
            self.conn.lock.release()
