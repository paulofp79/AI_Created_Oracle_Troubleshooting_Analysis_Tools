// RDS probe network: which node or cell answers slowly from here, sample by sample.
import { get } from "../api.js";
import { card, clock, css, empty, errorBox, fill, h, num, select } from "../ui.js";
import { mount, tipBox } from "../charts.js";
import { byRoute, statistics } from "../stats.js";
import { registerCard } from "./tool.js";

const byIp = (a, b) => a.localeCompare(b, undefined, { numeric: true });

function save(name, rows) {
  const cell = (v) => `"${String(v).replace(/^[=+@-]/, "'$&").replace(/"/g, '""')}"`;
  const url = URL.createObjectURL(new Blob([rows.map((r) => r.map(cell).join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" }));
  const a = h("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function rdsNet(c, env) {
  const box = h("div", null, empty("Loading the probes…"));
  get(`/api/runs/${env.run.id}/extra/probes`).then((d) => build(box, d, env)).catch((e) => fill(box, errorBox(e)));
  return card(c.title, c.sub, box);
}

function build(box, d, env) {
  const { ctx } = env;
  let queue = null, metric = "p95", limit = 24, mark = 500, focus = null, i = 0, frames = [], timer = null;
  const diagram = h("div", { class: "chart", style: { height: "460px" }, role: "img", "aria-label": "Probe paths between IP addresses" }), matrix = h("div", { class: "chart" });
  const list = h("div", { class: "routes" }), title = h("b"), about = h("div", { class: "muted small" }), legend = h("div", { class: "legend" });
  const slider = h("input", { type: "range", min: 0, max: 0, value: 0, "aria-label": "Sample", class: "grow", oninput: () => { stop(); go(Number(slider.value)); } });
  const button = (text, label, fn) => h("button", { type: "button", "aria-label": label, title: label, onclick: fn }, text);
  const play = button("▶", "Play", () => (timer ? stop() : start())), clear = button("Show all", "Show every address again", () => { focus = null; draw(); });
  const time = h("button", { type: "button", class: "linkbtn mono", title: "Show every chart around this time", onclick: () => frames[i] && ctx.around(frames[i].t) });

  const nameOf = (r) => d.routes[r].join(" → ");
  const tone = (us) => css(us >= mark ? "--critical" : us >= mark / 2 ? "--s4" : "--ok");
  const inFocus = (r) => !focus || (focus.route !== undefined ? r === focus.route : d.routes[r].includes(focus.ip));
  const routesOf = (frame) => byRoute(frame.rows, queue).filter((x) => inFocus(x.route)).sort((a, b) => b[metric] - a[metric] || a.route - b.route);
  function stop() { clearInterval(timer); timer = null; play.textContent = "▶"; play.title = "Play"; }
  function start() {
    if (i >= frames.length - 1) go(0);
    play.textContent = "❚❚"; play.title = "Pause";
    timer = setInterval(() => { if (!box.isConnected || document.hidden || i >= frames.length - 1) stop(); else go(i + 1); }, 900);
  }
  function go(n) { i = Math.max(0, Math.min(frames.length - 1, n)); draw(); }
  function pick(next) { stop(); focus = focus && focus.ip === next.ip && focus.route === next.route ? null : next; draw(); }

  function cut() {                                           // the frames inside the chosen window
    stop();
    const t = frames[i]?.t;
    frames = d.times.map((x, k) => ({ t: x, rows: d.rows[k] })).filter((f) => !ctx.win || (f.t >= ctx.win[0] && f.t <= ctx.win[1]));
    i = Math.max(0, frames.findIndex((f) => f.t >= t));
    if (t === undefined && frames.length) {                  // open on the worst sample
      let worst = -1;
      frames.forEach((f, k) => { const v = statistics(f.rows.map((r) => r[2])).p95; if (v > worst) { worst = v; i = k; } });
    }
    slider.max = Math.max(0, frames.length - 1);
  }
  const tip = (x) => h("div", { class: "tip" }, h("b", null, nameOf(x.route)), h("div", null, `mean ${num(x.mean)} µs, p95 ${num(x.p95)} µs, highest ${num(x.max)} µs`), h("div", { style: { color: css("--ink-2") } }, `${x.count} probe${x.count === 1 ? "" : "s"}`));

  function draw() {
    if (!frames.length) { fill(list, empty("No probes in this window.")); diagram._chart?.clear(); matrix._chart?.clear(); return; }
    const frame = frames[i], routes = routesOf(frame), shown = limit ? routes.slice(0, limit) : routes, s = statistics(routes.flatMap((x) => x.values));
    slider.value = i;
    time.textContent = clock(frame.t);
    title.textContent = focus ? (focus.ip || nameOf(focus.route)) : "All routes";
    about.textContent = `${num(s.count)} probes on ${num(routes.length)} routes: mean ${num(s.mean)} µs, 95th percentile ${num(s.p95)} µs, highest ${num(s.max)} µs. ${shown.length < routes.length ? `The ${shown.length} slowest are drawn.` : ""}`;
    clear.hidden = !focus;
    fill(legend, [["--ok", `below ${num(mark / 2)} µs`], ["--s4", `${num(mark / 2)} to ${num(mark)} µs`], ["--critical", `${num(mark)} µs and more`]].map(([v, t]) => h("span", { class: "row", style: { gap: "6px" } }, h("i", { class: "sw", style: { background: `var(${v})` } }), t)));
    const max = Math.max(1, ...routes.map((x) => x[metric]));
    fill(list, routes.map((x) => h("button", { type: "button", "aria-pressed": String(focus?.route === x.route), onclick: () => pick({ route: x.route }) },
      h("span", { class: "mono small" }, nameOf(x.route)), h("b", null, `${num(x[metric])} µs`), h("span", { class: "bar" }, h("i", { style: { width: `${(100 * x[metric]) / max}%`, background: tone(x[metric]) } })))));
    drawDiagram(shown);
    drawMatrix(routes);
  }

  function drawDiagram(routes) {
    const sources = new Set(routes.map((x) => d.routes[x.route][0])), nodes = [...new Set(routes.flatMap((x) => d.routes[x.route]))].sort(byIp);
    // sources in the middle, everything they probe around them
    const inner = [...sources].sort(byIp), outer = nodes.filter((n) => !sources.has(n)), pos = new Map();
    const ring = (names, r, turn) => names.forEach((n, k) => { const a = -Math.PI / 2 + turn + (2 * Math.PI * k) / names.length; pos.set(n, names.length === 1 && r < 20 ? [50, 50] : [50 + r * Math.cos(a), 50 + r * Math.sin(a)]); });
    if (outer.length) { ring(inner, 13, 0); ring(outer, 40, 0.05); } else ring(inner, 36, 0);
    const max = Math.max(1, ...routes.map((x) => x[metric]));
    const chart = mount(diagram, () => ({
      animation: false, grid: { left: 40, right: 40, top: 14, bottom: 14 },
      xAxis: { type: "value", min: 0, max: 100, show: false }, yAxis: { type: "value", min: 0, max: 100, show: false },
      tooltip: { ...tipBox(), formatter: (p) => (p.data.x ? tip(p.data.x) : h("div", { class: "tip" }, h("b", null, p.data.ip), h("div", null, "Click to show only this address"))) },
      series: [
        { type: "lines", coordinateSystem: "cartesian2d", z: 2, symbol: ["none", "arrow"], symbolSize: 7, lineStyle: { curveness: 0.1, opacity: 0.75 }, emphasis: { lineStyle: { opacity: 1 } },
          data: routes.map((x) => ({ x, coords: d.routes[x.route].map((n) => pos.get(n)), lineStyle: { color: tone(x[metric]), width: 1 + 4 * Math.sqrt(x[metric] / max) } })) },
        { type: "scatter", z: 3, data: nodes.map((ip) => ({ ip, value: pos.get(ip), symbolSize: sources.has(ip) ? 20 : 12, itemStyle: { color: css(sources.has(ip) ? "--s1" : "--ink-2"), borderColor: css("--surface"), borderWidth: 2 },
          label: { show: nodes.length <= 40 || sources.has(ip), formatter: ip, fontSize: 11, color: css("--ink-2"), textBorderColor: css("--surface"), textBorderWidth: 3, position: pos.get(ip)[0] < 45 ? "left" : pos.get(ip)[0] > 55 ? "right" : pos.get(ip)[1] > 50 ? "top" : "bottom" } })) }],
    }));
    chart.off("click");
    chart.on("click", (p) => pick(p.data.x ? { route: p.data.x.route } : { ip: p.data.ip }));
  }

  function drawMatrix(routes) {                              // the axes stay the same while it plays
    const seen = new Set(frames.flatMap((f) => f.rows.map((r) => r[0]))), all = [...seen].filter(inFocus).map((r) => d.routes[r]);
    const from = [...new Set(all.map((r) => r[0]))].sort(byIp), to = [...new Set(all.map((r) => r[1]))].sort(byIp);
    matrix.style.height = `${90 + Math.max(from.length, 1) * 22}px`;
    const text = { color: css("--ink-2"), fontSize: 10.5 };
    const chart = mount(matrix, () => ({
      animation: false, grid: { left: 8, right: 14, top: 6, bottom: 4, containLabel: true }, tooltip: { ...tipBox(), formatter: (p) => tip(p.data.x) },
      xAxis: { type: "category", data: to, axisLabel: { ...text, rotate: 60, interval: 0, formatter: (v) => (to.length > 30 ? v.split(".").slice(-2).join(".") : v) }, axisTick: { show: false }, axisLine: { show: false } },
      yAxis: { type: "category", data: from, inverse: true, axisLabel: text, axisTick: { show: false }, axisLine: { show: false } },
      series: [{ type: "heatmap", data: routes.map((x) => { const [a, b] = d.routes[x.route]; return { x, value: [to.indexOf(b), from.indexOf(a), x[metric]], itemStyle: { color: tone(x[metric]) } }; }), itemStyle: { borderColor: css("--surface"), borderWidth: 2 } }],
      visualMap: { show: false, min: 0, max: 1, inRange: { opacity: 1 }, seriesIndex: [] },
    }));
    chart.off("click");
    chart.on("click", (p) => pick({ route: p.data.x.route }));
  }

  function csv() {
    const rows = [["time", "from", "to", "queue", "probes", "mean_us", "p95_us", "max_us"]];
    for (const f of frames) for (const x of routesOf(f)) rows.push([clock(f.t), ...d.routes[x.route], queue === null ? "all" : d.queues[queue], x.count, x.mean, x.p95, x.max]);
    save("rds-probes.csv", rows);
  }
  const redo = (fn) => (v) => { fn(v); draw(); };
  fill(box,
    h("div", { class: "row" }, button("◀", "Previous sample", () => { stop(); go(i - 1); }), play, button("▶|", "Next sample", () => { stop(); go(i + 1); }), slider, time),
    h("div", { class: "row", style: { margin: "10px 0" } },
      h("label", null, "Queue", select([["", "All"], ...d.queues.map((q, k) => [String(k), q])], "", redo((v) => { queue = v === "" ? null : Number(v); }))),
      h("label", null, "Latency", select([["mean", "Mean"], ["p95", "95th percentile"], ["max", "Highest"]], metric, redo((v) => { metric = v; }))),
      h("label", null, "Drawn", select([["12", "12 slowest"], ["24", "24 slowest"], ["48", "48 slowest"], ["0", "All"]], String(limit), redo((v) => { limit = Number(v); }))),
      h("label", null, "Slow from (µs)", h("input", { type: "number", min: 1, step: 50, value: mark, style: { width: "90px" }, onchange: (e) => { mark = Math.max(1, Number(e.target.value) || 500); draw(); } })),
      clear, h("button", { type: "button", class: "small", onclick: csv }, "CSV")),
    h("div", null, title), about,
    h("div", { class: "netgrid" }, h("div", null, diagram, legend), list), h("div", { class: "muted small", style: { marginTop: "12px" } }, "From (rows) to (columns). An empty cell was not measured."), matrix);
  cut(); draw();
  ctx.onWin(() => { if (box.isConnected) { cut(); draw(); } });
}

registerCard("rdsnet", rdsNet);
