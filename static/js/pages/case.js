// One case: title bar, time window, tabs, and the page of the tab on show.
import { del, get, patch, post, put, query } from "../api.js";
import { clock, confirm, errorBox, fail, field, fill, h, lasted, modal, select, span, toast, when } from "../ui.js";
import { go, parse, title } from "../app.js";
import { STATUS, caseForm } from "./cases.js";
import * as overview from "./overview.js";
import * as toolPage from "./tool.js";
import "./rdsnet.js";
import * as files from "./files.js";
import * as awr from "./awr.js";

export async function show(root, parts, q) {
  const id = Number(parts[1]);
  let info = await get(`/api/cases/${id}`), ov = await get(`/api/cases/${id}/overview`), catalog = (await get("/api/tools")).tools;
  let tab = parts[2] || "overview", poll = null, page = null, stopped = false;
  const listeners = new Set();
  const bar = h("div", { class: "casebar" }), tabs = h("nav", { class: "tabs", "aria-label": "Pages of this case" }), main = h("main"), strip = h("div");
  fill(root, bar, tabs, h("main", { style: { paddingBottom: 0 } }, strip), main);
  main.style.paddingTop = "0";

  const readWin = (p) => { const [a, b] = [Number(p.get("from")), Number(p.get("to"))]; return a && b > a ? [a, b] : null; };
  const ctx = {
    id, get info() { return info; }, get ov() { return ov; }, catalog, win: readWin(q),
    tool: (kind) => catalog.find((t) => t.kind === kind) || { kind, title: kind, group: "" },
    href(to, extra) { const p = new URLSearchParams(extra || {}); if (ctx.win) { p.set("from", ctx.win[0]); p.set("to", ctx.win[1]); } const s = p.toString(); return `#/case/${id}${to && to !== "overview" ? `/${to}` : ""}${s ? `?${s}` : ""}`; },
    // The window applies to every chart, table and comparison of the case, and stays when you change tabs.
    setWin(win) {
      ctx.win = win && win[1] > win[0] ? win.map(Math.round) : null;
      const { q: now } = parse();
      now.delete("from"); now.delete("to");
      history.replaceState(null, "", ctx.href(tab, now));
      drawBar(); drawTabs();
      for (const fn of listeners) fn();
    },
    around: (ms, minutes = 5) => ctx.setWin([ms - minutes * 60e3, ms + minutes * 60e3]),
    params: () => (ctx.win ? { start: ctx.win[0], end: ctx.win[1] } : {}),
    onWin(fn) { listeners.add(fn); },
    async refresh() { [info, ov] = await Promise.all([get(`/api/cases/${id}`), get(`/api/cases/${id}/overview`)]); drawBar(); drawTabs(); drawStrip(); },
    async rerender() { await ctx.refresh(); open(); },
    async analyze(kinds, params) { await post(`/api/cases/${id}/analyze`, { kinds, params }); await ctx.refresh(); watch(); },
    async startAwr(kind, params) { await post(`/api/cases/${id}/awr`, { kind, params }); await ctx.refresh(); watch(); if (tab === kind && !parse().q.get("run")) open(); else go(ctx.href(kind).slice(1)); },
    note(prefill = {}) { noteForm(ctx, prefill); },
    watch: () => watch(),
  };

  function drawBar() {
    const range = ctx.win || (ov.start !== null ? [ov.start, ov.end] : null);
    fill(bar, h("h1", null, info.title), select(STATUS, info.status, async (v) => { try { info = await patch(`/api/cases/${id}`, { status: v }); toast("Status saved"); } catch (e) { fail(e); } }, { "aria-label": "Status" }),
      h("span", { class: "muted small" }, [info.system, info.sr && `SR ${info.sr}`, `owner ${info.owner}`].filter(Boolean).join(" · ")), info.tags.map((t) => h("span", { class: "tag" }, t)),
      h("button", { type: "button", class: "small", onclick: edit }, "Edit"),
      h("button", { type: "button", class: "small", onclick: () => ctx.note() }, "Add note"),
      h("button", { type: "button", class: "small", onclick: reportForm }, "Report"),
      range ? h("span", { class: "window" }, h("button", { type: "button", class: `small ${ctx.win ? "primary" : ""}`, title: "Choose a time window", onclick: pickWindow }, `${ctx.win ? "" : "Whole capture: "}${span(...range)} (${lasted(range[1] - range[0])})`),
        ctx.win ? h("button", { type: "button", class: "small", onclick: () => ctx.setWin(null) }, "Show all") : null) : null);
    title(`#${id} ${info.title}`);
  }

  function drawTabs() {
    const link = (key, label, mark) => h("a", { href: ctx.href(key), class: tab === key ? "active" : "", "aria-current": tab === key ? "page" : null }, label, mark);
    const items = [link("overview", "Overview")];
    let group = "";
    for (const k of ov.kinds) {
      const t = ctx.tool(k.kind);
      if (t.group !== group) { items.push(h("span", { class: "sep", title: t.group })); group = t.group; }
      const busy = ["queued", "running"].includes(k.latest?.status);
      const state = busy ? ["busy", "analysing"] : k.critical ? ["critical", `${k.critical} critical`] : k.warning ? ["warning", `${k.warning} warning`] : k.latest?.status === "failed" ? ["critical", "failed"] : null;
      items.push(link(k.kind, t.title, state ? h("i", { class: `dot ${state[0]}`, title: state[1] }) : null));
    }
    items.push(h("span", { class: "sep" }), link("files", "Files"), link("repo", "AWR repository"), link("history", "History"));
    const at = tabs.scrollLeft;
    fill(tabs, items);
    tabs.scrollLeft = at;
  }

  function drawStrip() {
    const a = ov.active;
    if (!a.length) { fill(strip); return; }
    const total = a.reduce((s, r) => s + r.files, 0), done = a.reduce((s, r) => s + r.done, 0), running = a.filter((r) => r.status === "running").map((r) => ctx.tool(r.kind).title);
    fill(strip, h("div", { class: "card" }, h("div", { class: "row" }, h("b", null, `Analysing: ${a.length} tool${a.length > 1 ? "s" : ""} to go`), h("span", { class: "muted small grow" }, running.join(", ")),
      h("button", { type: "button", class: "small", onclick: async () => { try { await Promise.all(a.map((r) => post(`/api/runs/${r.id}/cancel`).catch(() => {}))); await ctx.refresh(); } catch (e) { fail(e); } } }, "Stop all")),
      h("div", { class: "progress", style: { marginTop: "8px" } }, h("div", { style: { width: `${total ? (100 * done) / total : 0}%` } }))));
  }

  // While analyses run, ask how far they are; when one ends, load its result.
  function watch() {
    if (poll || stopped) return;
    poll = setInterval(async () => {
      try {
        const { active } = await get(`/api/cases/${id}/progress`);
        const before = ov.active.map((r) => r.id).join();
        const ended = before !== active.map((r) => r.id).join();
        ov.active = active;
        if (!active.length) { clearInterval(poll); poll = null; }
        if (ended) { await ctx.refresh(); if (tab === "overview" || tab === "files" || !active.length || !ctx.ov.active.some((r) => r.kind === tab)) page?.updated?.(); } else drawStrip();
      } catch (e) { clearInterval(poll); poll = null; if (e.status !== 401) fail(e); }
    }, 1000);
  }

  async function open() {
    listeners.clear();
    page = null;
    drawTabs();
    const box = h("div");
    fill(main, box);
    const view = tab === "overview" ? overview.show : tab === "files" ? files.show : tab === "repo" ? awr.show : tab === "history" ? files.history : toolPage.show;
    try { page = (await view(box, ctx, tab, parse().q)) || null; } catch (e) { fill(box, errorBox(e)); }
  }

  function edit() {
    const form = caseForm(info);
    const conclusion = h("textarea", { rows: 3, value: info.conclusion || "", placeholder: "What the cause was, and what was changed" });
    modal(`Case #${id}`, [form.el, field("Conclusion", conclusion)], (close) => [
      info.can_delete ? h("button", { type: "button", class: "danger", style: { marginRight: "auto" }, onclick: () => { close(); confirm("Delete this case?", `"${info.title}" is deleted for everyone, with its files, results and notes. This cannot be undone.`, "Delete case", async () => { await del(`/api/cases/${id}`); go("/cases"); }); } }, "Delete case") : null,
      h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Save")],
    { onsubmit: async (close) => { info = await patch(`/api/cases/${id}`, { ...form.read(), conclusion: conclusion.value }); close(); drawBar(); if (tab === "overview") page?.updated?.(); } });
  }

  function reportForm() {
    const notes = h("input", { type: "checkbox", checked: true }), only = h("input", { type: "checkbox", checked: Boolean(ctx.win) });
    const url = (download) => `/api/cases/${id}/report${query({ ...(only.checked ? ctx.params() : {}), notes: String(notes.checked), download: download ? 1 : "" })}`;
    modal("Report of this case", [h("p", null, "One HTML file with the conclusion, the timeline, every finding with its chart, what changed most, and the key metrics. It needs no other files and no internet. Print it from the browser to get a PDF."),
      h("div", { style: { display: "grid", gap: "8px" } }, h("label", { class: "check" }, notes, "With the notes of the team"), ctx.win ? h("label", { class: "check" }, only, `Only the time window ${span(...ctx.win)}`) : null),
      h("p", { class: "fine" }, "The report holds host names and log lines from the files. Findings set to “Ignore” are left out.")],
    (close) => [h("button", { type: "button", onclick: close }, "Close"), h("button", { type: "button", onclick: () => { location.href = url(true); } }, "Download"), h("button", { type: "submit", class: "primary" }, "Open")],
    { onsubmit: async (close) => { window.open(url(false), "_blank", "noopener"); close(); } });
  }

  function pickWindow() {
    const [a, b] = ctx.win || [ov.start, ov.end];
    const stamp = (ms) => clock(ms).replace(" ", "T"), ms = (v) => Date.parse(`${v.length === 16 ? `${v}:00` : v}Z`);
    const from = h("input", { type: "datetime-local", step: 1, value: stamp(a) }), to = h("input", { type: "datetime-local", step: 1, value: stamp(b) });
    modal("Time window", [h("p", { class: "fine" }, `Times as written in the files. The capture runs from ${clock(ov.start)} to ${clock(ov.end)}.`), field("From", from), field("To", to), h("p", { class: "fine" }, "You can also drag across any chart.")],
      (close) => [ov.busiest ? h("button", { type: "button", style: { marginRight: "auto" }, onclick: () => { ctx.setWin(ov.busiest); close(); } }, "Busiest period") : null, h("button", { type: "button", onclick: () => { ctx.setWin(null); close(); } }, "Whole capture"), h("button", { type: "submit", class: "primary" }, "Show")],
      { onsubmit: async (close) => { const w = [ms(from.value), ms(to.value)]; if (!(w[1] > w[0])) throw new Error("The window ends before it starts."); ctx.setWin(w); close(); } });
  }

  drawBar(); drawStrip();
  if (ov.active.length) watch();
  await open();
  return {
    stays: (p) => p[0] === "case" && Number(p[1]) === id,
    move(p, now) { const next = p[2] || "overview", win = readWin(now); const same = next === tab && String(win) === String(ctx.win); tab = next; ctx.win = win; drawBar(); if (!same || page?.always) { window.scrollTo(0, 0); open(); } },
    stop() { stopped = true; clearInterval(poll); },
  };
}

function noteForm(ctx, { body = "", id = null, page = parse().parts[2] || null } = {}) {
  const text = h("textarea", { rows: 6, value: body, autofocus: true, placeholder: "What you see, and what you think it means" });
  const win = h("input", { type: "checkbox", checked: Boolean(ctx.win) });
  modal(id ? "Edit note" : "Add note", [text, !id && ctx.win ? h("label", { class: "check", style: { marginTop: "8px" } }, win, `Attach the time window ${span(...ctx.win)}`) : null],
    (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Save note")],
    { onsubmit: async (close) => {
      if (id) await put(`/api/cases/${ctx.id}/notes/${id}`, { body: text.value });
      else await post(`/api/cases/${ctx.id}/notes`, { body: text.value, page, ...(ctx.win && win.checked ? { t_from: ctx.win[0], t_to: ctx.win[1] } : {}) });
      close(); toast("Note saved"); ctx.onNote?.();
    } });
}

export function noteView(ctx, n, reload) {
  return h("div", { class: "note" }, h("div", { class: "row small" }, h("b", null, n.author), h("span", { class: "muted" }, when(n.created_at), n.edited_at ? " (edited)" : ""),
    n.t_from ? h("button", { type: "button", class: "linkbtn small", title: "Show this time window", onclick: () => ctx.setWin([n.t_from, n.t_to]) }, span(n.t_from, n.t_to)) : null,
    n.page && n.page !== "overview" ? h("a", { class: "small", href: ctx.href(n.page) }, n.page === "repo" ? "AWR repository" : ctx.tool(n.page).title) : null,
    n.mine ? h("span", { class: "right row" }, h("button", { type: "button", class: "linkbtn small", onclick: () => ctx.note({ id: n.id, body: n.body }) }, "Edit"),
      h("button", { type: "button", class: "linkbtn small danger", onclick: () => confirm("Delete this note?", n.body.slice(0, 200), "Delete note", async () => { await del(`/api/cases/${ctx.id}/notes/${n.id}`); reload(); }) }, "Delete")) : null),
    h("div", { class: "text" }, n.body));
}
