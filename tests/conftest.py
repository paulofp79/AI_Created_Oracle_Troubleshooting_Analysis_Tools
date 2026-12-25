import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from exatk.auth import hash_password  # noqa: E402
from exatk.config import Settings  # noqa: E402
from exatk.main import create_app  # noqa: E402

PASSWORD = "a-long-test-password"


class Api:
    """A logged-in browser: sends the CSRF token the way the page does."""

    def __init__(self, client: TestClient, user: str):
        self.c = client
        r = client.post("/api/auth/login", json={"username": user, "password": PASSWORD})
        assert r.status_code == 200, r.text
        self.user, self.h = user, {"X-CSRF-Token": r.json()["csrf"]}

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def call(self, method, url, **kw):
        return self.c.request(method, url, headers={**self.h, **kw.pop("headers", {})}, **kw)

    def post(self, url, json=None, **kw):
        return self.call("POST", url, json=json, **kw) if "content" not in kw else self.call("POST", url, **kw)

    def upload(self, case_id, name, content):
        r = self.call("POST", f"/api/cases/{case_id}/files", params={"name": name}, content=content)
        assert r.status_code == 201, r.text
        return r.json()

    def case(self, title="Test case", **kw):
        r = self.post("/api/cases", {"title": title, **kw})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def wait(self, case_id, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            if not self.get(f"/api/cases/{case_id}/progress").json()["active"]:
                return self.get(f"/api/cases/{case_id}/overview").json()
            time.sleep(0.1)
        raise AssertionError("the analyses did not finish")


@pytest.fixture
def settings(tmp_path):
    return Settings(home=tmp_path / "home", workers=2)


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def login(app):
    """login('ana') -> Api. The first user, 'root1', is the admin."""
    clients = []
    with TestClient(app) as first:
        db = app.state.db
        db.set_user("root1", hash_password(PASSWORD), "admin")

        def make(user="ana", role="operator"):
            if db.user_role(user) is None:
                db.set_user(user, hash_password(PASSWORD), role)
            client = TestClient(app) if clients else first
            clients.append(client)
            return Api(client, user)
        yield make


@pytest.fixture
def api(login):
    return login("ana")


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    """The synthetic capture of tools/make_sample.py."""
    from datetime import datetime

    from tools.make_sample import Sample
    return Sample(tmp_path_factory.mktemp("demo"), datetime(2026, 12, 1, 9, 0), 120).exawatcher()


@pytest.fixture(scope="session")
def demo_logs(tmp_path_factory):
    """The logs and cell files of the same synthetic incident."""
    from datetime import datetime

    from tools.make_sample import Sample
    return Sample(tmp_path_factory.mktemp("logs"), datetime(2026, 12, 1, 9, 0), 120).logs()


@pytest.fixture
def analyse(tmp_path):
    """analyse('vmstat', {'a.dat': text}, cpus={'h': 8}, option=1) -> Result"""
    from exatk.analyzers import tool
    from exatk.analyzers.base import Context, SourceFile
    from exatk.ingest.detect import detect

    def run(kind, files, cpus=None, kinds=(), **params):
        sources = []
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
            sources.append(SourceFile(path, name, detect(name, path)[1]))
        return tool(kind).run(sources, Context(params=params, cpus=cpus or {}, kinds=set(kinds) or {kind}))
    return run
