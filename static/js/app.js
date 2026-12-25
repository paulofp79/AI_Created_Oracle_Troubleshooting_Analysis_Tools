// Start: who is logged in, the header, and which page the address asks for.
import { get, post, session, whenLoggedOut, isAdmin, ApiError } from "./api.js";
import { $, fail, field, fill, h, errorBox } from "./ui.js";
import { redrawAll } from "./charts.js";
import * as cases from "./pages/cases.js";
import * as casePage from "./pages/case.js";
import * as tools from "./pages/tools.js";
import * as admin from "./pages/admin.js";

const app = $("#app");
const NAME = "Exadata Troubleshooting Toolkit";
const NAV = [["cases", "Cases"], ["tools", "Tools"], ["help", "Help"]];
const PAGES = { cases: cases.list, case: casePage.show, tools: tools.catalogue, help: tools.help, users: admin.users, audit: admin.audit, account: admin.account };
let main, nav, leave = null, wanted = "";

export const go = (hash) => { location.hash = hash; };
export function title(text) { document.title = text ? `${text} · ${NAME}` : NAME; }

export function parse(hash = location.hash) {
  const [path, qs = ""] = hash.replace(/^#\/?/, "").split("?");
  return { parts: path.split("/").filter(Boolean).map(decodeURIComponent), q: new URLSearchParams(qs) };
}

function brand() {
  return h("a", { class: "brand", href: "#/cases" }, h("img", { src: "/icon.svg", width: 20, height: 20, alt: "" }), h("span", { class: "name" }, NAME),
    h("span", { class: "badge", title: "Version of this server" }, `v${session.version}`));
}
function themeButton() {
  const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
  const b = h("button", { type: "button", class: "ghost", onclick: () => {
    const next = dark() ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch { /* storage off */ }
    draw(); redrawAll();
  } });
  const draw = () => { b.textContent = dark() ? "☀" : "☾"; b.title = dark() ? "Use the light theme" : "Use the dark theme"; b.setAttribute("aria-label", b.title); };
  draw();
  return b;
}

function shell() {
  nav = h("nav", { class: "nav", "aria-label": "Pages" });
  main = h("div");
  const out = h("button", { type: "button", class: "ghost", onclick: async () => { try { await post("/api/auth/logout"); } catch { /* already gone */ } session.user = null; wanted = ""; login(); } }, "Log out");
  fill(app, h("header", { class: "top" }, brand(), nav, h("div", { class: "controls" }, h("a", { href: "#/account", title: isAdmin() ? "Admin" : "Operator" }, session.user), themeButton(), out)), main);
}

async function route() {
  if (!session.user) return;
  const { parts, q } = parse();
  const page = parts[0] || "cases";
  const items = [...NAV, ...(isAdmin() ? [["users", "Users"]] : []), ["audit", "Audit log"]];
  fill(nav, items.map(([k, label]) => h("a", { href: `#/${k}`, class: k === page || (k === "cases" && page === "case") ? "active" : "" }, label)));
  // a case keeps its shell while you move between its tabs
  if (leave && !(page === "case" && leave.stays?.(parts))) { leave.stop?.(); leave = null; }
  if (leave) { leave.move(parts, q); return; }
  const show = PAGES[page];
  title("");
  if (!show) { fill(main, h("main", null, h("div", { class: "empty" }, "There is no such page. ", h("a", { href: "#/cases" }, "Go to the cases")))); return; }
  const box = h("div");
  fill(main, box);
  window.scrollTo(0, 0);
  try { leave = (await show(box, parts, q)) || null; } catch (e) { fill(box, h("main", null, errorBox(e))); }
}

function login(message) {
  leave?.stop?.(); leave = null;
  title("Log in");
  const user = h("input", { type: "text", name: "username", autocomplete: "username", required: true, maxlength: 64 });
  const pass = h("input", { type: "password", name: "password", autocomplete: "current-password", required: true });
  const err = h("p", { class: "bad", role: "alert" }, message || "");
  const btn = h("button", { type: "submit", class: "primary" }, "Log in");
  fill(app, h("header", { class: "top" }, brand(), h("div", { class: "controls" }, themeButton())), h("main", null, h("form", { class: "card signin", onsubmit: async (e) => {
    e.preventDefault();
    btn.disabled = true;
    try { Object.assign(session, await post("/api/auth/login", { username: user.value.trim(), password: pass.value })); await begin(); } catch (x) { err.textContent = x.message; pass.value = ""; pass.focus(); } finally { btn.disabled = false; }
  } }, h("h2", null, "Log in"), field("User", user), field("Password", pass), err, btn,
    session.setup ? h("p", { class: "muted" }, "No login exists yet. On the server, run ", h("code", null, "./app.sh set-password"), ".") : h("p", { class: "muted" }, "An admin can create a login for you on the Users page."))));
  user.focus();
}

async function begin() {
  Object.assign(session, await get("/api/auth/state"));
  if (!session.user) { login(); return; }
  shell();
  if (wanted && wanted !== location.hash) { const w = wanted; wanted = ""; location.hash = w; } else route();
}

whenLoggedOut(() => { if (!session.user) return; session.user = null; wanted = location.hash; login("Your session ended. Log in again."); });
window.addEventListener("hashchange", route);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redrawAll);
window.addEventListener("unhandledrejection", (e) => fail(e.reason));
begin().catch((e) => fill(app, h("main", null, errorBox(e instanceof ApiError ? e : new Error("The page could not start. Reload it.")))));
