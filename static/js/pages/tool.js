// The page of one tool. The analyzer says which cards to show (exatk/analyzers/base.py); this file draws them.
import { get, query } from "../api.js";
import { card, empty, errorBox, fail, field, fill, h, kpis, modal, num, select, serverTable, toast, when, withUnit } from "../ui.js";
import { go } from "../app.js";
import { MAX_LINES, color, heatChart, heatKey, lineChart } from "../charts.js";
import { bySeverity, findingView, lazy } from "./overview.js";

const whereOf = (s, many) => [many ? s.host : "", s.entity].filter(Boolean).join(" · ") || s.label;

export async function show(root, ctx, kind, q) {
  const state = ctx.ov.kinds.find((k) => k.kind === kind), tool = ctx.tool(kind), runId = Number(q.get("run")) || state?.run?.id;
  const updated = () => { fill(root); show(root, ctx, kind, q); };
  // a tool that reads a database is started again on the AWR repository page, with the same values
  const again = (label, run, cls = "") => h("button", { type: "button", class: cls, onclick: tool.repository ? () => go(ctx.href("repo", { kind, run: run?.id }).slice(1)) : run?.options ? () => optionsForm(ctx, kind, run) : () => ctx.analyze([kind]).catch(fail) }, label);
  if (!runId) {
    const l = state?.latest;
    fill(root, card(tool.title, tool.summary, l && ["queued", "running"].includes(l.status) ? empty("The analysis is running. The result appears here when it is done.")
      : l ? [h("div", { class: "error", style: { margin: "0 0 10px" } }, l.message || l.status), again("Try again", l)]
        : [empty("There is no result yet."), h("div", { style: { textAlign: "center" } }, again("Analyse now", null, "primary"))]));
    return { updated };
  }
  const run = await get(`/api/runs/${runId}`), res = run.result, hosts = res.hosts;
  let host = hosts.includes(q.get("host")) ? q.get("host") : "";
  const cardsBox = h("div"), findingsBox = h("div"), redraw = new Set();
  const env = { ctx, run, res, get host() { return host; }, onHost: (fn) => redraw.add(fn), many: hosts.length > 1 };

  const drawFindings = () => {
    const list = run.findings.filter((f) => !host || !f.host || f.host === host).sort(bySeverity);
    let all = false;
    const draw = () => fill(findingsBox, list.length ? card("Findings", null, [list.slice(0, all ? undefined : 6).map((f) => findingView(ctx, f, { tool: false, after: async () => { run.findings = (await get(`/api/runs/${runId}`)).findings; drawFindings(); } })),
      list.length > 6 && !all ? h("button", { type: "button", onclick: () => { all = true; draw(); } }, `Show all ${num(list.length)}`) : null]) : null);
    draw();
  };
  fill(root,
    run.current ? null : h("div", { class: "notice" }, `This is an older result, from ${when(run.created_at)}. `, h("a", { href: ctx.href(kind) }, "Show the current one"), "."),
    state?.latest && state.latest.id !== runId && state.latest.status === "failed" ? h("div", { class: "notice" }, `The last run failed (${state.latest.message}). This is the result before it.`) : null,
    h("div", { class: "row", style: { marginBottom: "12px" } }, h("span", { class: "muted grow" }, tool.repository ? period(run) : tool.summary),
      hosts.length > 1 ? h("label", null, "Host", select([["", `All ${hosts.length}`], ...hosts], host, (v) => { host = v; drawFindings(); for (const fn of redraw) fn(); })) : null,
      again(tool.repository ? "Change and run again" : "Options", run), h("button", { type: "button", onclick: () => ctx.note({ page: kind }) }, "Add note")),
    res.warnings.length ? h("div", { class: "notice" }, h("b", null, "Read this first"), h("ul", null, res.warnings.slice(0, 8).map((w) => h("li", null, w))), res.warnings.length > 8 ? h("details", null, h("summary", null, `${res.warnings.length - 8} more`), h("ul", null, res.warnings.slice(8).map((w) => h("li", null, w)))) : null) : null,
    res.kpis.length ? kpis(res.kpis) : null, findingsBox, cardsBox);
  drawFindings();
  fill(cardsBox, res.cards.map((c) => { try { return (CARDS[c.type] || (() => null))(c, env); } catch (e) { return card(c.title, null, errorBox(e)); } }));
  if (!res.cards.length) fill(cardsBox, empty(tool.repository ? "The database holds nothing to show for this period." : "The files hold no data this tool can show."));
  return { updated };
}

/* ---------- tools that read an AWR database ---------- */
// A click on a SQL_ID in a result reads that SQL for the same database and period.
async function drill(ctx, run, sql_id) {
  const { dbid, start, end, context } = run.params;
  try { await ctx.startAwr("awrsql", { dbid, start, end, context, sql_id }); }
  catch (e) { if (e.status === 409) { toast("Connect to the AWR repository again to read this SQL."); go(ctx.href("repo", { run: run.id, kind: "awrsql", sql_id }).slice(1)); } else fail(e); }
}

const period = (run) => `${run.params.repository || ""} · DBID ${run.params.dbid} · ${run.params.start} to ${run.params.end}`;

function optionsForm(ctx, kind, run) {
  const inputs = run.options.map((o) => [o, o.type === "textarea" ? h("textarea", { rows: 4, value: run.params[o.key] ?? "" })
    : o.type === "select" ? select(o.values, run.params[o.key] ?? "", null) : h("input", { type: o.type === "number" ? "number" : "text", step: "any", value: run.params[o.key] ?? "" })]);
  modal(`${ctx.tool(kind).title}: options`, [h("p", { class: "fine" }, "The analysis runs again with these options. They are kept for this case."), inputs.map(([o, el]) => field(o.label, el, o.help))],
    (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Run analysis")],
    { onsubmit: async (close) => { await ctx.analyze([kind], Object.fromEntries(inputs.map(([o, el]) => [o.key, el.value.trim()]))); close(); } });
}

const CARDS = { chart: chartCard, heat: heatCard, table: tableCard, bars: barsCard, text: textCard };
export const registerCard = (type, fn) => { CARDS[type] = fn; };

/* chart: {metrics, pick?: "entity" | "host", stack?, refs?: [{v, label, metric?, host?}], top?, zero?}
   Default: one metric (chosen from the list), one line per entity. pick "entity": one entity, one line per metric.
   pick "host": one metric of one host, one line per entity. Hosts have their own clocks, so only lines of one host can be stacked. */
function chartCard(c, env) {
  const { ctx, run, res } = env, el = h("div", { class: `chart ${c.height || "h320"}` }), legend = h("div", { class: "legend" }), tools = h("span", { class: "row", style: { gap: "6px" } });
  const metrics = c.metrics.filter((m) => res.series.some((s) => s.metric === m));
  if (!metrics.length) return null;
  const byEntity = c.pick === "entity", byHost = c.pick === "host", used = [...new Set(res.series.filter((s) => metrics.includes(s.metric)).map((s) => s.host))];
  let one = used[0];
  const of = (m) => res.series.filter((s) => s.metric === m && (byHost ? s.host === (env.host || one) : !env.host || s.host === env.host));
  const labelOf = (m) => res.series.find((s) => s.metric === m).label, slots = new Map();
  // a line keeps its colour while it is shown, whatever else is added or removed
  const slot = (id, used) => { if (!slots.has(id)) { let i = 0; while (used.has(i) && i < MAX_LINES) i += 1; slots.set(id, i); } used.add(slots.get(id)); return slots.get(id); };
  let metric = metrics[0], entity = null, shown = [], hidden = new Set(), lz = null, seq = 0;

  const key = (s) => `${s.host}|${s.entity}`, many = env.many && !byHost;
  function pickShown() {
    hidden = new Set(); slots.clear();
    if (byEntity) {
      const all = metrics.flatMap(of), keys = [...new Set(all.map(key))];
      if (!keys.includes(entity)) entity = c.entity !== undefined ? keys.find((k) => k.endsWith(`|${c.entity}`)) ?? keys[0] : [...of(metric)].sort((a, b) => b.max - a.max).map(key)[0] ?? keys[0];
      shown = all.filter((s) => key(s) === entity).slice(0, MAX_LINES);
    } else shown = [...of(metric)].sort((a, b) => b.max - a.max).slice(0, Math.min(c.top || 6, MAX_LINES));
  }
  function drawTools() {
    const pool = byEntity ? [] : of(metric);
    const entities = byEntity ? [...new Map(metrics.flatMap(of).map((s) => [key(s), s])).values()] : [];
    fill(tools,
      !byEntity && metrics.length > 1 ? select(metrics.map((m) => [m, labelOf(m)]), metric, (m) => { metric = m; pickShown(); drawTools(); lz.reload(); }, { "aria-label": "Metric" }) : null,
      byHost && used.length > 1 && !env.host ? select(used, one, (v) => { one = v; pickShown(); drawTools(); lz.reload(); }, { "aria-label": "Host" }) : null,
      entities.length > 1 ? select(entities.map((s) => [key(s), whereOf(s, many)]), entity, (v) => { entity = v; pickShown(); lz.reload(); }, { "aria-label": "Shown for" }) : null,
      pool.length > shown.length && shown.length < MAX_LINES ? select([["", "Add a line…"], ...pool.filter((s) => !shown.includes(s)).sort((a, b) => whereOf(a, many).localeCompare(whereOf(b, many), undefined, { numeric: true })).map((s) => [s.id, `${whereOf(s, many)} (max ${withUnit(s.max, s.unit)})`])], "", (v) => { if (v) { shown.push(res.series[Number(v)]); drawTools(); lz.reload(); } }, { "aria-label": "Add a line" }) : null,
      h("button", { type: "button", class: "small", title: "Every sample of the lines shown", onclick: () => { location.href = `/api/runs/${run.id}/series/csv${query({ ids: shown.map((s) => s.id).join(), ...ctx.params() })}`; } }, "CSV"));
  }
  async function load() {
    const mine = (seq += 1), vis = shown.filter((s) => !hidden.has(s.id)), used = new Set(shown.filter((s) => slots.has(s.id)).map((s) => slots.get(s.id)));
    for (const s of shown) slot(s.id, used);
    const pool = byEntity ? 0 : of(metric).length;
    fill(legend, shown.length > 1 || pool > 1 ? shown.map((s) => h("button", { type: "button", class: hidden.has(s.id) ? "off" : "", "aria-pressed": String(!hidden.has(s.id)), title: `${byEntity ? s.label : whereOf(s, many)}: average ${withUnit(s.avg, s.unit)}, highest ${withUnit(s.max, s.unit)}. Click to hide or show.`,
      onclick: () => { if (hidden.has(s.id)) hidden.delete(s.id); else if (vis.length > 1) hidden.add(s.id); load(); } }, h("i", { class: "sw", style: { background: color(slots.get(s.id)) } }), h("span", null, byEntity ? s.label : whereOf(s, many)))) : null,
      pool > shown.length ? h("span", { class: "muted small" }, `${shown.length} highest of ${num(pool)}`) : null);
    if (!vis.length) { el._chart?.clear(); return; }
    try {
      const r = await get(`/api/runs/${run.id}/series`, { ids: vis.map((s) => s.id).join(), points: 1500, stack: c.stack ? 1 : "", ...ctx.params() });
      if (mine !== seq) return;
      const lines = r.series.map((s, i) => ({ ...s, name: byEntity ? vis[i].label : whereOf(vis[i], many), unit: vis[i].unit, slot: slots.get(vis[i].id) })).filter((l) => l.t.length);
      if (!lines.length) { el._chart?.clear(); return; }
      const names = new Set(vis.map((s) => s.metric)), at = new Set(vis.map((s) => s.host));
      lineChart(el, lines, { stack: c.stack, zero: c.zero, range: ctx.win || [res.start, res.end],
        refs: (c.refs || []).filter((r2) => (!r2.metric || names.has(r2.metric)) && (!r2.host || (at.has(r2.host) && at.size === 1))),
        bands: run.findings.filter((f) => names.has(f.metric) && f.mark !== "ignore" && (!f.host || at.has(f.host))).flatMap((f) => f.spans.map((x) => [...x, f.severity])),
        onSelect: (a, b) => ctx.setWin([a, b]), onReset: () => ctx.setWin(null) });
    } catch (e) { fail(e); }
  }
  pickShown(); drawTools();
  lz = lazy(el, load, ctx);
  env.onHost(() => { pickShown(); drawTools(); lz.reload(); });
  return card(c.title, c.sub, [el, legend], tools);
}

/* heat: {metrics, rows?, limits?} One row per entity, hottest first; a click shows the row as a line. */
function heatCard(c, env) {
  const { ctx, run, res } = env, el = h("div", { class: "chart" }), info = h("span"), line = h("div", { class: "chart h260", hidden: true }), name = h("div", { class: "muted small", hidden: true });
  const metrics = c.metrics.filter((m) => res.series.some((s) => s.metric === m));
  if (!metrics.length) return null;
  let metric = metrics[0], rows = c.rows || 40, open = null;
  const more = h("button", { type: "button", class: "small", hidden: true, onclick: () => { rows = rows >= 400 ? c.rows || 40 : 400; lz.reload(); } });
  const tools = [info, metrics.length > 1 ? select(metrics.map((m) => [m, res.series.find((s) => s.metric === m).label]), metric, (m) => { metric = m; open = null; lz.reload(); }, { "aria-label": "Metric" }) : null];
  async function load() {
    try {
      const d = await get(`/api/runs/${run.id}/heat`, { metric, rows, host: env.host, cols: Math.min(200, Math.max(40, Math.floor((el.clientWidth || 900) / 7))), ...ctx.params() });
      line.hidden = name.hidden = !open;
      if (!d.rows.length) { el._chart?.clear(); fill(info, "No data in this window"); return; }
      const max = heatChart(el, d, { onRow: (r) => { open = r; showLine(); } });
      fill(info, heatKey(max, d.unit));
      more.hidden = d.total <= (c.rows || 40);
      more.textContent = d.rows.length < d.total ? `Show all ${num(d.total)}` : `Show the ${c.rows || 40} hottest`;
      if (open) showLine();
    } catch (e) { fail(e); }
  }
  async function showLine() {
    const s = res.series[open.id];
    line.hidden = name.hidden = false;
    name.textContent = `${whereOf(s, true)}: ${s.label}, average ${withUnit(s.avg, s.unit)}, highest ${withUnit(s.max, s.unit)}`;
    try {
      const r = (await get(`/api/runs/${run.id}/series`, { ids: s.id, points: 1500, ...ctx.params() })).series[0];
      lineChart(line, [{ ...r, name: whereOf(s, true), unit: s.unit, slot: 0 }], { range: ctx.win || [res.start, res.end], refs: (c.refs || []).filter((x) => !x.metric || x.metric === metric), onSelect: (a, b) => ctx.setWin([a, b]), onReset: () => ctx.setWin(null) });
    } catch (e) { fail(e); }
  }
  const lz = lazy(el, load, ctx);
  env.onHost(() => { open = null; lz.reload(); });
  return card(c.title, c.sub || "Click a row to see it as a line.", [el, more, name, line], tools);
}

/* table: {table, hostcol?, link?: {column: metric}} */
function tableCard(c, env) {
  const { ctx, run, res } = env, t = res.tables[c.table];
  if (!t || !t.rows) return null;
  const timed = t.columns.some((x) => x.type === "time") && !c.fixed, hostKey = t.columns.find((x) => x.key === "host");
  const tab = serverTable(`/api/runs/${run.id}/tables/${c.table}`, t.columns, { window: () => (timed ? ctx.params() : {}), only: () => (env.host && hostKey ? `host=${env.host}` : ""), onTime: (ms) => ctx.around(ms), onSql: (id) => drill(ctx, run, id), limit: c.limit || 25 });
  if (timed) ctx.onWin(() => { if (tab.el.isConnected) tab.reload(); });
  if (hostKey) env.onHost(tab.reload);
  return card(c.title, c.sub, tab.el, [tab.search, h("button", { type: "button", class: "small", onclick: tab.csv }, "CSV")]);
}

/* bars: {rows: [[label, value, detail?]], unit} */
function barsCard(c) {
  const max = Math.max(...c.rows.map((r) => r[1]), 0) || 1;
  if (!c.rows.length) return null;
  return card(c.title, c.sub, h("div", { class: "barlist" }, c.rows.map(([label, v, detail]) => [h("span", { class: "name", title: label }, label), h("span", { class: "bar" }, h("i", { style: { width: `${(100 * v) / max}%` } })), h("span", { class: "val", title: detail || null }, withUnit(v, c.unit))])));
}

/* text: {rows: [[title, text]]} */
function textCard(c) { return card(c.title, c.sub, h("dl", { class: "facts" }, c.rows.map(([k, v]) => [h("dt", null, k), h("dd", null, v)]))); }

