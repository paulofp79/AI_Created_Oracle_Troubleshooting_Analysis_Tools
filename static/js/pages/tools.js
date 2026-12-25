// The list of tools, and the help page.
import { get, post } from "../api.js";
import { card, fill, h } from "../ui.js";
import { go, title } from "../app.js";

export async function catalogue(root) {
  title("Tools");
  const { tools, groups } = await get("/api/tools");
  const start = async (t) => { const c = await post("/api/cases", { title: `${t.title}, ${new Date().toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` }); go(`/case/${c.id}/${t.repository ? "repo" : "files"}`); };
  fill(root, h("main", null, h("h1", null, "Tools"), h("p", { class: "muted" }, "Add files to a case and the right tools run by themselves. To look at one file only, start here: a new case opens, ready for the file."),
    groups.map((g) => { const list = tools.filter((t) => t.group === g); return list.length ? [h("h2", { style: { fontSize: "15px", margin: "16px 0 8px" } }, g), h("div", { class: "toolgrid" }, list.map((t) => h("section", { class: "card" }, h("h3", null, t.title), h("div", { class: "muted small grow" }, t.summary), h("div", { class: "small" }, t.accepts),
      h("div", { style: { marginTop: "6px" } }, t.link ? h("a", { href: t.link }, h("button", { type: "button", class: "small" }, "Open")) : h("button", { type: "button", class: "small", onclick: () => start(t) }, "New case with this tool")))))] : null; })));
}

export async function help(root) {
  title("Help");
  const { limits } = await get("/api/tools");
  const p = (...x) => h("p", null, x);
  fill(root, h("main", { class: "help" }, h("h1", null, "Help"),
    card("How to work on a problem", null, h("ol", null,
      h("li", null, "Create a case and drop in everything you have: the ExaWatcher bundle of each node and cell, alert logs, listener logs, cell metrics."),
      h("li", null, "If the database, or a repository with its AWR data, can be reached from this server, open the AWR repository tab. The period of the files is filled in for you."),
      h("li", null, "Open the Overview. The timeline shows when each tool saw a problem. Marks above each other happened together."),
      h("li", null, "Drag across the timeline or any chart to choose a time window. Every chart, table and comparison of the case follows it."),
      h("li", null, "Read “What changed most”: it compares the window with the rest of the capture, over every metric of every tool."),
      h("li", null, "Write notes as you go, mark the finding that is the cause, and write the conclusion under Edit."),
      h("li", null, "Choose Report to get the case as one HTML file, for a service request or for people without a login."))),
    card("What the numbers mean", null, [
      p("Times are the clock written in the files. They are never converted to your time zone. If one file uses another zone than the rest (cells often log in UTC), open that tool, choose Options and set a clock shift."),
      p("Charts show the lowest and the highest sample of every step, so a one-second spike stays visible over a whole day. The CSV button gives every sample."),
      p("A gap in a line means there is no data. It is never drawn as zero."),
      p("Counters that only grow are shown as the increase per interval. When a counter restarts, that interval is left out.")]),
    card("Limits", "A finding needs a metric to stay past its limit for several samples in a row.", h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("thead", null, h("tr", null, ["Tool", "Metric", "Warning", "Critical", "Why"].map((x) => h("th", { class: "plain", scope: "col" }, x)))),
      h("tbody", null, (limits || []).map((l) => h("tr", null, l.map((x, i) => h("td", { class: i === 4 ? "wrap" : "" }, x)))))))),
    card("AWR", null, [p("Every AWR value is the difference between two snapshots, so a point in a chart covers the interval that ends there. An interval in which an instance restarted has no value."),
      p("The average wait comes from the counters of DBA_HIST_SYSTEM_EVENT. Active session history shows who waited, when and for which SQL, but its samples say nothing about the usual length of a wait."),
      p("The page needs a database user that can read the DBA_HIST views, such as one with SELECT_CATALOG_ROLE, and the Oracle Diagnostics Pack licence.")]),
    card("Privacy", null, [p("Files stay on this server, in the case they were added to. Everyone with a login can open every case. Deleting a case deletes its files and results."),
      p("Passwords of databases are kept in memory until you log out or disconnect. They are never stored. The results of AWR analyses are kept in the case.")])));
}
