// The case at a glance: every finding of every tool on one timeline, what changed most, and the notes.
import { get, patch } from "../api.js";
import { card, chips, clock, empty, errorBox, fail, fill, h, kpis, lasted, num, plainTable, sev, span, withUnit } from "../ui.js";
import { lineChart } from "../charts.js";
import { noteView } from "./case.js";

const overlaps = (f, w) => !w || f.t_from === null || f.spans.some(([a, b]) => a <= w[1] && b >= w[0]) || (f.t_from <= w[1] && f.t_to >= w[0] && !f.spans.length);

export function findingView(ctx, f, { tool = true, after } = {}) {
  const mark = async (m) => { try { await patch(`/api/cases/${ctx.id}/findings/${f.id}`, { mark: f.mark === m ? null : m }); await ctx.refresh(); after?.(); } catch (e) { fail(e); } };
  const pad = Math.max((f.t_to - f.t_from) * 0.2, 120e3);
  return h("div", { class: `finding ${f.mark === "ignore" ? "ignored" : f.mark === "cause" ? "cause" : ""}` }, h("div", null, sev(f.severity)),
    h("div", { class: "body" }, h("div", null, h("span", { class: "ttl" }, f.title), f.mark === "cause" ? h("span", { class: "tag", style: { marginLeft: "8px" } }, `cause, marked by ${f.marked_by}`) : null),
      h("div", { class: "meta" }, [tool ? h("a", { href: ctx.href(f.kind) }, ctx.tool(f.kind).title) : null, f.host || null, f.entity || null, f.t_from !== null ? h("button", { type: "button", class: "linkbtn", title: "Show this period in every chart", onclick: () => ctx.setWin([f.t_from - pad, f.t_to + pad]) }, span(f.t_from, f.t_to)) : null]
        .filter(Boolean).flatMap((x, i) => (i ? [" · ", x] : [x]))),
      h("div", { class: "detail" }, f.detail), f.advice ? h("div", { class: "advice" }, f.advice) : null),
    h("div", { class: "act" }, h("button", { type: "button", class: "small", "aria-pressed": String(f.mark === "cause"), onclick: () => mark("cause") }, f.mark === "cause" ? "Not the cause" : "Mark as cause"),
      h("button", { type: "button", class: "small ghost", "aria-pressed": String(f.mark === "ignore"), onclick: () => mark("ignore") }, f.mark === "ignore" ? "Restore" : "Ignore")));
}

// a log can hold problems from long before or after the capture: they are listed apart, and not counted
const apart = (f, ov) => f.t_from !== null && ov.start !== null && !overlaps(f, [ov.start, ov.end]);

const RANK = { critical: 0, warning: 1, info: 2 };
export const bySeverity = (a, b) => (a.mark === "cause" ? -1 : 0) - (b.mark === "cause" ? -1 : 0) || (a.mark === "ignore") - (b.mark === "ignore") || RANK[a.severity] - RANK[b.severity] || (a.t_from ?? 9e15) - (b.t_from ?? 9e15);

const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080].map((m) => m * 60e3);
function timeline(ctx, notes) {
  const { ov } = ctx, [a, b] = [ov.start, ov.end], w = Math.max(b - a, 1), pct = (t) => `${Math.min(Math.max((100 * (t - a)) / w, 0), 100)}%`;
  const box = h("div", { class: "lanes" }), lanes = [];
  const lane = (label, items) => { const track = h("div", { class: "track" }, items); lanes.push(track); return h("div", { class: "lane" }, label, track); };
  for (const k of ov.kinds) {
    const list = ov.findings.filter((f) => f.kind === k.kind && f.mark !== "ignore" && f.spans.length && !apart(f, ov));
    if (!list.length) continue;
    list.sort((x, y) => RANK[y.severity] - RANK[x.severity]);
    box.append(lane(h("a", { href: ctx.href(k.kind) }, ctx.tool(k.kind).title), list.flatMap((f) => f.spans.filter(([s, e]) => e >= a && s <= b).map(([s, e]) =>
      h("i", { class: f.severity, style: { left: pct(s), width: `calc(${pct(e)} - ${pct(s)})` }, title: `${f.title}\n${span(s, e)}` })))));
  }
  const dated = notes.filter((n) => n.t_from);
  if (dated.length) box.append(lane(h("span", null, "Notes"), dated.map((n) => h("i", { class: "note", style: { left: pct(n.t_from) }, title: `${n.author}: ${n.body.slice(0, 200)}` }))));
  if (!lanes.length) return empty("No finding has a time.");
  const step = STEPS.find((s) => w / s <= 10) || STEPS[STEPS.length - 1], ticks = [];
  for (let t = Math.ceil(a / step) * step; t <= b; t += step) ticks.push(h("span", { style: { left: pct(t) } }, step >= 1440 * 60e3 || (w > 86400e3 && t % 86400e3 === 0) ? clock(t, "date").slice(5) : clock(t, "min")));
  box.append(h("div", { class: "ticks" }, ticks));
  const shade = h("div", { class: "shade", hidden: true });
  box.append(shade);
  const place = () => { const t = lanes[0], left = t.offsetLeft, width = t.offsetWidth; shade.hidden = !ctx.win; if (ctx.win) { const [x, y] = ctx.win.map((v) => left + (width * Math.min(Math.max(v - a, 0), w)) / w); shade.style.left = `${x}px`; shade.style.width = `${Math.max(y - x, 2)}px`; } };
  new ResizeObserver(place).observe(box);
  ctx.onWin(place);
  // drag to choose a window
  box.addEventListener("mousedown", (e) => {
    const t = e.target.closest(".track");
    if (!t || e.button) return;
    e.preventDefault();
    const r = t.getBoundingClientRect(), x0 = e.clientX, clamp = (x) => Math.min(Math.max(x, r.left), r.right), brush = h("div", { class: "brush" }), top = box.getBoundingClientRect();
    const mark = e.target.tagName === "I" ? e.target : null;
    let moved = false;
    const move = (m) => { const x = clamp(m.clientX); if (Math.abs(x - x0) > 4) { if (!moved) box.append(brush); moved = true; } Object.assign(brush.style, { left: `${Math.min(x, x0) - top.left}px`, width: `${Math.abs(x - x0)}px`, top: 0, bottom: "20px" }); };
    const up = (m) => {
      window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); brush.remove();
      const ms = (x) => a + (w * (x - r.left)) / r.width;
      if (moved) ctx.setWin([Math.min(x0, clamp(m.clientX)), Math.max(x0, clamp(m.clientX))].map(ms));
      else if (mark) { const l = parseFloat(mark.style.left) / 100, width = mark.getBoundingClientRect().width / r.width; const [s, f] = [a + l * w, a + (l + width) * w], pad = Math.max((f - s) * 0.2, 60e3); ctx.setWin([s - pad, f + pad]); }
    };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  });
  return box;
}

export function show(root, ctx) {
  let filter = "main", all = false, notes = [];
  const top = h("div"), lanes = h("div"), list = h("div"), side = h("div"), changed = h("div"), charts = h("div");
  fill(root, top, lanes, h("div", { class: "two" }, h("div", null, changed, list), side), charts);

  function drawTop() {
    const { ov, info } = ctx, act = ov.findings.filter((f) => f.mark !== "ignore" && !apart(f, ov)), n = (s) => act.filter((f) => f.severity === s).length;
    const failed = ov.kinds.filter((k) => k.latest?.status === "failed"), cause = ov.findings.filter((f) => f.mark === "cause");
    const hosts = [...new Set(ov.kinds.flatMap((k) => k.run?.summary?.hosts || []))];
    if (!ov.kinds.length) {
      fill(top, h("div", { class: "drop" }, h("p", null, h("b", null, "This case has no files yet.")), h("p", null, "Add an ExaWatcher bundle, a log or any file the tools read. Each file is recognised and analysed for you."), h("a", { href: ctx.href("files") }, h("button", { type: "button", class: "primary" }, "Add files")), h("p", null, h("a", { href: ctx.href("repo") }, "Or read an AWR repository"))));
      return false;
    }
    fill(top, ov.unknown ? h("div", { class: "notice" }, `${num(ov.unknown)} file${ov.unknown > 1 ? "s were" : " was"} not recognised. `, h("a", { href: ctx.href("files") }, "Choose the tool for them on the Files tab"), ".") : null,
      ov.apart.map((x) => h("div", { class: "notice" }, h("a", { href: ctx.href(x.kind) }, ctx.tool(x.kind).title), ` covers ${span(x.start, x.end)}, which is outside the capture. If the clocks differ, set 'Clock shift' under Options of that tool.`)),
      failed.length ? h("div", { class: "notice" }, "These analyses failed: ", failed.flatMap((k, i) => [i ? "; " : "", h("a", { href: ctx.href(k.kind) }, ctx.tool(k.kind).title), ` (${k.latest.message})`])) : null,
      info.conclusion || cause.length ? card("Conclusion", null, [info.conclusion ? h("div", { style: { whiteSpace: "pre-wrap" } }, info.conclusion) : null, cause.length ? h("div", { class: "muted" }, "Marked as cause: ", cause.map((f) => f.title).join("; ")) : null]) : null,
      kpis([{ label: "Critical findings", value: num(n("critical")), tone: n("critical") ? "critical" : "ok" }, { label: "Warnings", value: num(n("warning")), tone: n("warning") ? "warning" : "ok" },
        { label: "Capture", value: ov.start !== null ? lasted(ov.end - ov.start) : "–", detail: ov.start !== null ? span(ov.start, ov.end) : "" },
        { label: "Hosts", value: num(hosts.length), detail: hosts.slice(0, 4).join(", ") + (hosts.length > 4 ? "…" : "") },
        { label: "Files", value: num(ov.kinds.reduce((s, k) => s + k.files, 0)), detail: `${ov.kinds.length} tool${ov.kinds.length > 1 ? "s" : ""}` }]));
    return true;
  }

  function drawLanes() {
    const { ov } = ctx;
    if (ov.start === null) { fill(lanes); return; }
    fill(lanes, card("Timeline", "When each tool saw a problem. Drag to choose a time window for the whole case; click a mark to zoom to it.", timeline(ctx, notes),
      ov.busiest ? h("button", { type: "button", class: "small", onclick: () => ctx.setWin(ov.busiest) }, "Busiest period") : null));
  }

  function drawFindings() {
    const { ov } = ctx;
    if (!ov.findings.length) { fill(list, ov.kinds.length ? card("Findings", null, empty(ov.active.length ? "The analyses are still running." : "The tools found nothing past their limits.")) : null); return; }
    const near = ov.findings.filter((f) => !apart(f, ov)), far = ov.findings.filter((f) => apart(f, ov) && f.severity !== "info");
    const inWin = near.filter((f) => overlaps(f, ctx.win)), main = inWin.filter((f) => f.severity !== "info" && f.mark !== "ignore");
    const chosen = (filter === "main" ? main : filter === "far" ? far : inWin).sort(bySeverity), max = all ? chosen.length : 12;
    fill(list, card("Findings", ctx.win ? `in the time window; ${num(near.length - inWin.length)} more outside it` : null,
      [chosen.length ? chosen.slice(0, max).map((f) => findingView(ctx, f, { after: () => { drawTop(); drawLanes(); drawFindings(); } })) : empty("Nothing in this selection."),
        chosen.length > max ? h("button", { type: "button", onclick: () => { all = true; drawFindings(); } }, `Show all ${num(chosen.length)}`) : null],
      chips([["main", `Problems ${num(main.length)}`], ["all", `Everything ${num(inWin.length)}`], ...(far.length ? [["far", `Not in the capture ${num(far.length)}`]] : [])], filter, (v) => { filter = v; drawFindings(); })));
  }

  async function drawNotes() {
    try { notes = (await get(`/api/cases/${ctx.id}/notes`)).notes; } catch (e) { fill(side, errorBox(e)); return; }
    const { info } = ctx;
    fill(side, info.description ? card("Description", null, h("div", { style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }, info.description)) : null,
      card("Notes", notes.length ? num(notes.length) : null, notes.length ? notes.map((n) => noteView(ctx, n, drawNotes)) : h("p", { class: "muted" }, "Write down what you see and what you tried. Everyone on the team sees the notes of every case."),
        h("button", { type: "button", class: "small primary", onclick: () => ctx.note() }, "Add note")));
    drawLanes();
  }

  let seq = 0;
  async function drawChanged() {
    const win = ctx.win || ctx.ov.busiest;
    if (!win || !ctx.ov.kinds.some((k) => k.run)) { fill(changed); return; }
    const mine = (seq += 1);
    let r;
    try { r = await get(`/api/cases/${ctx.id}/changes`, { start: win[0], end: win[1], limit: 60 }); } catch (e) { fill(changed, errorBox(e)); return; }
    if (mine !== seq) return;
    const plot = h("div", { class: "chart h260", hidden: true });
    const hosts = new Set(ctx.ov.kinds.flatMap((k) => k.run?.summary?.hosts || [])), where = (c) => [hosts.size > 1 || !c.entity ? c.host : "", c.entity].filter(Boolean).join(" · ");
    const table = (rows) => plainTable([{ label: "Metric" }, { label: "Where" }, { label: "Change", type: "num" }, { label: "Otherwise", type: "num" }, { label: "In window", type: "num" }, { label: "Peak", type: "num" }],
      rows.map((c) => Object.assign([h("span", null, c.label, h("span", { class: "muted small" }, ` ${ctx.tool(c.kind).title}`)), where(c) + (c.similar ? ` (+${c.similar} similar)` : ""),
        c.outside > 0 && c.inside / c.outside >= 1.05 ? `× ${num(c.inside / c.outside, 3)}` : c.outside > 0 ? `${num(100 * (c.inside / c.outside - 1), 3)}%` : "new", withUnit(c.outside, c.unit), withUnit(c.inside, c.unit), withUnit(c.peak, c.unit)], { c })),
      { onRow: async ({ c }) => {
        try {
          const s = (await get(`/api/runs/${c.run}/series`, { ids: c.id, points: 1500 })).series[0];
          plot.hidden = false;
          lineChart(plot, [{ name: `${c.label} · ${[c.host, c.entity].filter(Boolean).join(" · ")}`, unit: c.unit, slot: 0, ...s }], { bands: [[...win, "warning"]], range: [ctx.ov.start, ctx.ov.end], onSelect: (x, y) => ctx.setWin([x, y]), onReset: () => ctx.setWin(null) });
        } catch (e) { fail(e); }
      } });
    let more = false;
    const body = h("div", { class: "changed" }), draw = () => fill(body, table(more ? r.changes : r.changes.slice(0, 10)), r.changes.length > 10 && !more ? h("button", { type: "button", class: "small", style: { marginTop: "8px" }, onclick: () => { more = true; draw(); } }, `Show ${num(r.changes.length)}`) : null);
    draw();
    fill(changed, card("What changed most", `${span(...win)} compared with the rest of the capture${ctx.win ? "" : " (the busiest period; choose another on the timeline)"}. Click a row to see it.`,
      r.changes.length ? [plot, body] : empty("No metric moved noticeably in this window.")));
  }

  // One small chart per headline metric, all on the same clock.
  async function drawCharts() {
    const { headline } = ctx.ov;
    if (!headline.length) { fill(charts); return; }
    const groups = new Map();
    for (const s of headline) { const key = `${s.kind}|${s.metric}`; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(s); }
    const cards = [...groups.values()].map((g) => ({ g, el: h("div", { class: "chart", style: { height: "190px" } }) }));
    fill(charts, h("h1", { style: { margin: "18px 0 10px" } }, "Key metrics"), h("div", { class: "small-multiples" }, cards.map(({ g, el }) => card(g[0].label, `${ctx.tool(g[0].kind).title}${g.length > 8 ? `, 8 highest of ${g.length}` : ""}`, el, h("a", { class: "small", href: ctx.href(g[0].kind) }, "Open")))));
    const load = ({ g, el }) => async () => {
      try {
        const top = [...g].sort((x, y) => y.max - x.max).slice(0, 8), r = await get(`/api/runs/${g[0].run}/series`, { ids: top.map((s) => s.id).join(), points: 700, ...ctx.params() });
        const lines = r.series.map((s, i) => ({ ...s, name: [top[i].host, top[i].entity].filter(Boolean).join(" · ") || top[i].label, unit: top[i].unit, slot: i })).filter((s) => s.t.length);
        if (!lines.length) { el._chart?.clear(); return; }
        const kind = g[0].kind, metric = g[0].metric;
        lineChart(el, lines, { range: ctx.win || [ctx.ov.start, ctx.ov.end], bands: ctx.ov.findings.filter((f) => f.kind === kind && f.metric === metric && f.mark !== "ignore").flatMap((f) => f.spans.map((s) => [...s, f.severity])), onSelect: (x, y) => ctx.setWin([x, y]), onReset: () => ctx.setWin(null) });
      } catch (e) { fail(e); }
    };
    for (const c of cards) lazy(c.el, load(c), ctx);
  }

  ctx.onNote = drawNotes;
  ctx.onWin(() => { drawFindings(); drawChanged(); });
  const draw = () => { if (drawTop()) { drawLanes(); drawFindings(); drawChanged(); drawCharts(); } drawNotes(); };
  draw();
  return { updated: draw };
}

// Load when the element first comes near the screen, and again when the window changes (now if on screen, else on the next visit).
export function lazy(el, load, ctx) {
  let seen = false, stale = true;
  const go = () => { if (seen && stale) { stale = false; load(); } };
  const io = new IntersectionObserver((list) => { for (const e of list) { seen = e.isIntersecting; if (seen) go(); if (!el.isConnected) io.disconnect(); } }, { rootMargin: "300px" });
  io.observe(el);
  ctx.onWin(() => { if (!el.isConnected) return; stale = true; go(); });
  return { reload: () => { stale = true; go(); } };
}
