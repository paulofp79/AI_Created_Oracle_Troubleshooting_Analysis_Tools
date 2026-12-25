// Files of a case: adding them, what each was recognised as, and the history of analyses.
import { del, get, patch, post, upload } from "../api.js";
import { bytes, card, confirm, empty, errorBox, fail, fill, h, modal, num, select, toast, when } from "../ui.js";

const MAX_SHOWN = 200;

// Everything dropped, folders included, as [{file, name}].
async function dropped(dt) {
  const out = [];
  const walk = async (entry, path) => {
    if (entry.isFile) out.push({ file: await new Promise((ok, no) => entry.file(ok, no)), name: path + entry.name });
    else {
      const reader = entry.createReader();
      for (;;) { const part = await new Promise((ok, no) => reader.readEntries(ok, no)); if (!part.length) break; for (const e of part) await walk(e, `${path}${entry.name}/`); }
    }
  };
  const entries = [...dt.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
  for (const e of entries) await walk(e, "");
  return out.length ? out : [...dt.files].map((file) => ({ file, name: file.name }));
}

export function uploader(ctx, done) {
  const state = h("div"), pick = (folder) => {
    const i = h("input", { type: "file", multiple: true, webkitdirectory: folder });
    i.addEventListener("change", () => send([...i.files].map((file) => ({ file, name: file.webkitRelativePath || file.name }))));
    i.click();
  };
  const zone = h("div", { class: "drop", ondragover: (e) => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
    ondrop: async (e) => { e.preventDefault(); zone.classList.remove("over"); try { send(await dropped(e.dataTransfer)); } catch (x) { fail(x); } } },
  h("p", null, h("b", null, "Drop files, a folder or an archive here")), h("p", null, "An ExaWatcher bundle (.zip, .tar.gz, .tar.bz2) can go in as it is. Each file is recognised and analysed for you."),
  h("div", { class: "row", style: { justifyContent: "center" } }, h("button", { type: "button", class: "primary", onclick: () => pick(false) }, "Choose files"), h("button", { type: "button", onclick: () => pick(true) }, "Choose a folder"),
    h("button", { type: "button", onclick: () => browse(ctx, finish) }, "From a folder on the server")), state);

  async function finish(results) {
    const sum = (k) => results.reduce((s, r) => s + r[k], 0), errors = results.flatMap((r) => r.errors), kinds = {};
    for (const r of results) for (const [k, n] of Object.entries(r.kinds)) kinds[k] = (kinds[k] || 0) + n;
    const known = Object.keys(kinds).filter((k) => k !== "unknown");
    fill(state, h("p", null, `Added ${num(sum("added"))} file${sum("added") === 1 ? "" : "s"}`, known.length ? ` for ${known.map((k) => ctx.tool(k).title).join(", ")}` : "", ".",
      sum("duplicates") ? ` ${num(sum("duplicates"))} already in the case.` : "", sum("skipped") ? ` ${num(sum("skipped"))} not needed (ready-made charts).` : "", kinds.unknown ? ` ${num(kinds.unknown)} not recognised: choose their tool below.` : ""),
    errors.length ? h("div", { class: "error", style: { margin: "8px 0", textAlign: "left" } }, errors.slice(0, 10).join("\n")) : null);
    if (known.length) await ctx.analyze(known).catch(fail); else await ctx.refresh();
    done?.();
  }

  async function send(items) {
    if (!items.length) return;
    const total = items.reduce((s, i) => s + i.file.size, 0), results = [], label = h("p"), fillBar = h("div");
    let sent = 0;
    fill(state, label, h("div", { class: "progress" }, fillBar));
    for (const [n, { file, name }] of items.entries()) {
      const draw = (now) => { fillBar.style.width = `${total ? (100 * (sent + now)) / total : 0}%`; label.textContent = `${n + 1} of ${items.length}: ${name} (${bytes(sent + now)} of ${bytes(total)})${now >= file.size && file.size > 5e6 ? ", unpacking…" : ""}`; };
      draw(0);
      if (!file.size) { sent += 0; continue; }
      try { results.push(await upload(ctx.id, file, name, draw)); } catch (e) { results.push({ added: 0, kinds: {}, duplicates: 0, skipped: 0, errors: [e.message] }); if (e.status === 401 || e.status === 0) break; }
      sent += file.size;
    }
    await finish(results);
  }
  return zone;
}

function browse(ctx, finish) {
  const body = h("div");
  let current = "", busy = false;
  const close = modal("From a folder on the server", body, null, { narrow: false });
  const take = async (path) => {
    if (busy) return;
    busy = true;
    fill(body, empty(`Reading ${path}…`));
    try { const r = await post(`/api/cases/${ctx.id}/import`, { path }); close(); await finish([r]); } catch (e) { busy = false; fill(body, errorBox(e)); }
  };
  async function open(path) {
    try {
      const r = await get("/api/import", { path });
      current = r.path;
      if (!r.entries.length && !path) { fill(body, h("p", null, "No server folder is open for import. Set ", h("code", null, "EXATK_IMPORT_DIRS=/path/one:/path/two"), " in app.env on the server and restart.")); return; }
      fill(body, h("div", { class: "row" }, h("b", { class: "mono" }, r.path || "Folders open for import"), r.parent !== null ? h("button", { type: "button", class: "small", onclick: () => open(r.parent) }, "Up") : null, r.path ? h("button", { type: "button", class: "primary small", onclick: () => take(current) }, "Add this whole folder") : null),
        h("div", { class: "table-wrap", style: { marginTop: "8px" } }, h("table", { class: "data" }, h("tbody", null, r.entries.map((x) => h("tr", null, h("td", null, x.dir ? h("button", { type: "button", class: "linkbtn", onclick: () => open(x.path) }, `${x.name}/`) : x.name), h("td", { class: "num" }, x.dir ? "" : bytes(x.size)), h("td", null, x.dir ? null : h("button", { type: "button", class: "small", onclick: () => take(x.path) }, "Add"))))))));
    } catch (e) { fill(body, errorBox(e)); }
  }
  open("");
}

export function show(root, ctx) {
  const list = h("div"), kinds = [["unknown", "Not recognised"], ...ctx.catalog.filter((t) => !t.repository).map((t) => [t.kind, t.title])];
  let filter = "", q = "";
  fill(root, uploader(ctx, load), list);
  async function load() {
    let r;
    try { r = await get(`/api/cases/${ctx.id}/files`); } catch (e) { fill(list, errorBox(e)); return; }
    if (!r.files.length) { fill(list); return; }
    const change = async (f, body, rerun) => { try { await patch(`/api/cases/${ctx.id}/files/${f.id}`, body); if (rerun.length) await ctx.analyze(rerun); else await ctx.refresh(); toast("Saved"); load(); } catch (e) { fail(e); } };
    const body = h("div"), search = h("input", { type: "search", placeholder: "Filter by name or host…", value: q, "aria-label": "Filter files", oninput: () => { q = search.value; draw(); } });
    const have = [...new Set(r.files.map((f) => f.kind))];
    const draw = () => {
      const rows = r.files.filter((f) => (!filter || f.kind === filter) && (!q || `${f.name} ${f.host}`.toLowerCase().includes(q.toLowerCase()))).sort((a, b) => (b.kind === "unknown") - (a.kind === "unknown"));
      fill(body, h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, h("tr", null, ["Name", "Tool", "Host", "Size", "Added by", "When", ""].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
        h("tbody", null, rows.slice(0, MAX_SHOWN).map((f) => h("tr", null, h("td", { class: "wrap", title: f.archive ? `from ${f.archive}` : null }, f.name, f.kind === "unknown" && f.meta.why ? h("span", { class: "muted small" }, ` (${f.meta.why})`) : null),
          h("td", null, select(kinds, f.kind, (v) => change(f, { kind: v }, [f.kind, v].filter((k) => k !== "unknown")), { "aria-label": `Tool for ${f.name}` })),
          h("td", null, f.host || h("span", { class: "muted" }, "–")), h("td", { class: "num" }, bytes(f.size)), h("td", null, f.uploaded_by), h("td", { class: "nowrap" }, when(f.uploaded_at)),
          h("td", { class: "nowrap" }, h("a", { href: `/api/cases/${ctx.id}/files/${f.id}`, download: "" }, "Download"), " ",
            h("button", { type: "button", class: "linkbtn danger", onclick: () => confirm("Delete this file?", `${f.name} is removed from the case and its tool runs again without it.`, "Delete file", async () => { await del(`/api/cases/${ctx.id}/files/${f.id}`); if (f.kind !== "unknown" && r.files.filter((x) => x.kind === f.kind).length > 1) await ctx.analyze([f.kind]); else await ctx.refresh(); load(); }) }, "Delete"))))))),
        rows.length > MAX_SHOWN ? h("div", { class: "pager" }, `First ${MAX_SHOWN} of ${num(rows.length)}. Use the filter to see others.`) : null);
    };
    fill(list, card("Files", `${num(r.files.length)}, ${bytes(r.bytes)}`, body, [search, select([["", "Every tool"], ...kinds.filter(([k]) => have.includes(k))], filter, (v) => { filter = v; draw(); }, { "aria-label": "Tool" }),
      h("button", { type: "button", class: "small", onclick: () => ctx.analyze().catch(fail) }, "Analyse everything again")]));
    draw();
  }
  load();
  return { updated: load };
}

export async function history(root, ctx) {
  const load = async () => {
    const r = await get(`/api/cases/${ctx.id}/runs`), a = await get("/api/audit", { case_id: ctx.id, limit: 200 });
    const STATE = { ok: "Done", failed: "Failed", cancelled: "Stopped", interrupted: "Interrupted", queued: "Waiting", running: "Running" };
    fill(root, card("Analyses", num(r.runs.length), r.runs.length ? h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, h("tr", null, ["Tool", "Started", "By", "State", "Files", "Took", "Options", ""].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
      h("tbody", null, r.runs.map((x) => h("tr", null, h("td", null, ctx.tool(x.kind).title), h("td", { class: "nowrap" }, when(x.created_at)), h("td", null, x.created_by), h("td", { class: "wrap" }, STATE[x.status] || x.status, x.message ? h("span", { class: "muted" }, `: ${x.message}`) : null), h("td", { class: "num" }, ctx.tool(x.kind).repository ? "–" : x.files), h("td", { class: "num" }, x.summary?.seconds !== undefined ? `${num(x.summary.seconds)} s` : "–"),
        h("td", { class: "wrap" }, Object.entries(x.params).map(([k, v]) => `${k} = ${String(v).slice(0, 120)}`).join(", ") || "–"), h("td", null, x.current ? h("a", { href: ctx.href(x.kind) }, "On show") : x.stored ? h("a", { href: ctx.href(x.kind, { run: x.id }) }, "Open") : ""))))))
      : empty("Nothing has been analysed yet.")),
    card("Activity", null, h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("tbody", null, a.entries.map((e) => h("tr", null, h("td", { class: "nowrap muted" }, when(e.at)), h("td", null, e.actor), h("td", null, e.action.replace(/_/g, " ")), h("td", { class: "wrap muted" }, e.params ? Object.entries(e.params).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : v}`).join("; ") : ""))))))));
  };
  await load();
  return { updated: () => load().catch(fail) };
}
