// Users, the audit log, and your own login.
import { del, get, isAdmin, post, put, session } from "../api.js";
import { card, confirm, errorBox, fail, field, fill, h, modal, num, select, toast, when } from "../ui.js";
import { title } from "../app.js";

const ROLES = [["operator", "Operator"], ["admin", "Admin"]];

export async function users(root) {
  title("Users");
  const box = h("div");
  fill(root, h("main", null, h("div", { class: "row", style: { marginBottom: "12px" } }, h("h1", { style: { margin: 0 } }, "Users"), h("button", { type: "button", class: "primary right", onclick: create }, "New user")), box));
  function create() {
    const u = h("input", { type: "text", required: true, maxlength: 64, autocomplete: "off", autofocus: true }), p = h("input", { type: "password", required: true, autocomplete: "new-password" }), r = select(ROLES, "operator", null);
    modal("New user", [field("User name", u), field("First password", p, "At least 10 characters. The person can change it on their account page."), field("Role", r, "Admins manage users and can delete any case.")],
      (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Create user")], { onsubmit: async (close) => { await post("/api/users", { username: u.value.trim(), password: p.value, role: r.value }); close(); load(); } });
  }
  function reset(name) {
    const p = h("input", { type: "password", required: true, autocomplete: "new-password", autofocus: true });
    modal(`New password for ${name}`, field("Password", p, "Sessions of this user end."), (close) => [h("button", { type: "button", onclick: close }, "Cancel"), h("button", { type: "submit", class: "primary" }, "Set password")],
      { onsubmit: async (close) => { await put(`/api/users/${encodeURIComponent(name)}`, { password: p.value }); close(); toast("Password set"); } });
  }
  async function load() {
    try {
      const r = await get("/api/users");
      fill(box, h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, h("tr", null, ["User", "Role", "Created", ""].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
        h("tbody", null, r.users.map((u) => h("tr", null, h("td", null, h("b", null, u.username), u.username === session.user ? h("span", { class: "muted" }, " (you)") : null),
          h("td", null, select(ROLES, u.role, async (v) => { try { await put(`/api/users/${encodeURIComponent(u.username)}`, { role: v }); toast("Role changed"); } catch (e) { fail(e); } load(); }, { "aria-label": `Role of ${u.username}` })),
          h("td", { class: "nowrap" }, when(u.created_at)), h("td", null, h("button", { type: "button", class: "small", onclick: () => reset(u.username) }, "Set password"), " ",
            u.username === session.user ? null : h("button", { type: "button", class: "small danger", onclick: () => confirm("Delete this user?", `${u.username} can no longer log in. Their cases and notes stay.`, "Delete user", async () => { await del(`/api/users/${encodeURIComponent(u.username)}`); load(); }) }, "Delete")))))))));
    } catch (e) { fill(box, errorBox(e)); }
  }
  await load();
}

export async function audit(root) {
  title("Audit log");
  const limit = 100, box = h("div");
  let offset = 0, action = "", actor = "", timer;
  const who = h("input", { type: "search", placeholder: "User", "aria-label": "User", oninput: () => { clearTimeout(timer); timer = setTimeout(() => { actor = who.value; offset = 0; load(); }, 250); } }), what = h("span");
  fill(root, h("main", null, h("div", { class: "row", style: { marginBottom: "12px" } }, h("h1", { style: { margin: 0 } }, "Audit log"), who, what), box));
  async function load() {
    try {
      const r = await get("/api/audit", { limit, offset, action, actor });
      fill(what, select([["", "Every action"], ...r.actions.map((a) => [a, a.replace(/_/g, " ")])], action, (v) => { action = v; offset = 0; load(); }, { "aria-label": "Action" }));
      fill(box, h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, h("tr", null, ["When", "User", "Action", "Case", "Details"].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
        h("tbody", null, r.entries.map((e) => h("tr", null, h("td", { class: "nowrap" }, when(e.at)), h("td", null, e.actor), h("td", null, e.action.replace(/_/g, " ")), h("td", null, e.case_id ? h("a", { href: `#/case/${e.case_id}` }, `#${e.case_id}`) : ""), h("td", { class: "wrap muted" }, e.params ? Object.entries(e.params).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join("; ") : "")))))),
      h("div", { class: "pager" }, r.total ? `${num(offset + 1)}–${num(Math.min(offset + limit, r.total))} of ${num(r.total)}` : "No entries.", h("button", { type: "button", class: "small", disabled: !offset, onclick: () => { offset -= limit; load(); } }, "‹ Newer"), h("button", { type: "button", class: "small", disabled: offset + limit >= r.total, onclick: () => { offset += limit; load(); } }, "Older ›"))));
    } catch (e) { fill(box, errorBox(e)); }
  }
  await load();
}

export async function account(root) {
  title("Account");
  const cur = h("input", { type: "password", autocomplete: "current-password", required: true }), p1 = h("input", { type: "password", autocomplete: "new-password", required: true }), p2 = h("input", { type: "password", autocomplete: "new-password", required: true });
  const msg = h("p", { class: "bad", role: "alert" });
  fill(root, h("main", null, h("form", { class: "card signin", style: { marginTop: "4vh" }, onsubmit: async (e) => {
    e.preventDefault(); msg.textContent = "";
    if (p1.value !== p2.value) { msg.textContent = "The two new passwords are not the same."; return; }
    try { const r = await post("/api/auth/password", { current: cur.value, new: p1.value }); cur.value = p1.value = p2.value = ""; toast(`Password changed${r.other_sessions_ended ? `; ${r.other_sessions_ended} other session(s) ended` : ""}`); } catch (x) { msg.textContent = x.message; }
  } }, h("h2", null, session.user), h("p", { class: "muted" }, isAdmin() ? "Admin: manages users and can delete any case." : "Operator: works on every case and deletes own cases."), h("h3", null, "Change password"), field("Current password", cur), field("New password", p1, "At least 10 characters."), field("New password again", p2), msg, h("button", { type: "submit", class: "primary" }, "Change password"))));
}
