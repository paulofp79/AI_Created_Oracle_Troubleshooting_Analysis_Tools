"""The case report: complete, self-contained, and safe with text from files and people."""
import re
from html.parser import HTMLParser

from exatk.report import chart, file_name
from tests.test_ingest import NAME, VMSTAT, analysed

LOAD = "# Starting Time:\t12/01/2026 09:00:00\n# Collection Module:\tVmstatExaWatcher\n" + VMSTAT.split("\n", 2)[2].split("09:00:00")[0] + "\n".join(
    f"09:{m:02d}:{s:02d}  {150 if 20 <= m < 25 else 2}  0      0 900000   1000   2000    0    {90000 if 20 <= m < 25 else 0}     1     2  100  200 {95 if 20 <= m < 25 else 10}  5 {0 if 20 <= m < 25 else 85}  0  0" for m in range(40) for s in range(0, 60, 10)) + "\n"


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.links = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.links += [v for k, v in attrs if k in ("src", "href") or k.startswith("on")]


def make(api, **fields):
    case = api.case("Slow <b>commits</b>", description="line 1\nline 2 <img src=x onerror=alert(1)>", tags=["rac"], **fields)
    api.upload(case, NAME, LOAD.encode())
    analysed(api, case)
    return case


def test_the_report_holds_the_case_and_nothing_from_outside(login):
    api = login("ana")
    case = make(api, sr="3-0000000001")
    api.post(f"/api/cases/{case}/notes", {"body": "Seen at <script>alert(2)</script> 09:20"})
    found = api.get(f"/api/cases/{case}/overview").json()["findings"]
    assert found, "the sample has a busy period"
    first, *rest = found
    api.call("PATCH", f"/api/cases/{case}/findings/{first['id']}", json={"mark": "cause"})
    for f in rest:
        api.call("PATCH", f"/api/cases/{case}/findings/{f['id']}", json={"mark": "ignore"})
    assert [f["marked_by"] for f in api.get(f"/api/cases/{case}/overview").json()["findings"] if f["mark"] == "cause"] == ["ana"]
    api.call("PATCH", f"/api/cases/{case}", json={"conclusion": "A batch job & its load"})
    r = api.get(f"/api/cases/{case}/report")
    page = Page(r.text)
    assert r.status_code == 200 and "script" not in page.tags and "img" not in page.tags and "b" in page.tags
    assert page.links == [] and "http" not in re.sub(r"<style>.*?</style>", "", r.text, flags=re.S)
    assert "sandbox" in r.headers["content-security-policy"] and "default-src 'none'" in r.headers["content-security-policy"]
    for text in ("Slow &lt;b&gt;commits", "SR 3-0000000001", "A batch job &amp; its load", "&lt;script&gt;alert(2)", first["title"], "Marked as cause", "Key metrics", "VMStat"):
        assert text in r.text, text
    assert page.tags.count("svg") >= 2
    if rest:
        assert f"{len(rest)} finding" in r.text and not [f for f in rest if f["title"] not in (first["title"],) and f">{f['title']}<" in r.text]
    assert "alert(2)" not in api.get(f"/api/cases/{case}/report", params={"notes": "false"}).text


def test_a_report_of_one_window(login):
    api = login("ana")
    case = make(api)
    ov = api.get(f"/api/cases/{case}/overview").json()
    a, b = ov["start"], ov["start"] + 5 * 60_000
    r = api.get(f"/api/cases/{case}/report", params={"start": a, "end": b, "download": 1})
    assert "This report covers 2026-12-01 09:00:00 – 09:05:00" in r.text and "outside the time shown" in r.text
    assert r.headers["content-disposition"].startswith(f'attachment; filename="case{case}-Slow-b-commits-b.html"')
    assert api.get(f"/api/cases/{case}/report", params={"start": b, "end": a}).status_code == 422
    assert api.get(f"/api/cases/{case}/report", params={"start": a}).status_code == 422
    assert [x["action"] for x in api.get("/api/audit", params={"case_id": case}).json()["entries"]][0] == "report_made"


def test_an_empty_case_has_a_report(login):
    api = login("ana")
    r = api.get(f"/api/cases/{api.case('Empty')}/report")
    assert r.status_code == 200 and "No tool found anything" in r.text


def test_charts_leave_gaps_open_and_need_values():
    svg = chart([("a", {"t": [0, 60_000, 120_000, 180_000], "v": [1, None, 3, 4]})], "ms", (0, 180_000))
    path = re.search(r'<path class="l1" d="([^"]+)"', svg)[1]
    assert path.count("M") == 2 and path.count("L") == 1
    assert chart([("a", {"t": [0], "v": [None]})], "", (0, 10)) == ""


def test_file_names_are_plain():
    assert file_name({"id": 3, "title": '../a"b\r\nc é'}) == "case3-a-b-c.html"
