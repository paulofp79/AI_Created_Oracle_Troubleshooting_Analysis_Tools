"""The report of a case: one HTML file without scripts or links to other files. It can be mailed, opened anywhere and
printed to PDF. Everything that comes from files or people is escaped."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __version__
from .analyzers import TOOLS
from .analyzers.base import clock, duration, num

# No scripts, no network, and no access to the toolkit, even when it is opened from the server.
POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox; frame-ancestors 'none'"
STYLE = Path(__file__).resolve().parent / "report.css"
RANK = {"critical": 0, "warning": 1, "info": 2}
WORD = {"critical": "◆ Critical", "warning": "▲ Warning", "info": "Info"}
STATUS = {"open": "Open", "waiting": "Waiting", "resolved": "Resolved"}
MAX_LINES, MAX_BLOCKS, MAX_KEY, MINUTE = 6, 12, 12, 60_000
Run = dict[str, Any]


def e(value: Any) -> str:
    return escape("" if value is None else str(value))


def size(v: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(v) < 1024 or unit == "TiB":
            return f"{v:.3g} {unit}" if unit != "B" else f"{v:.0f} B"
        v /= 1024
    return ""


def amount(v: float | None, unit: str) -> str:
    if v is None:
        return "–"
    return size(v) if unit == "bytes" else num(v) + ("%" if unit == "%" else f" {unit}" if unit else "")


def span(a: int | None, b: int | None) -> str:
    if a is None:
        return ""
    if b is None or a == b:
        return clock(a)
    return f"{clock(a)} – {clock(b)[11:] if clock(a)[:10] == clock(b)[:10] else clock(b)}"


def short(v: float, unit: str) -> str:
    """A number for an axis."""
    if unit == "bytes":
        return size(v)
    for div, letter in ((1e9, "G"), (1e6, "M"), (1e4, "k")):
        if abs(v) >= div:
            return f"{v / (1e3 if letter == 'k' else div):.3g}{letter}"
    return num(v, 3)


def _steps(top: float) -> list[float]:
    """Round axis values from 0 to at least `top`."""
    if top <= 0:
        return [0, 1]
    raw = top / 4
    p = 10 ** math.floor(math.log10(raw))
    step = next(m * p for m in (1, 2, 2.5, 5, 10) if m * p >= raw * 0.999)
    return [step * i for i in range(math.ceil(top / step * 0.999) + 1)]


def _times(a: int, b: int, n: int) -> list[tuple[int, str]]:
    minutes = (1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080, 43200)
    step = next((m for m in minutes if (b - a) / (m * MINUTE) <= n), 43200) * MINUTE
    days = b - a > 36 * 60 * MINUTE
    return [(t, clock(t)[5:10] if step >= 1440 * MINUTE else clock(t)[5:16] if days else clock(t)[11:16]) for t in range(-(-a // step) * step, b + 1, step)]


def chart(lines: Sequence[tuple[str, dict[str, Any]]], unit: str, window: tuple[int, int], bands: Sequence[Sequence[Any]] = (), title: str = "", width: int = 1000, height: int = 190) -> str:
    """An SVG line chart: [(name, {t, v})], one unit, one axis."""
    a, b = window
    values = [v for _, d in lines for t, v in zip(d["t"], d["v"]) if v is not None and a <= t <= b]
    if not values or b <= a:
        return ""
    ticks = _steps(max(values))
    if unit == "%" and max(values) <= 100 < ticks[-1]:
        ticks = [0, 25, 50, 75, 100]
    low = min(min(values), 0)
    left, right, top, bottom, high = 62, 8, 6, 20, ticks[-1]
    x = lambda t: round(left + (width - left - right) * (min(max(t, a), b) - a) / (b - a), 1)  # noqa: E731
    y = lambda v: round(top + (height - top - bottom) * (1 - (v - low) / (high - low)), 1)  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{e(title)}">']
    for s, f, sev in bands:
        if f >= a and s <= b:
            out.append(f'<rect class="{"c" if sev == "critical" else "w"}" x="{x(s)}" y="{top}" width="{max(round(x(f) - x(s), 1), 2)}" height="{height - top - bottom}"/>')
    for v in ticks:
        out.append(f'<line class="{"g" if v else "a"}" x1="{left}" x2="{width - right}" y1="{y(v)}" y2="{y(v)}"/><text x="{left - 6}" y="{y(v) + 4}" text-anchor="end">{e(short(v, unit))}</text>')
    for t, text in _times(a, b, width // 110):
        if left + 12 < x(t) < width - 16:
            out.append(f'<text x="{x(t)}" y="{height - 5}" text-anchor="middle">{text}</text>')
    for i, (_, d) in enumerate(lines):
        path, pen = [], False
        for t, v in zip(d["t"], d["v"]):
            if v is None or not a <= t <= b:
                pen = False
                continue
            path.append(f"{'L' if pen else 'M'}{x(t)} {y(v)}")
            pen = True
        if len(path) == 1:
            path.append(path[0].replace("M", "l0.1 0 M"))
        out.append(f'<path class="l{i + 1}" d="{"".join(path)}"/>')
    out.append("</svg>")
    legend = "".join(f'<span><i class="l{i + 1}"></i>{e(name)}</span>' for i, (name, _) in enumerate(lines))
    return f'<figure><figcaption>{e(title)}{f" ({e(unit)})" if unit and unit != "bytes" else ""}</figcaption>{"".join(out)}{f"<div class=legend>{legend}</div>" if len(lines) > 1 else ""}</figure>'


def _pick(series: list[dict[str, Any]], findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines that belong to the findings first, then the highest ones."""
    whole = {f["entity"] or f["host"] for f in findings} & {s["host"] for s in series if not s["entity"]}      # found on a host, not on a part of it

    def near(s: dict[str, Any]) -> int:
        both = " ".join(x for x in (s["host"], s["entity"]) if x)
        best = 3 if whole and not s["entity"] else 0
        for f in findings:
            best = max(best, 4 if (f["host"], f["entity"]) == (s["host"], s["entity"]) or f["entity"] == both else 3 if s["entity"] and (f["entity"] == s["entity"] or f["entity"].endswith(f" {s['entity']}")) else 2 if f["host"] and f["host"] == s["host"] and not f["entity"] else 0)
        return best
    rank = sorted(series, key=lambda s: (-near(s), -(s["max"] or 0)))
    sure = [s for s in rank if near(s) >= 3]
    return (sure or rank)[:MAX_LINES]


def name_of(s: dict[str, Any], many: bool) -> str:
    return " · ".join(x for x in (s["host"] if many or not s["entity"] else "", s["entity"]) if x) or s["label"]


def render(case: dict[str, Any], ov: dict[str, Any], notes: list[dict[str, Any]] | None, changes: list[dict[str, Any]], moved: Sequence[int] | None,
           data: Callable[[Run], Any], files: list[dict[str, Any]], window: tuple[int, int] | None, by: str) -> str:
    """ov is the case overview of the API; data(run) opens the stored result of a run."""
    runs = {k["kind"]: k["run"] for k in ov["kinds"] if k["run"]}
    full = (ov["start"], ov["end"]) if ov["start"] is not None else None
    shown = window or full
    stored: dict[str, Any] = {}
    for kind, run in runs.items():
        try:
            stored[kind] = data(run)
        except (FileNotFoundError, KeyError):
            continue

    def inside(f: dict[str, Any]) -> bool:
        return f["t_from"] is None or shown is None or any(s <= shown[1] and t >= shown[0] for s, t in f["spans"] or [[f["t_from"], f["t_to"]]])
    active = [f for f in ov["findings"] if f["mark"] != "ignore"]
    here = sorted((f for f in active if inside(f)), key=lambda f: (f["mark"] != "cause", RANK[f["severity"]], f["t_from"] or 0))
    main, minor = [f for f in here if f["severity"] != "info" or f["mark"] == "cause"], [f for f in here if f["severity"] == "info" and f["mark"] != "cause"]
    hosts = sorted({h for r in runs.values() for h in (r["summary"] or {}).get("hosts", [])})
    facts = (f"Case {case['id']}", STATUS.get(case["status"], case["status"]), case["system"], f"SR {case['sr']}" if case["sr"] else "", f"owner {case['owner']}")
    out = [f"<h1>{e(case['title'])}</h1><p class=muted>{e(' · '.join(x for x in facts if x))}</p>"]
    if case["tags"]:
        out.append("<p>" + "".join(f"<span class=tag>{e(t)}</span>" for t in case["tags"]) + "</p>")
    if window:
        out.append(f"<p><b>This report covers {e(span(*window))}</b> <span class=muted>of a capture from {e(span(*full)) if full else ''}.</span></p>")
    count = {s: sum(1 for f in main if f["severity"] == s) for s in ("critical", "warning")}
    tiles = [("critical" if count["critical"] else "", count["critical"], "critical findings"), ("warning" if count["warning"] else "", count["warning"], "warnings"),
             ("", duration(shown[1] - shown[0]) if shown else "–", span(*shown) if shown else "no times"), ("", len(hosts), f"host{'s' if len(hosts) != 1 else ''}: {', '.join(hosts[:4])}{'…' if len(hosts) > 4 else ''}" if hosts else "hosts")]
    out.append("<div class=kpis>" + "".join(f"<div class='{c}'><b>{e(v)}</b><span class='muted small'>{e(d)}</span></div>" for c, v, d in tiles) + "</div>")
    causes = [f for f in active if f["mark"] == "cause"]
    if case["conclusion"] or causes:
        out.append("<h2>Conclusion</h2><div class='card cause'>" + (f"<p class=text>{e(case['conclusion'])}</p>" if case["conclusion"] else "") +
                   (f"<p class='muted small'>Marked as cause: {e('; '.join(dict.fromkeys(f['title'] for f in causes)))}</p>" if causes else "") + "</div>")
    if case["description"]:
        out.append(f"<h2>Description</h2><div class='card text'>{e(case['description'])}</div>")
    if shown:
        out.append(_timeline([f for f in main if f["spans"]], shown))
    out.append(_findings(main, stored, shown, len(hosts) > 1))
    if minor:
        out.append("<h2>Also seen</h2><div class=card><table>" + "".join(f"<tr><td>{e(TOOLS[f['kind']].title)}<td>{e(f['title'])}<td>{e(f['detail'])}</tr>" for f in minor[:40]) + "</table></div>")
    if changes and moved:
        out.append(f"<h2>What changed most</h2><div class=card><p class='muted small'>{e(span(*moved))} compared with the rest of the capture.</p><table><tr><th>Metric<th>Tool<th>Where<th class=n>Otherwise<th class=n>In this time<th class=n>Peak</tr>" +
                   "".join(f"<tr><td>{e(c['label'])}<td>{e(TOOLS[c['kind']].title)}<td>{e(name_of(c, True) if c['host'] or c['entity'] else '')}<td class=n>{e(amount(c['outside'], c['unit']))}<td class=n>{e(amount(c['inside'], c['unit']))}<td class=n>{e(amount(c['peak'], c['unit']))}</tr>" for c in changes) + "</table></div>")
    if shown:
        out.append(_key_metrics(ov, stored, shown, active))
    if notes:
        out.append("<h2>Notes</h2><div class=card>" + "".join(_note(n) for n in notes) + "</div>")
    out.append(_sources(ov, stored, files))
    ignored = len(ov["findings"]) - len(active)
    outside = sum(1 for f in active if not inside(f))
    out.append(f"<footer>Written by {e(by)} on {datetime.now().astimezone():%Y-%m-%d %H:%M %Z} with Exadata Troubleshooting Toolkit {e(__version__)}. Times in charts and findings are the clock written in the files."
               + (f" {ignored} finding{'s were' if ignored > 1 else ' was'} set to ignore and left out." if ignored else "") + (f" {outside} finding{'s lie' if outside > 1 else ' lies'} outside the time shown." if outside else "") + "</footer>")
    style = STYLE.read_text(encoding="utf-8")
    return ("<!DOCTYPE html>\n<html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{e(case['title'])}</title><style>{style}</style></head><body><main>{''.join(out)}</main></body></html>\n")


def _note(n: dict[str, Any]) -> str:
    about = f" · about {e(span(n['t_from'], n['t_to']))}" if n["t_from"] else ""
    return f"<div class=note><p class='muted small'><b>{e(n['author'])}</b>, {e(n['created_at'][:16].replace('T', ' '))} UTC{about}</p><div class=text>{e(n['body'])}</div></div>"


def _timeline(findings: list[dict[str, Any]], shown: tuple[int, int]) -> str:
    if not findings:
        return ""
    a, b = shown
    pct = lambda t: round(100 * (min(max(t, a), b) - a) / max(b - a, 1), 2)  # noqa: E731
    lanes = []
    for kind in TOOLS:
        marks = [(s, t, f) for f in findings if f["kind"] == kind for s, t in f["spans"] if t >= a and s <= b]
        if marks:
            marks.sort(key=lambda m: -RANK[m[2]["severity"]])
            lanes.append(f"<div class=lane><span>{e(TOOLS[kind].title)}</span><div class=track>" + "".join(f"<i class={f['severity']} style='left:{pct(s)}%;width:{round(pct(t) - pct(s), 2)}%' title='{e(f['title'])}'></i>" for s, t, f in marks) + "</div></div>")
    axis = "".join(f"<span style='left:{pct(t)}%'>{text}</span>" for t, text in _times(a, b, 9) if 2 < pct(t) < 98)
    return f"<h2>Timeline</h2><div class=card>{''.join(lanes)}<div class='lane axis'><span></span><div class=track>{axis}</div></div></div>"


def _findings(findings: list[dict[str, Any]], stored: dict[str, Any], shown: tuple[int, int] | None, many: bool) -> str:
    if not findings:
        return "<h2>Findings</h2><div class=card>No tool found anything past its limits.</div>"
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)          # the same problem on several hosts is one block
    for f in findings:
        groups[(f["kind"], f["title"])].append(f)
    out, more = ["<h2>Findings</h2>"], []
    for n, ((kind, title), items) in enumerate(groups.items()):
        first = items[0]
        cause = any(f["mark"] == "cause" for f in items)
        where = ", ".join(dict.fromkeys(" ".join(x for x in (f["host"], f["entity"]) if x) for f in items if f["host"] or f["entity"]))
        a, b = min((f["t_from"] for f in items if f["t_from"] is not None), default=None), max((f["t_to"] for f in items if f["t_to"] is not None), default=None)
        if n >= MAX_BLOCKS:                 # the worst ones in full, the rest as a list
            more.append(f"<tr><td class='sev {first['severity']}'>{WORD[first['severity']]}<td><b>{e(title)}</b><br><span class=muted>{e(' · '.join(x for x in (TOOLS[kind].title, where[:120], span(a, b)) if x))}</span><td>{e(first['detail'][:400])}</tr>")
            continue
        block = [f"<div class='card finding{' cause' if cause else ''}'><div class=head><span class='sev {first['severity']}'>{WORD[first['severity']]}</span><h3>{e(title)}</h3>{'<span class=tag>cause</span>' if cause else ''}</div>",
                 f"<p class='muted small'>{e(' · '.join(x for x in (TOOLS[kind].title, where[:300], span(a, b)) if x))}</p>"]
        details = list(dict.fromkeys(f["detail"] for f in items))
        block.append(f"<p>{e(details[0])}</p>" if len(details) == 1 else "<ul>" + "".join(f"<li>{e((items[i]['host'] + ': ') if items[i]['host'] else '')}{e(d)}</li>" for i, d in enumerate(details[:12])) + "</ul>")
        if first["advice"]:
            block.append(f"<p class=advice>{e(first['advice'])}</p>")
        if shown and first["metric"] and kind in stored:
            data = stored[kind]
            chosen = _pick([s for s in data.meta["series"] if s["metric"] == first["metric"]], items)
            if chosen:
                bands = [[s, t, f["severity"]] for f in items for s, t in f["spans"]]
                block.append(chart([(name_of(s, many), data.points(s["id"], shown[0], shown[1], 700)) for s in chosen], chosen[0]["unit"], shown, bands, chosen[0]["label"]))
        out.append("".join(block) + "</div>")
    if more:
        out.append(f"<h2>More findings</h2><div class=card><table>{''.join(more)}</table></div>")
    return "".join(out)


def _key_metrics(ov: dict[str, Any], stored: dict[str, Any], shown: tuple[int, int], findings: list[dict[str, Any]]) -> str:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for s in ov["headline"]:
        if s["kind"] in stored:
            groups[(s["kind"], s["metric"])].append(s)
    cards = []
    for (kind, metric), series in list(groups.items()):
        top = sorted(series, key=lambda s: -(s["max"] or 0))[:MAX_LINES]
        bands = [[s, t, f["severity"]] for f in findings if f["kind"] == kind and f["metric"] == metric for s, t in f["spans"]]
        svg = chart([(name_of(s, True), stored[kind].points(s["id"], shown[0], shown[1], 400)) for s in top], top[0]["unit"], shown, bands, f"{TOOLS[kind].title}: {top[0]['label']}", 520, 170)
        if svg:
            cards.append(f"<div class=card>{svg}</div>")
        if len(cards) >= MAX_KEY:
            break
    return f"<h2>Key metrics</h2><div class=grid2>{''.join(cards)}</div>" if cards else ""


def _sources(ov: dict[str, Any], stored: dict[str, Any], files: list[dict[str, Any]]) -> str:
    rows, notes = [], []
    for k in ov["kinds"]:
        run, tool = k["run"], TOOLS[k["kind"]]
        if not run:
            continue
        mine = [f for f in files if f["kind"] == k["kind"]]
        options = ", ".join(f"{a} = {str(b)[:80]}" for a, b in run["params"].items()) if not tool.repository else f"{run['params'].get('repository', '')}, DBID {run['params'].get('dbid', '')}, {run['params'].get('start', '')} to {run['params'].get('end', '')}"
        s = run["summary"] or {}
        rows.append(f"<tr><td>{e(tool.title)}<td class=n>{len(mine) if not tool.repository else 'AWR'}<td>{e(', '.join(s.get('hosts', [])[:8]))}<td>{e(span(s.get('start'), s.get('end')))}<td>{e(options or '–')}</tr>")
        if k["kind"] in stored:
            notes += [f"<li>{e(tool.title)}: {e(w)}</li>" for w in stored[k["kind"]].meta["warnings"][:5]]
    if not rows:
        return ""
    return ("<h2>What was analysed</h2><div class=card><table><tr><th>Tool<th class=n>Files<th>Hosts<th>Covers<th>Options</tr>" + "".join(rows) + "</table></div>"
            + (f"<h2>Limits of this data</h2><div class=card><ul>{''.join(notes[:40])}</ul></div>" if notes else ""))


def file_name(case: dict[str, Any]) -> str:
    safe = "".join(c if c.isascii() and c.isalnum() else "-" for c in case["title"]).strip("-")
    while "--" in safe:
        safe = safe.replace("--", "-")
    return f"case{case['id']}-{safe[:60] or 'report'}.html"
