// Small DOM helpers. Text always goes in as text, never as HTML, so nothing read from a log can run as code.
import { get, query } from "./api.js";

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  return el;
}
export function add(el, kids) {
  for (const kid of [kids].flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid);
  return el;
}
export const fill = (el, ...kids) => { el.replaceChildren(); return add(el, kids); };
export const $ = (sel, root = document) => root.querySelector(sel);
export const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

let toastTimer;
export function toast(text) {
  const el = $("#toast");
  el.textContent = text;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3500);
}
export const fail = (e) => { if (e?.name !== "AbortError") { console.error(e); toast(e.message || String(e)); } };

// ---- numbers and times -------------------------------------------------------------------------
// Times are the clock written in the files: shown as they are, never converted to the browser's time zone.
const two = (n) => String(n).padStart(2, "0");
export function clock(ms, part = "full") {
  if (ms === null || ms === undefined) return "";
  const d = new Date(ms), date = `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
  const time = `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}:${two(d.getUTCSeconds())}`;
  return part === "date" ? date : part === "time" ? time : part === "min" ? time.slice(0, 5) : `${date} ${time}`;
}
export function span(a, b) {
  if (a === null || a === undefined) return "";
  if (b === null || b === undefined || a === b) return clock(a);
  return clock(a, "date") === clock(b, "date") ? `${clock(a)} – ${clock(b, "time")}` : `${clock(a)} – ${clock(b)}`;
}
export function lasted(ms) {
  const s = Math.round(ms / 1000);
  return s < 90 ? `${s} s` : s < 5400 ? `${+(s / 60).toPrecision(3)} min` : s < 172800 ? `${+(s / 3600).toPrecision(3)} h` : `${+(s / 86400).toPrecision(3)} days`;
}
// When a person did something: the browser's own time.
export const when = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); };
export function num(v, digits = 4) {
  if (v === null || v === undefined || v === "" || Number.isNaN(v)) return "–";
  if (typeof v !== "number") return String(v);
  const a = Math.abs(v);
  if (a >= 1000 || Number.isInteger(v)) return v.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (a !== 0 && a < 0.0001) return v.toExponential(2);
  return String(+v.toPrecision(digits));
}
export function bytes(v) {
  if (v === null || v === undefined) return "–";
  let i = 0;
  const u = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  while (Math.abs(v) >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${i ? +v.toPrecision(3) : v} ${u[i]}`;
}
export const withUnit = (v, unit) => (unit === "bytes" ? bytes(v) : v === null || v === undefined ? "–" : `${num(v)}${unit === "%" ? "%" : unit ? ` ${unit}` : ""}`);

// ---- building blocks -----------------------------------------------------------------------------
export function card(title, sub, body, tools, attrs = {}) {
  return h("section", { ...attrs, class: `card ${attrs.class || ""}` },
    title || tools ? h("div", { class: "card-head" }, h("h2", null, title), sub ? h("span", { class: "sub" }, sub) : null, tools ? h("span", { class: "tools" }, tools) : null) : null, body);
}
export const kpis = (items) => h("div", { class: "kpis" }, items.map((k) => h("div", { class: `kpi ${k.tone || ""}` },
  h("div", { class: "k" }, k.label), h("div", { class: `v ${String(k.value).length > 16 ? "small" : ""}`, title: String(k.value) }, k.value), k.detail ? h("div", { class: "d" }, k.detail) : null)));
export const sev = (s) => h("span", { class: `sev ${s}` }, { critical: "Critical", warning: "Warning", info: "Info" }[s] || s);
export const empty = (...text) => h("div", { class: "empty" }, text);
export const errorBox = (e) => h("div", { class: "error" }, e.message || String(e));
export const field = (label, input, hint) => h("label", { class: "field" }, label, input, hint ? h("span", { class: "fine" }, hint) : null);

export function select(options, value, onchange, attrs = {}) {
  const el = h("select", { ...attrs, onchange: () => onchange?.(el.value) }, options.map((o) => {
    const [v, label] = Array.isArray(o) ? o : [o, o];
    return h("option", { value: v, selected: String(v) === String(value) }, label);
  }));
  return el;
}
export function chips(options, value, onchange) {
  const el = h("div", { class: "seg-btns", role: "group" });
  const draw = () => fill(el, options.map(([v, label]) => h("button", { type: "button", class: v === value ? "primary small" : "small", "aria-pressed": String(v === value), onclick: () => { value = v; draw(); onchange(v); } }, label)));
  draw();
  return el;
}

export function modal(title, body, buttons, { narrow = true, onsubmit } = {}) {
  const back = document.activeElement;
  const close = () => { box.remove(); document.removeEventListener("keydown", key); back?.focus?.(); };
  const key = (e) => { if (e.key === "Escape") close(); };
  const foot = h("div", { class: "modal-foot" }, buttons ? buttons(close) : null);
  const inner = [h("div", { class: "modal-body" }, body), foot];
  const box = h("div", { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": title, onmousedown: (e) => { if (e.target === box) close(); } },
    h("div", { class: `modal-box ${narrow ? "narrow" : ""}` },
      h("div", { class: "modal-head" }, h("h2", { style: { fontFamily: "inherit" } }, title), h("span", { class: "modal-actions" }, h("button", { type: "button", class: "ghost small", onclick: close, "aria-label": "Close" }, "✕"))),
      onsubmit ? h("form", { onsubmit: async (e) => { e.preventDefault(); const b = $("button.primary", foot); if (b) b.disabled = true; try { await onsubmit(close); } catch (err) { fail(err); } finally { if (b) b.disabled = false; } } }, inner) : inner));
  document.body.append(box);
  document.addEventListener("keydown", key);
  ($("[autofocus], input, textarea, select", box) || $("button", box)).focus();
  return close;
}
export function confirm(title, text, action, run) {
  modal(title, h("p", null, text), (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary danger-go" }, action)],
    { onsubmit: async (close) => { await run(); close(); } });
}

// ---- tables ----------------------------------------------------------------------------------------
const NUMERIC = new Set(["num", "int", "bytes", "pct"]);
export function cell(value, type, ctx = {}) {
  if (value === null || value === undefined || value === "") return h("td", { class: NUMERIC.has(type) ? "num muted" : "muted" }, "–");
  if (type === "time") {
    return h("td", { class: "nowrap" }, ctx.onTime
      ? h("button", { type: "button", class: "linkbtn", title: "Show 5 minutes either side of this moment", onclick: (e) => { e.stopPropagation(); ctx.onTime(value); } }, clock(value)) : clock(value));
  }
  if (type === "bytes") return h("td", { class: "num", title: num(value) }, bytes(value));
  if (type === "pct") return h("td", { class: "num" }, `${num(value, 3)}%`);
  if (NUMERIC.has(type)) return h("td", { class: "num" }, num(value));
  if (type === "sqlid" && ctx.onSql) return h("td", { class: "code" }, h("button", { type: "button", class: "linkbtn", title: "Look at this SQL alone", onclick: (e) => { e.stopPropagation(); ctx.onSql(String(value)); } }, String(value)));
  if (type === "sev") return h("td", null, sev(value));
  const text = String(value);
  return h("td", { class: type === "code" || type === "sqlid" ? "code" : type === "wrap" ? "wrap" : "", title: type === "wrap" || text.length < 40 ? null : text }, text);
}

// A table whose rows stay on the server: sorting, searching and paging ask for the page on show.
export function serverTable(url, columns, { window: win = () => ({}), only = "", onTime, onSql, onRow, limit = 50 } = {}) {
  let sort = "", desc = false, offset = 0, q = "", total = 0, ctl;
  const body = h("tbody"), head = h("tr"), info = h("span"), wrap = h("div", { class: "table-wrap" });
  const prev = h("button", { type: "button", class: "small", onclick: () => { offset = Math.max(0, offset - limit); load(); } }, "‹ Previous");
  const next = h("button", { type: "button", class: "small", onclick: () => { offset += limit; load(); } }, "Next ›");
  const pager = h("div", { class: "pager" }, info, prev, next);
  let timer;
  const search = h("input", { type: "search", placeholder: "Filter rows…", "aria-label": "Filter rows", oninput: () => { clearTimeout(timer); timer = setTimeout(() => { q = search.value; offset = 0; load(); }, 250); } });
  const drawHead = () => fill(head, columns.map((c) => h("th", { class: `${NUMERIC.has(c.type) ? "num " : ""}${sort === c.key ? `sorted ${desc ? "desc" : ""}` : ""}`, scope: "col",
    onclick: () => { desc = sort === c.key ? !desc : NUMERIC.has(c.type); sort = c.key; offset = 0; drawHead(); load(); } }, c.label)));
  async function load() {
    ctl?.abort();
    ctl = new AbortController();
    try {
      const page = await get(url, { q, sort, desc, limit, offset, only: only instanceof Function ? only() : only, ...win() }, ctl.signal);
      total = page.total;
      fill(body, page.rows.length ? page.rows.map((r) => h("tr", { class: onRow ? "click" : "", onclick: onRow ? () => onRow(r, columns) : null }, r.map((x, i) => cell(x, columns[i].type, { onTime, onSql }))))
        : h("tr", null, h("td", { colspan: columns.length, class: "muted" }, q || win().start ? "No rows match the filter or the time window." : "No rows.")));
      info.textContent = total ? `${num(offset + 1)}–${num(Math.min(offset + limit, total))} of ${num(total)}` : "";
      prev.disabled = !offset; next.disabled = offset + limit >= total;
      prev.hidden = next.hidden = total <= limit;
    } catch (e) { if (e.name !== "AbortError") fill(body, h("tr", null, h("td", { colspan: columns.length }, e.message))); }
  }
  wrap.append(h("table", { class: "data" }, h("thead", null, head), body));
  drawHead();
  load();
  return { el: h("div", null, wrap, pager), search, reload: () => { offset = 0; load(); }, csv: () => { location.href = `${url}/csv${query({ q, only: only instanceof Function ? only() : only, ...win() })}`; } };
}

// A table for rows the page already has.
export function plainTable(columns, rows, { onTime, onRow, max } = {}) {
  let sort = -1, desc = false;
  const body = h("tbody"), head = h("tr");
  const draw = () => {
    const list = sort < 0 ? rows : [...rows].sort((a, b) => { const x = a[sort], y = b[sort]; if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1; const d = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y)); return desc ? -d : d; });
    fill(head, columns.map((c, i) => h("th", { class: `${NUMERIC.has(c.type) ? "num " : ""}${sort === i ? `sorted ${desc ? "desc" : ""}` : ""}`, scope: "col", onclick: () => { desc = sort === i ? !desc : NUMERIC.has(c.type); sort = i; draw(); } }, c.label)));
    fill(body, (max ? list.slice(0, max) : list).map((r) => h("tr", { class: onRow ? "click" : "", onclick: onRow ? () => onRow(r) : null }, columns.map((c, i) => (r[i] instanceof Node ? h("td", null, r[i]) : cell(r[i], c.type, { onTime }))))));
  };
  draw();
  return h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, head), body));
}
