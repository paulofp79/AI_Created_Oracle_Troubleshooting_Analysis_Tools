"""Login, roles, CSRF, cases, notes, users, audit, and app.sh."""
import os
import re
import socket
import subprocess
import sys
import tokenize
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import PASSWORD, ROOT
from exatk.auth import AuthStore


def test_every_api_call_needs_a_login(app):
    with TestClient(app) as c:
        assert c.get("/api/health").json()["ok"] is True
        assert c.get("/api/auth/state").json()["user"] is None
        for path in ("/api/cases", "/api/cases/1", "/api/users", "/api/audit", "/api/tools", "/api/import",
                     "/api/cases/1/overview", "/api/runs/1", "/api/runs/1/series?ids=0", "/api/openapi.json"):
            assert c.get(path).status_code == 401, path
        assert c.post("/api/cases", json={"title": "x"}).status_code == 401


def test_only_static_files_are_served(app):
    """The old server published the whole folder, .git included."""
    with TestClient(app) as c:
        for path in ("/.git/config", "/app.sh", "/exatk/config.py", "/../app.sh", "/%2e%2e/app.sh", "/..%2fapp.sh",
                     "/static/index.html", "/requirements.txt"):
            assert c.get(path).status_code == 404, path


def test_changes_need_the_csrf_token(api):
    assert api.c.post("/api/cases", json={"title": "x"}).status_code == 403
    assert api.c.post("/api/cases", json={"title": "x"}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert api.post("/api/cases", {"title": "x"}).status_code == 201


def test_wrong_password_locks_out_after_five(app, login):
    login("ana")
    c = TestClient(app)
    codes = [c.post("/api/auth/login", json={"username": "ana", "password": "nope"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert c.post("/api/auth/login", json={"username": "ana", "password": PASSWORD}).status_code == 429


def test_logout_and_deleted_login_end_the_session(login, app):
    ana = login("ana")
    assert ana.get("/api/cases").status_code == 200
    app.state.db.delete_user("ana")
    assert ana.get("/api/cases").status_code == 401
    bob = login("bob")
    assert bob.post("/api/auth/logout", {}).status_code == 200
    assert bob.get("/api/cases").status_code == 401


def test_operators_cannot_manage_users(login):
    ana, root = login("ana"), login("root1")
    assert ana.get("/api/users").status_code == 403
    assert ana.post("/api/users", {"username": "eve", "password": PASSWORD, "role": "admin"}).status_code == 403
    assert root.post("/api/users", {"username": "eve", "password": PASSWORD, "role": "operator"}).status_code == 201
    assert root.post("/api/users", {"username": "eve", "password": PASSWORD}).status_code == 409
    assert root.post("/api/users", {"username": "x", "password": "short"}).status_code == 422
    assert root.call("DELETE", "/api/users/root1").status_code == 409          # not your own, not the last admin


def test_everyone_sees_a_case_but_only_owner_or_admin_deletes(login, settings):
    ana, bob, root = login("ana"), login("bob"), login("root1")
    cid = ana.case("Slow batch", system="PROD1", sr="3-123", tags=["io", "batch"])
    assert bob.get(f"/api/cases/{cid}").json()["title"] == "Slow batch"
    r = bob.call("PATCH", f"/api/cases/{cid}", json={"status": "waiting", "conclusion": "Waiting for the storage team"})
    assert r.json()["status"] == "waiting" and r.json()["can_delete"] is False
    assert bob.call("DELETE", f"/api/cases/{cid}").status_code == 403
    ana.upload(cid, "x.txt", b"hello")
    assert (settings.home / "cases" / str(cid) / "files").is_dir()
    assert root.call("DELETE", f"/api/cases/{cid}").status_code == 200
    assert not (settings.home / "cases" / str(cid)).exists()
    assert ana.get(f"/api/cases/{cid}").status_code == 404
    assert ana.case("Next") > cid                                             # numbers are not reused


@pytest.mark.parametrize("body,field", [({"title": " "}, "title"), ({"title": "x", "status": "zzz"}, "status"),
                                        ({"title": "x", "tags": "a"}, "tags"), ({"title": "x" * 300}, "title"), ({}, "title")])
def test_case_input_is_checked(api, body, field):
    r = api.post("/api/cases", body)
    assert r.status_code == 422 and field in r.json()["errors"]


def test_search_finds_title_tags_notes_and_number(api):
    a = api.case("Node eviction", system="EXA01", tags=["rac"])
    b = api.case("100% CPU")
    api.post(f"/api/cases/{b}/notes", {"body": "caused by a runaway parallel query"})
    ids = lambda q: [c["id"] for c in api.get("/api/cases", params={"q": q}).json()["cases"]]  # noqa: E731
    assert ids("eviction") == [a] and ids("rac exa01") == [a] and ids("runaway") == [b]
    assert ids("100%") == [b] and ids("%") == [b] and ids("_") == [] and ids(f"#{a}") == [a]


def test_notes_keep_author_and_window(login):
    ana, bob = login("ana"), login("bob")
    cid = ana.case()
    n = ana.post(f"/api/cases/{cid}/notes", {"body": "Spike starts here", "t_from": 1000, "t_to": 2000, "page": "iostat"}).json()["notes"][0]
    assert (n["author"], n["t_from"], n["t_to"], n["page"]) == ("ana", 1000, 2000, "iostat")
    assert bob.call("PUT", f"/api/cases/{cid}/notes/{n['id']}", json={"body": "x"}).status_code == 403
    assert bob.call("DELETE", f"/api/cases/{cid}/notes/{n['id']}").status_code == 403
    edited = ana.call("PUT", f"/api/cases/{cid}/notes/{n['id']}", json={"body": "Spike starts at 10:42"}).json()["notes"][0]
    assert edited["body"] == "Spike starts at 10:42" and edited["edited_at"]
    assert ana.post(f"/api/cases/{cid}/notes", {"body": "  "}).status_code == 422


def test_audit_records_who_did_what(login):
    ana, root = login("ana"), login("root1")
    cid = ana.case("Audited")
    ana.call("DELETE", f"/api/cases/{cid}")
    entries = root.get("/api/audit", params={"case_id": cid}).json()["entries"]
    assert [(e["actor"], e["action"]) for e in entries] == [("ana", "case_deleted"), ("ana", "case_created")]
    assert all(datetime.fromisoformat(e["ts"]).tzinfo for e in entries)


def test_pages_read_time_fields_that_exist():
    """An unknown field shows as an empty cell, not as an error: the audit log once had no times because of that."""
    columns = set(re.findall(r"^\s+(\w+)\s+TEXT", (ROOT / "exatk/db/schema.sql").read_text(), re.M))
    used = [(p.name, f) for p in sorted((ROOT / "static/js/pages").glob("*.js")) for f in re.findall(r"\bwhen\(\w+\.(\w+)\)", p.read_text())]
    assert len(used) >= 8
    assert [u for u in used if u[1] not in columns] == []


def test_changing_the_password_ends_other_sessions(login):
    one, two = login("ana"), login("ana")
    r = one.post("/api/auth/password", {"current": PASSWORD, "new": "another-long-password"})
    assert r.json()["other_sessions_ended"] == 1
    assert one.get("/api/cases").status_code == 200 and two.get("/api/cases").status_code == 401


def test_newer_database_is_refused(tmp_path):
    from exatk.db import Database
    db = Database(tmp_path / "t.db")
    db.conn.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="newer than this program"):
        Database(tmp_path / "t.db")


def test_network_address_turns_https_on(monkeypatch):
    from exatk.config import load_settings
    for k in ("EXATK_TLS", "EXATK_TLS_CERT", "EXATK_TLS_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("EXATK_HOST", "127.0.0.1")
    assert load_settings().tls is False
    monkeypatch.setenv("EXATK_HOST", "0.0.0.0")
    assert load_settings().tls and load_settings().secure_cookies
    monkeypatch.setenv("EXATK_TLS", "off")                       # behind a TLS proxy
    assert not load_settings().tls and load_settings().secure_cookies


# ---- how long a login lasts ----------------------------------------------------------------------
HOUR = 3600


def seconds_of(cookie: str) -> int:
    return int(re.search(r"max-age=(\d+)", cookie, re.I)[1])


def test_the_browser_keeps_the_login_as_long_as_the_server_does(login, app):
    api = login("ana")
    cookies = api.post("/api/auth/login", {"username": "ana", "password": PASSWORD}).headers.get_list("set-cookie")
    assert sorted(c.split("=")[0] for c in cookies) == ["exatk_auth", "exatk_csrf"]
    assert {seconds_of(c) for c in cookies} == {24 * HOUR}


def test_work_keeps_a_login_open_and_a_break_or_a_day_ends_it():
    now = [0.0]
    store = AuthStore(clock=lambda: now[0])
    busy, _ = store.create("ana")
    for hour in range(0, 24, 5):
        now[0] = hour * HOUR
        assert store.get(busy), f"still working after {hour} h"
    now[0] = 24 * HOUR + 1
    assert store.get(busy) is None
    idle, _ = store.create("ana")
    now[0] += 8 * HOUR + 1
    assert store.get(idle) is None


# ---- app.sh ----------------------------------------------------------------------------------------
def tools(folder: Path, *without: str) -> str:
    """A PATH with the usual commands, except some."""
    folder.mkdir()
    for d in ("/usr/local/bin", "/usr/bin", "/bin"):
        for f in Path(d).glob("*"):
            if f.name not in without and not (folder / f.name).exists():
                (folder / f.name).symlink_to(f)
    return str(folder)


def app_sh(script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, timeout=50, env={**os.environ, **env}, input=PASSWORD + "\n")


def test_the_server_starts_and_stops_without_the_setsid_command(tmp_path):
    """macOS has no setsid."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {"PATH": tools(tmp_path / "bin", "setsid"), "EXATK_HOME": str(tmp_path / "home"), "EXATK_PORT": str(port), "EXATK_HOST": "127.0.0.1", "EXATK_PYTHON": sys.executable}
    assert app_sh(ROOT / "app.sh", "set-password", **env).returncode == 0
    try:
        r = app_sh(ROOT / "app.sh", "start", **env)
        assert r.returncode == 0 and "Started" in r.stdout, r.stdout + r.stderr
        pid = int((tmp_path / "home" / "app.pid").read_text())
        assert os.getsid(pid) == pid != os.getsid(0), "closing the terminal must not end the server"
        assert "Health: OK" in app_sh(ROOT / "app.sh", "status", **env).stdout
    finally:
        assert "Stopped" in app_sh(ROOT / "app.sh", "stop", **env).stdout
    assert app_sh(ROOT / "app.sh", "status", **env).returncode == 3


def test_install_does_not_use_an_old_python_environment(tmp_path):
    """The .venv of the tools before 1.0 can have a Python that is too old. It is the user's: say so, and leave it alone."""
    (tmp_path / "app.sh").write_text((ROOT / "app.sh").read_text())
    old = tmp_path / ".venv" / "bin" / "python"
    old.parent.mkdir(parents=True)
    old.write_text('#!/bin/sh\n[ "$1" = -V ] && { echo "Python 3.9.18"; exit 0; }\n[ "$1" = -c ] && exit 1\necho used >> "$0.log"\n')
    old.chmod(0o755)
    r = app_sh(tmp_path / "app.sh", "install", EXATK_BASE_PYTHON=sys.executable)
    assert r.returncode == 1 and "Python 3.9.18" in r.stderr and "mv " in r.stderr, r.stdout + r.stderr
    assert old.exists() and not Path(f"{old}.log").exists()


# ---- the oldest Python ----------------------------------------------------------------------------
@pytest.mark.skipif(sys.version_info < (3, 12), reason="Python 3.11 refuses such code itself")
def test_the_code_runs_on_python_3_11():
    """Since 3.12 an f-string may use its own quote or a backslash inside {}. 3.11 cannot even load such a file."""
    bad = []
    for path in [p for d in ("exatk", "tools", "tests") for p in sorted((ROOT / d).rglob("*.py"))]:
        quotes = []                                          # of the f-strings around the current token
        with open(path, "rb") as f:
            for t in tokenize.tokenize(f.readline):
                quote = t.string.lstrip("rRbBfFuU")
                if t.type in (tokenize.FSTRING_START, tokenize.STRING) and quotes:
                    if any(len(q) == 1 and q == quote[0] for q in quotes) or (t.type == tokenize.STRING and "\\" in t.string):
                        bad.append(f"{path.relative_to(ROOT)}:{t.start[0]}")
                if t.type == tokenize.FSTRING_START:
                    quotes.append(quote)
                elif t.type == tokenize.FSTRING_END:
                    quotes.pop()
    assert bad == []
