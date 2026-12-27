// The list of cases.
import { get, post, session } from "../api.js";
import { bytes, chips, errorBox, field, fill, h, modal, num, select, when } from "../ui.js";
import { go, title } from "../app.js";

export const STATUS = [["open", "Open"], ["waiting", "Waiting"], ["resolved", "Resolved"]];
export const statusTag = (s) => h("span", { class: `tag status-${s}` }, STATUS.find(([k]) => k === s)?.[1] || s);

export function caseForm(old = {}) {
  const f = {
    title: h("input", { type: "text", value: old.title || "", required: true, maxlength: 200, autofocus: true, placeholder: "Slow commits on PROD1 since 10:40" }),
    system: h("input", { type: "text", value: old.system || "", maxlength: 200, placeholder: "Cluster, database or rack" }),
    sr: h("input", { type: "text", value: old.sr || "", maxlength: 60 }),
    tags: h("input", { type: "text", value: (old.tags || []).join(", "), placeholder: "rac, io" }),
    description: h("textarea", { rows: 4, value: old.description || "", placeholder: "What was seen, by whom, and when" }),
  };
  const el = [field("Title", f.title), field("System", f.system), field("Service request", f.sr), field("Tags, separated by commas", f.tags), field("Description", f.description)];
  const read = () => ({ title: f.title.value, system: f.system.value, sr: f.sr.value, description: f.description.value, tags: f.tags.value.split(",").map((x) => x.trim()).filter(Boolean) });
  return { el, read };
}

export function newCase(then) {
  const form = caseForm();
  modal("New case", form.el, (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Create case")],
    { onsubmit: async (close) => { const c = await post("/api/cases", form.read()); close(); (then || ((x) => go(`/case/${x.id}/files`)))(c); } });
}

export async function list(root) {
  title("Cases");
  let q = "", status = "", mine = false, offset = 0, timer;
  const limit = 50;
  const body = h("div");
  const search = h("input", { type: "search", placeholder: "Search titles, systems, SRs, tags, notes…", style: { width: "340px", maxWidth: "100%" }, "aria-label": "Search cases", oninput: () => { clearTimeout(timer); timer = setTimeout(() => { q = search.value; offset = 0; load(); }, 250); } });
  fill(root, h("main", null, h("div", { class: "row", style: { marginBottom: "12px" } }, h("h1", { style: { margin: 0 } }, "Cases"), search,
    chips([["", "All"], ...STATUS], status, (v) => { status = v; offset = 0; load(); }),
    select([["", "Everyone's"], ["me", "Mine"]], "", (v) => { mine = v === "me"; offset = 0; load(); }, { "aria-label": "Owner" }),
    h("button", { type: "button", class: "primary right", onclick: () => newCase() }, "New case")), body));

  async function load() {
    try {
      const r = await get("/api/cases", { q, status, owner: mine ? session.user : "", limit, offset });
      if (!r.total) {
        fill(body, h("div", { class: "drop" }, q || status || mine ? "No case matches." : [h("p", null, h("b", null, "No cases yet.")), h("p", null, "A case holds everything about one problem: the files, what the tools found, and your team's notes."), h("button", { type: "button", class: "primary", onclick: () => newCase() }, "Create the first case")]));
        return;
      }
      fill(body, h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", { class: "data" },
        h("thead", null, h("tr", null, ["#", "Title", "System", "Status", "Findings", "Files", "Notes", "Owner", "Last change"].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
        h("tbody", null, r.cases.map((c) => h("tr", { class: "click", onclick: (e) => { if (e.target.tagName !== "A") go(`/case/${c.id}`); } },
          h("td", { class: "muted" }, c.id),
          h("td", { class: "wrap" }, h("a", { href: `#/case/${c.id}` }, h("b", null, c.title)), c.sr ? h("span", { class: "muted small" }, `  SR ${c.sr}`) : null, " ", c.tags.map((t) => h("span", { class: "tag" }, t))),
          h("td", null, c.system || ""), h("td", null, statusTag(c.status)),
          h("td", { class: "nowrap" }, c.critical ? h("span", { class: "sev critical" }, num(c.critical)) : null, " ", c.warning ? h("span", { class: "sev warning" }, num(c.warning)) : null, !c.critical && !c.warning ? h("span", { class: "muted" }, c.files ? "none" : "–") : null),
          h("td", { class: "nowrap" }, c.files ? `${num(c.files)} (${bytes(c.bytes)})` : "–"), h("td", null, c.notes || "–"), h("td", null, c.owner), h("td", { class: "nowrap" }, when(c.updated_at)))))))),
        r.total > limit ? h("div", { class: "pager" }, `${num(offset + 1)}–${num(Math.min(offset + limit, r.total))} of ${num(r.total)}`,
          h("button", { type: "button", class: "small", disabled: !offset, onclick: () => { offset -= limit; load(); } }, "‹ Previous"),
          h("button", { type: "button", class: "small", disabled: offset + limit >= r.total, onclick: () => { offset += limit; load(); } }, "Next ›")) : null);
    } catch (e) { fill(body, errorBox(e)); }
  }
  await load();
}
