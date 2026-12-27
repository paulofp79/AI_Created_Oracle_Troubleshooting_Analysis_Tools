// The AWR repository: connect, choose a database and a period, and start an analysis. The results are pages like those of the other tools.
import { del, get, post } from "../api.js";
import { card, chips, clock, errorBox, fail, field, fill, h, select, toast } from "../ui.js";
import { registerCard } from "./tool.js";

const DAY = 86400e3;
const ms = (text) => Date.parse(`${String(text).trim().replace(" ", "T").slice(0, 19).padEnd(19, ":00")}Z`);
const text = (t) => clock(t).slice(0, 16);
let last = {};                       // what was chosen on this page before, while the browser tab is open

const EXAMPLES = [
  ["Waits per hour", `SELECT TRUNC(s.end_interval_time, 'HH24') hour_of, e.instance_number, e.event_name,
       MAX(e.total_waits) total_waits_so_far
FROM dba_hist_system_event e
JOIN dba_hist_snapshot s ON s.dbid = e.dbid AND s.snap_id = e.snap_id AND s.instance_number = e.instance_number
WHERE e.dbid = :dbid AND e.event_name = 'log file sync'
  AND s.end_interval_time >= :from_ts AND s.end_interval_time < :to_ts
GROUP BY TRUNC(s.end_interval_time, 'HH24'), e.instance_number, e.event_name
ORDER BY 1, 2`],
  ["A system metric", `SELECT end_time, instance_number, average
FROM dba_hist_sysmetric_summary
WHERE dbid = :dbid AND metric_name = 'Host CPU Utilization (%)'
  AND end_time >= :from_ts AND end_time < :to_ts
ORDER BY end_time`],
  ["Changed parameters", `SELECT p.instance_number, p.parameter_name, p.value, MIN(s.end_interval_time) first_seen, MAX(s.end_interval_time) last_seen
FROM dba_hist_parameter p
JOIN dba_hist_snapshot s ON s.dbid = p.dbid AND s.snap_id = p.snap_id AND s.instance_number = p.instance_number
WHERE p.dbid = :dbid AND s.end_interval_time >= :from_ts AND s.end_interval_time < :to_ts
  AND (p.instance_number, p.parameter_name) IN (
    SELECT q.instance_number, q.parameter_name FROM dba_hist_parameter q WHERE q.dbid = :dbid
    GROUP BY q.instance_number, q.parameter_name HAVING COUNT(DISTINCT q.value) > 1)
GROUP BY p.instance_number, p.parameter_name, p.value
ORDER BY p.parameter_name, p.instance_number, first_seen`],
];

export async function show(root, ctx, _, q) {
  const box = h("div");
  fill(root, h("p", { class: "muted" }, "Reads the AWR views (DBA_HIST) of a database, its own or imported from elsewhere, and keeps the result in this case. Only SELECT runs, in a read-only transaction. These views need the Oracle Diagnostics Pack licence."), box);
  let preset = {};
  if (q.get("run")) {
    const run = (await get(`/api/cases/${ctx.id}/runs`)).runs.find((r) => r.id === Number(q.get("run")));
    if (run) preset = { kind: run.kind, ...run.params };
  }
  for (const k of ["kind", "sql_id"]) if (q.get(k)) preset[k] = q.get(k);
  const draw = (state) => fill(box, state.connected ? [connected(state, draw), analysis(state, ctx, { ...last, ...preset })] : connect(state, draw));
  draw(await get("/api/awr"));
}

/* ---------- connection ---------- */
function connect(state, draw) {
  const input = (attrs) => h("input", { type: "text", required: true, maxlength: 255, autocomplete: "off", spellcheck: "false", ...attrs });
  const host = input({ placeholder: "dbhost.example.com" }), port = h("input", { type: "number", min: 1, max: 65535, value: 1521, required: true }), service = input({ placeholder: "awrpdb" });
  const user = input({}), pass = h("input", { type: "password", required: true, autocomplete: "off" }), mode = select([["", "Normal"], ["SYSDBA", "SYSDBA"]], "", null), keep = h("input", { type: "checkbox", checked: true });
  const btn = h("button", { type: "submit", class: "primary" }, "Connect"), err = h("div");
  const use = (c) => { host.value = c.host; port.value = c.port; service.value = c.service; user.value = c.username; mode.value = c.mode; pass.value = ""; pass.focus(); };
  const saved = state.saved.length ? h("div", { class: "row", style: { marginBottom: "12px" } }, h("span", { class: "muted small" }, "Used before:"), state.saved.map((c) => h("span", { class: "tag" }, h("button", { type: "button", class: "linkbtn", onclick: () => use(c) }, c.name), " ",
    h("button", { type: "button", class: "linkbtn", "aria-label": `Forget ${c.name}`, title: "Forget this connection", onclick: async () => { try { draw(await del(`/api/awr/connections/${c.id}`)); } catch (e) { fail(e); } } }, "✕")))) : null;
  return card("Connect to the AWR repository", null, [saved, h("form", { onsubmit: async (e) => {
    e.preventDefault();
    btn.disabled = true; btn.textContent = "Connecting…"; fill(err);
    try { draw(await post("/api/awr/connect", { host: host.value, port: Number(port.value), service: service.value, username: user.value, password: pass.value, mode: mode.value, remember: keep.checked })); toast("Connected"); }
    catch (x) { fill(err, errorBox(x)); btn.disabled = false; btn.textContent = "Connect"; }
  } }, h("div", { class: "fields" }, field("Host", host), field("Port", port), field("Service", service, "The container that holds the AWR data, not always the root."), field("User", user), field("Password", pass, "Kept in memory until you log out or disconnect. Never stored."), field("Connect as", mode)),
  h("div", { class: "row", style: { marginTop: "10px" } }, btn, h("label", { class: "check" }, keep, "Remember this connection for me, without the password")), err)]);
}

function connected(state, draw) {
  return h("div", { class: "row", style: { marginBottom: "12px" } }, h("span", { class: "tag" }, "Connected"), h("span", { class: "mono grow" }, `${state.connected.username}@${state.connected.dsn}${state.connected.mode ? ` as ${state.connected.mode}` : ""}`),
    h("button", { type: "button", class: "small", onclick: async () => { try { draw(await post("/api/awr/disconnect")); } catch (e) { fail(e); } } }, "Disconnect"));
}

/* ---------- database, period and analysis ---------- */
function analysis(state, ctx, p) {
  const dbs = state.databases;
  let db = dbs.find((d) => String(d.dbid) === String(p.dbid)) || dbs[0], kind = p.kind || "awr";
  const stamp = (el) => ms(el.value), covers = (w) => w && w[0] < ms(db.last) && w[1] > ms(db.first);
  const from = h("input", { type: "datetime-local", required: true, onchange: () => changed() }), to = h("input", { type: "datetime-local", required: true, onchange: () => changed() });
  const quick = h("span", { class: "row", style: { gap: "6px" } }), note = h("p", { class: "fine", style: { margin: "8px 0 0" } }), body = h("div"), err = h("div");
  const setPeriod = (a, b) => { from.value = text(a).replace(" ", "T"); to.value = text(b).replace(" ", "T"); changed(); };
  // AWR writes a snapshot about every hour: the period reaches one hour further on both sides
  const around = ([a, b]) => [Math.floor(a / 3600e3 - 1) * 3600e3, Math.ceil(b / 3600e3 + 1) * 3600e3];
  // what the files of the case cover; earlier AWR results do not count, or the period would grow with every run
  const capture = () => {
    const runs = ctx.ov.kinds.filter((k) => !ctx.tool(k.kind).repository && k.run?.summary?.start).map((k) => k.run.summary);
    const w = [Math.max(ctx.ov.start, Math.min(...runs.map((r) => r.start))), Math.min(ctx.ov.end, Math.max(...runs.map((r) => r.end)))];
    return runs.length && w[1] > w[0] && w[1] - w[0] <= 14 * DAY ? w : null;
  };
  const newest = (days) => [Math.max(ms(db.last) - days * DAY, ms(db.first)), Math.ceil(ms(db.last) / 60e3) * 60e3];

  function drawDatabase(keep) {
    const b = (label, w, tip) => h("button", { type: "button", class: "small", title: tip, onclick: () => setPeriod(...w()) }, label);
    fill(quick, b("Newest day", () => newest(1)), b("Newest 7 days", () => newest(7)), covers(capture()) ? b("The capture", () => around(capture()), "The time range of the files in this case") : null, covers(ctx.win) ? b("Time window", () => around(ctx.win), "The time window chosen in this case") : null);
    note.textContent = `AWR of this database covers ${text(ms(db.first))} to ${text(ms(db.last))}. Times are the clock of the database server.`;
    if (keep && p.start && p.end) { from.value = p.start.replace(" ", "T"); to.value = p.end.replace(" ", "T"); }
    else setPeriod(...(covers(ctx.win) ? around(ctx.win) : covers(capture()) ? around(capture()) : newest(1)));
  }

  /* what each analysis asks for: {el, read(), onPeriod?()} */
  const forms = {
    awr() {
      const events = h("textarea", { rows: 2, value: p.events || "", placeholder: "Optional, for example: library cache lock, gc buffer busy acquire", spellcheck: "false" }), top = h("input", { type: "number", min: 5, max: 50, value: p.top || 15 });
      const pick = select([["", "Add an event…"]], "", (v) => { if (v) { events.value = [events.value.trim().replace(/,$/, ""), v].filter(Boolean).join(", "); pick.value = ""; } }, { "aria-label": "Add an event" });
      const gap = p.compare && p.start ? (ms(p.start) - ms(p.compare)) / DAY : 0, known = [1, 7].includes(gap);
      const other = h("input", { type: "datetime-local", value: p.compare ? p.compare.replace(" ", "T") : "", hidden: !p.compare || known, "aria-label": "Start of the other period" });
      const against = select([["", "Nothing"], ["1", "The day before"], ["7", "The week before"], ["x", "Another time…"]], p.compare ? (known ? String(gap) : "x") : "", (v) => { other.hidden = v !== "x"; });
      const load = async () => { const id = db.dbid; try { const r = await get("/api/awr/events", { dbid: id }); if (id === db.dbid) fill(pick, h("option", { value: "" }, "Add an event…"), r.events.map((e) => h("option", { value: e }, e))); } catch { /* the names can be typed */ } };
      load();
      return { el: [h("div", { class: "fields" }, field("Compare with", h("span", { style: { display: "grid", gap: "6px" } }, against, other), "The same length of time, drawn on one clock."), field("Rows per ranking", top)), h("div", { style: { margin: "8px 0" } }, field("Also show these wait events", events), pick)],
        read: () => ({ events: events.value.replace(/\s*[\n,]\s*/g, ", "), top: top.value, compare: against.value === "x" ? other.value.replace("T", " ") : against.value ? text(stamp(from) - Number(against.value) * DAY) : "" }), onDatabase: load };
    },
    awrsql() {
      const id = h("input", { type: "text", value: p.sql_id || "", placeholder: "7ws837zynp1zv", maxlength: 13, required: true, spellcheck: "false" });
      return { el: h("div", { class: "fields" }, field("SQL_ID", id, "On the AWR page, a click on a SQL_ID does this for you.")), read: () => ({ sql_id: id.value }) };
    },
    ractransfer() {
      const scope = select([["", "The root container, or the only one"]], "", null), unit = select([["", "Not verified: hide transfer times"], "microseconds", "milliseconds", "centiseconds"], p.unit || "", null), proof = h("input", { type: "text", value: p.evidence || "", maxlength: 500, placeholder: "For example: compared with the AWR report of snapshots 100 to 101" }), about = h("p", { class: "fine" });
      let timer, seq = 0;
      const load = async () => {
        const mine = (seq += 1);
        try {
          const r = await get("/api/awr/containers", { dbid: db.dbid, start: from.value, end: to.value });
          if (mine !== seq) return;
          const name = (s) => { const [d, i] = s.split("/"); return `CON_ID ${i}, CON_DBID ${d}`; };
          fill(scope, h("option", { value: "" }, "The root container, or the only one"), r.scopes.map((s) => h("option", { value: s, selected: s === p.scope }, name(s))));
          about.textContent = r.scopes.length > 1 ? `${r.scopes.length} containers have transfers in this period. They are never added together.` : r.scopes.length ? "" : "There are no block transfers in this period. A database with one instance has none.";
        } catch (e) { if (mine === seq) about.textContent = e.message; }
      };
      load();
      return { el: [h("div", { class: "fields" }, field("Container", scope)), about, h("details", { open: Boolean(p.unit) }, h("summary", null, "Average time of a transfer"), h("p", { class: "fine" }, "Oracle does not document one unit of BLOCK_TIME for every release. Block counts and rates need no unit. To see times too, verify the unit for this repository first and write down how."),
        h("div", { class: "fields" }, field("Unit of BLOCK_TIME", unit), field("How it was verified", proof)))],
      read: () => ({ scope: scope.value, unit: unit.value, evidence: unit.value ? proof.value : "" }), onDatabase: load, onPeriod: () => { clearTimeout(timer); timer = setTimeout(load, 500); } };
    },
    awrquery() {
      const sql = h("textarea", { rows: 12, class: "mono", value: p.sql || EXAMPLES[0][1], spellcheck: "false", required: true, "aria-label": "Query" }), opt = (key, placeholder) => h("input", { type: "text", value: p[key] || "", placeholder });
      const time = opt("time", "found by itself"), values = opt("values", "every number"), group = opt("group", "found by itself");
      return { el: [h("div", { class: "row small", style: { marginBottom: "6px" } }, h("span", { class: "muted" }, "Examples:"), EXAMPLES.map(([name, x]) => h("button", { type: "button", class: "linkbtn small", onclick: () => { sql.value = x; } }, name))), sql,
        h("p", { class: "fine" }, "One SELECT, or WITH … SELECT, over DBA_HIST views. It must filter with :dbid; :from_ts and :to_ts hold the period above. The first 100,000 rows are kept."),
        h("details", { open: Boolean(p.time || p.values || p.group) }, h("summary", null, "Chart"), h("div", { class: "fields" }, field("Time column", time), field("Value columns", values, "Separate names with commas."), field("One line per", group, "A text column, such as an event name.")))],
      read: () => ({ sql: sql.value, time: time.value, values: values.value, group: group.value }) };
    },
  };
  let form;
  const drawForm = () => { form = forms[kind](); fill(body, h("p", { class: "muted" }, ctx.tool(kind).summary), form.el); };
  function changed() { form?.onPeriod?.(); }
  const run = h("button", { type: "submit", class: "primary" }, "Run");
  const pickDb = select(dbs.map((d) => [d.dbid, `${d.name || "(no name)"} · DBID ${d.dbid} · ${d.instances} instance${d.instances === 1 ? "" : "s"} · to ${text(ms(d.last))}`]), db.dbid, (v) => { db = dbs.find((d) => String(d.dbid) === v); drawDatabase(false); form.onDatabase?.(); });
  drawDatabase(true);
  drawForm();
  return h("form", { onsubmit: async (e) => {
    e.preventDefault();
    run.disabled = true; fill(err);
    const params = { dbid: db.dbid, start: from.value.replace("T", " "), end: to.value.replace("T", " "), ...form.read() };
    last = { ...last, ...params, kind };
    try { await ctx.startAwr(kind, params); } catch (x) { fill(err, errorBox(x)); run.disabled = false; }
  } }, card("Database and period", null, [h("div", { class: "fields" }, field("Database", pickDb), field("From", from), field("To", to)), h("div", { class: "row", style: { marginTop: "8px" } }, quick), note]),
  card("Analysis", null, [chips(["awr", "awrsql", "ractransfer", "awrquery"].map((k) => [k, ctx.tool(k).title]), kind, (v) => { kind = v; drawForm(); }), h("div", { style: { margin: "12px 0" } }, body), h("div", { class: "row" }, run, h("span", { class: "muted small" }, "It runs in the background. The result opens on its own tab and stays in the case.")), err]));
}

/* ---------- cards of the results ---------- */
/* code: {extra, file} Text kept beside the result, such as the queries that were run. */
registerCard("code", (c, env) => {
  const pre = h("pre", { class: "code-block" }), copy = h("button", { type: "button", class: "small", hidden: true, onclick: async () => { try { await navigator.clipboard.writeText(pre.textContent); toast("Copied"); } catch { toast("Select the text and copy it with the keyboard."); } } }, "Copy");
  const d = h("details", { ontoggle: async () => {
    if (!d.open || pre.textContent) return;
    try { pre.textContent = (await get(`/api/runs/${env.run.id}/extra/${c.extra}`)).text; copy.hidden = false; } catch (e) { fail(e); }
  } }, h("summary", null, "Show"), pre);
  return card(c.title, c.sub, d, [copy]);
});

/* report: the interactive transfer report. It runs in a sandbox and tells its height. */
registerCard("report", (c, env) => {
  const url = `/api/runs/${env.run.id}/transfer`, theme = () => document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const frame = h("iframe", { class: "report", title: c.title, loading: "lazy", src: `${url}?theme=${theme()}` });
  const onSize = (e) => { if (!frame.isConnected) { removeEventListener("message", onSize); watch.disconnect(); } else if (e.source === frame.contentWindow && Number.isFinite(e.data?.reportHeight)) frame.style.height = `${Math.min(Math.max(e.data.reportHeight, 400), 6000)}px`; };
  const watch = new MutationObserver(() => { if (frame.isConnected) frame.src = `${url}?theme=${theme()}`; else watch.disconnect(); });
  addEventListener("message", onSize);
  watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  const files = select([["", "Download…"], ["report.html", "Report (HTML, works offline)"], ["report.zip", "Report, data and queries (ZIP)"], ["transfers.csv", "Transfers (CSV)"], ["cache.csv", "Buffer cache (CSV)"], ["queries.sql", "Queries (SQL)"]], "", (v) => { if (v) location.href = `${url}/${v}`; files.value = ""; }, { "aria-label": "Download" });
  return card(c.title, c.sub, frame, [files]);
});
