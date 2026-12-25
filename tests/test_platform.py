"""Login, roles, CSRF, cases, notes, users and audit."""
import pytest
from fastapi.testclient import TestClient

from conftest import PASSWORD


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
