"""Taking files in: recognising them, unpacking archives safely, running and restarting analyses."""
import bz2
import gzip
import io
import lzma
import tarfile
import time
import zipfile

from fastapi.testclient import TestClient

from exatk.analyzers import TOOLS
from exatk.config import Settings
from exatk.ingest.detect import MODULES, detect
from exatk.main import create_app

VMSTAT = """# Starting Time:\t12/01/2026 09:00:00
# Collection Module:\tVmstatExaWatcher
--time-- procs -----------memory---------- ---swap-- -----io---- -system-- ------cpu-----
          r  b   swpd   free   buff  cache   si   so    bi    bo   in   cs us sy id wa st
09:00:00  2  0      0 900000   1000   2000    0    0     1     2  100  200 10  5 85  0  0
09:00:10  3  0      0 900000   1000   2000    0    0     1     2  100  200 10  5 85  0  0
"""
NAME = "2026_12_01_09_00_00_VmstatExaWatcher_demodb01.dat"


def test_every_collector_of_a_bundle_is_recognised(demo):
    seen = {}
    for p in demo.rglob("*.xz"):
        kind, host, _ = detect(p.name, p)
        seen.setdefault(kind, set()).add(host)
    assert set(seen) == set(MODULES.values()) - {"ecstat"}          # written on cells
    assert all(hosts == {"demodb01"} for hosts in seen.values())
    assert set(MODULES.values()) <= set(TOOLS)


def test_renamed_and_compressed_files_are_recognised_by_content(tmp_path):
    for name, data in {"x.txt": VMSTAT.encode(), "x.xz": lzma.compress(VMSTAT.encode()), "x.bz2": bz2.compress(VMSTAT.encode()), "x.gz": gzip.compress(VMSTAT.encode())}.items():
        (tmp_path / name).write_bytes(data)
        assert detect(name, tmp_path / name)[0] == "vmstat", name
    (tmp_path / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(200))
    assert detect("photo.png", tmp_path / "photo.png")[0] == "unknown"


def analysed(api, case, **params):
    r = api.post(f"/api/cases/{case}/analyze", {"kinds": ["vmstat"], "params": params} if params else {})
    assert r.status_code in (200, 201, 202), r.text
    return api.wait(case)


def tar_of(members, **entry):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            for k, v in entry.items():
                setattr(info, k, v)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_names_in_an_archive_cannot_choose_where_they_land(login, settings):
    api = login()
    case = api.case()
    r = api.upload(case, "evil.tar.gz", tar_of({"../../../outside.dat": VMSTAT.encode(), "/etc/absolute.dat": VMSTAT.encode() + b"\n"}))
    assert r["added"] == 2
    assert [f["name"] for f in api.get(f"/api/cases/{case}/files").json()["files"]] == ["etc/absolute.dat", "outside.dat"]
    home = settings.home.resolve()
    assert not list(home.parent.rglob("outside.dat")) and not list(home.rglob("absolute.dat"))
    links = io.BytesIO()
    with tarfile.open(fileobj=links, mode="w") as tf:
        info = tarfile.TarInfo("link.dat")
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tf.addfile(info)
    assert api.upload(case, "links.tar", links.getvalue())["added"] == 0


def test_an_archive_that_unpacks_too_large_is_stopped(tmp_path):
    settings = Settings(home=tmp_path / "home", workers=1, max_unpacked=1_000_000, max_members=5)
    app = create_app(settings)
    from tests.conftest import PASSWORD, Api
    from exatk.auth import hash_password
    with TestClient(app) as client:
        app.state.db.set_user("ana", hash_password(PASSWORD), "operator")
        api = Api(client, "ana")
        case = api.case()
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.dat", b"0" * 5_000_000)
        r = api.call("POST", f"/api/cases/{case}/files", params={"name": "bomb.zip"}, content=bomb.getvalue())
        assert r.status_code == 422 and "larger than the limit" in r.text
        many = tar_of({f"f{i}.dat": str(i).encode() for i in range(9)})
        r = api.call("POST", f"/api/cases/{case}/files", params={"name": "many.tar.gz"}, content=many)
        assert r.status_code == 422 and "more than 5 files" in r.text
        left = settings.case_dir(case) / "files"
        assert sum(p.stat().st_size for p in left.glob("*")) < 1_000_000


def test_the_same_file_twice_counts_once(login):
    api = login()
    case = api.case()
    assert api.upload(case, NAME, VMSTAT.encode())["added"] == 1
    again = api.upload(case, "bundle.tar.gz", tar_of({f"ExaWatcher_demodb01/Vmstat.ExaWatcher/{NAME}": VMSTAT.encode()}))
    assert (again["added"], again["duplicates"]) == (0, 1)


def test_a_whole_bundle_from_upload_to_findings(login, demo):
    api = login()
    case = api.case()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tf:
        tf.add(demo, demo.name)
    r = api.upload(case, "bundle.tar.gz", buf.getvalue())
    assert r["added"] == 40 and not r["errors"]
    ov = analysed(api, case)
    kinds = {k["kind"]: k for k in ov["kinds"]}
    assert set(MODULES.values()) - {"ecstat"} == set(kinds)
    assert all(k["latest"]["status"] == "ok" for k in kinds.values()), {k: v["latest"]["message"] for k, v in kinds.items() if v["latest"]["status"] != "ok"}
    titles = {f["title"] for f in ov["findings"]}
    assert {"Host CPU is saturated", "Memory is running out", "TCP segments are sent again", "IP addresses moved", "An RDMA port was not up"} <= titles

    run = api.get(f"/api/runs/{kinds['mpstat']['run']['id']}").json()
    busy = next(i for i, s in enumerate(run["result"]["series"]) if s["metric"] == "busy")
    s = api.get(f"/api/runs/{run['id']}/series", params={"ids": busy, "points": 50}).json()["series"][0]
    assert len(s["t"]) <= 110 and max(s["v"]) > 95                 # the peak survives the reduction
    assert api.get(f"/api/runs/{run['id']}/heat", params={"metric": "core_busy"}).json()["total"] == 16
    assert api.get(f"/api/runs/{run['id']}/series/csv", params={"ids": busy}).text.count("\n") > 700

    a, b = ov["start"] + 55 * 60_000, ov["start"] + 75 * 60_000
    changes = api.get(f"/api/cases/{case}/changes", params={"start": a, "end": b}).json()
    assert any(c["kind"] == "iostat" and c["entity"] == "sdb" for c in changes["changes"])
    probes = api.get(f"/api/runs/{kinds['rds']['run']['id']}/extra/probes").json()
    assert ["192.0.2.11", "192.0.2.22"] in probes["routes"] and len(probes["times"]) == len(probes["rows"]) == 120
    assert api.get(f"/api/runs/{kinds['rds']['run']['id']}/extra/nothing").status_code == 404

    fid = ov["findings"][0]["id"]
    assert api.call("PATCH", f"/api/cases/{case}/findings/{fid}", json={"mark": "cause"}).status_code == 200


def test_a_bad_file_does_not_stop_the_others(login):
    api = login()
    case = api.case()
    whole = lzma.compress((VMSTAT + "09:00:20  4  0      0 900000   1000   2000    0    0     1     2  100  200 10  5 85  0  0\n" * 2000).encode())
    api.upload(case, NAME, VMSTAT.encode())
    api.upload(case, "2026_12_01_10_00_00_VmstatExaWatcher_demodb01.dat.xz", whole[:-60])
    ov = analysed(api, case)
    run = api.get(f"/api/runs/{ov['kinds'][0]['run']['id']}").json()
    assert run["status"] == "ok" and any("cut short" in w for w in run["result"]["warnings"])


def test_a_clock_shift_moves_everything_and_is_kept(login):
    api = login()
    case = api.case()
    api.upload(case, NAME, VMSTAT.encode())
    before = analysed(api, case)["start"]
    assert analysed(api, case, shift_minutes=-180)["start"] == before - 180 * 60_000
    api.upload(case, "b.dat", VMSTAT.replace("09:00", "09:30").encode())       # more files: same options
    assert analysed(api, case)["start"] == before - 180 * 60_000


def test_runs_cut_off_by_a_restart_are_marked(tmp_path):
    settings = Settings(home=tmp_path / "home", workers=1)
    with TestClient(create_app(settings)) as c:
        db = c.app.state.db
        db.set_user("ana", "x", "operator")
        case = db.create_case("ana", title="t")
        rid = db.add_run(case, "vmstat", "ana", 1, {})
        db.update_run(rid, status="running")
        db.close = lambda: None                    # the server is gone without a clean stop
        c.app.state.jobs._procs.clear()
    with TestClient(create_app(settings)) as c:
        run = c.app.state.db.get_run(rid)
        assert run["status"] == "interrupted" and "stopped" in run["message"]


def test_a_run_can_be_stopped(login, demo):
    api = login()
    case = api.case()
    for p in sorted(demo.rglob("*.xz")):
        if "Mpstat" in p.name or "TopExa" in p.name or "Iostat" in p.name:
            api.upload(case, p.name, p.read_bytes())
    api.post(f"/api/cases/{case}/analyze", {})
    runs = [r for r in api.get(f"/api/cases/{case}/runs").json()["runs"] if r["status"] in ("queued", "running")]
    assert runs
    assert api.post(f"/api/runs/{runs[0]['id']}/cancel").status_code == 200
    api.wait(case)
    time.sleep(0.2)
    after = api.get(f"/api/cases/{case}/runs").json()["runs"]
    assert {r["id"]: r["status"] for r in after}[runs[0]["id"]] == "cancelled"
