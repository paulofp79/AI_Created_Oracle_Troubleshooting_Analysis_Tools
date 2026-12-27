// Charts. Every chart shows one unit, draws at most eight coloured lines, and lets you drag across it to
// choose the time window for the whole case (double-click goes back to the whole capture).
import { css, clock, h, num, span, withUnit } from "./ui.js";

const E = () => window.echarts;
const live = new Set();
const slots = () => [1, 2, 3, 4, 5, 6, 7, 8].map((i) => css(`--s${i}`));
export const color = (i) => slots()[i % 8];
export const MAX_LINES = 8;

const resizer = new ResizeObserver((list) => { for (const e of list) e.target._chart?.resize(); });
// Charts outside the page are released: a removed element never comes back.
function sweep() { for (const c of live) if (!c.el.isConnected) { resizer.unobserve(c.el); c.chart.dispose(); live.delete(c); } }
export function redrawAll() { for (const c of live) c.draw(); }

export function mount(el, build) {
  let chart = el._chart;
  if (!chart) {
    sweep();
    chart = E().init(el, null, { useUTC: true });
    el._chart = chart;
    resizer.observe(el);
    el._entry = { el, chart, draw: () => {} };
    live.add(el._entry);
  }
  el._entry.draw = () => chart.setOption(build(), { notMerge: true });
  el._entry.draw();
  return chart;
}

const axisText = () => ({ color: css("--ink-2"), fontSize: 11 });
function timeLabel(from, to) {
  const long = to - from > 36 * 3600e3, fine = to - from < 5 * 60e3;
  return (ms) => (long ? `${clock(ms, "date").slice(5)} ${clock(ms, "min")}` : clock(ms, fine ? "time" : "min"));
}
export const tipBox = () => ({ backgroundColor: css("--surface"), borderColor: css("--border"), borderWidth: 1, padding: [6, 10], textStyle: { color: css("--ink"), fontSize: 12.5 }, confine: true, extraCssText: "box-shadow:0 4px 14px rgba(0,0,0,.18);max-width:460px" });

const compact = (unit) => (v) => {
  if (unit === "bytes" || unit === "B/s") return withUnit(v, "bytes") + (unit === "B/s" ? "/s" : "");
  const a = Math.abs(v);
  return a >= 1e9 ? `${+(v / 1e9).toPrecision(3)}G` : a >= 1e6 ? `${+(v / 1e6).toPrecision(3)}M` : a >= 1e4 ? `${+(v / 1e3).toPrecision(3)}k` : num(v);
};

// index of the last sample at or before x (or the first one)
function at(t, x) {
  let a = 0, b = t.length - 1;
  while (a < b) { const m = (a + b + 1) >> 1; if (t[m] <= x) a = m; else b = m - 1; }
  if (a + 1 < t.length && Math.abs(t[a + 1] - x) < Math.abs(t[a] - x)) a += 1;
  return a;
}

/* lines: [{name, unit, t, v, slot}]
   opts: {stack, refs: [{v, label}], bands: [[from, to, severity]], range: [from, to], zero, onSelect(from, to), onReset()} */
export function lineChart(el, lines, opts = {}) {
  const unit = lines[0]?.unit || "";
  const [from, to] = opts.range || [Math.min(...lines.map((l) => l.t[0])), Math.max(...lines.map((l) => l.t[l.t.length - 1]))];
  const chart = mount(el, () => {
    const pal = slots(), refs = opts.refs || [];
    const top = Math.max(...lines.map((l) => l.v.reduce((m, x) => (x !== null && x > m ? x : m), -Infinity)));
    return {
      animation: false,
      grid: { left: 8, right: 14, top: 14, bottom: 4, containLabel: true },
      xAxis: { type: "time", min: from, max: to, axisLabel: { ...axisText(), formatter: timeLabel(from, to), hideOverlap: true }, axisLine: { lineStyle: { color: css("--axis") } }, axisTick: { show: false }, splitLine: { show: false } },
      yAxis: { type: "value", scale: opts.zero === false, min: opts.zero === false ? undefined : (v) => Math.min(0, v.min), ...(unit === "%" && top <= 100 && top > 60 ? { max: 100, interval: 20 } : {}),
        axisLabel: { ...axisText(), formatter: compact(unit) }, splitLine: { lineStyle: { color: css("--grid") } }, axisLine: { show: false }, splitNumber: 4 },
      tooltip: { ...tipBox(), trigger: "axis", axisPointer: { type: "line", lineStyle: { color: css("--axis") } },
        formatter: (params) => {
          const x = params[0].axisValue;
          const rows = lines.map((l) => { const i = at(l.t, x); return { l, v: l.v[i], t: l.t[i] }; });
          const seen = rows.filter((r) => r.v !== null && Math.abs(r.t - x) <= Math.max((to - from) / 50, 1000));
          const total = opts.stack ? seen.reduce((s, r) => s + r.v, 0) : null;
          if (!opts.stack) seen.sort((a, b) => b.v - a.v);
          return h("div", { class: "tip" }, h("b", null, clock(x)), seen.length ? null : h("div", null, "No sample here"),
            seen.map((r) => h("div", { style: { display: "flex", alignItems: "center", gap: "8px" } },
              h("span", { style: { width: "12px", height: "3px", borderRadius: "2px", flexShrink: 0, background: pal[r.l.slot % 8] } }),
              h("b", null, withUnit(r.v, unit)), h("span", { style: { color: css("--ink-2"), overflow: "hidden", textOverflow: "ellipsis" } }, r.l.name))),
            total !== null ? h("div", null, h("b", null, withUnit(total, unit)), " total") : null);
        } },
      series: lines.map((l, i) => ({
        type: "line", name: l.name, data: l.t.map((t, k) => [t, l.v[k]]), showSymbol: l.t.length < 3, symbolSize: 8, stack: opts.stack ? "all" : undefined,
        lineStyle: { width: opts.stack ? 1 : l.t.length > 600 ? 1.2 : 2, color: pal[l.slot % 8] }, itemStyle: { color: pal[l.slot % 8] },
        areaStyle: opts.stack ? { color: pal[l.slot % 8], opacity: 0.75 } : undefined, emphasis: { disabled: true }, connectNulls: false, z: 3,
        markLine: i === 0 && refs.length ? { silent: true, symbol: "none", animation: false, data: refs.filter((r) => r.v <= top * 4 || r.always).map((r) => ({ yAxis: r.v, label: { formatter: r.label, position: "insideStartTop", color: css("--ink-2"), fontSize: 11 }, lineStyle: { color: css("--ink-2"), type: [4, 4], width: 1 } })) } : undefined,
        markArea: i === 0 && opts.bands?.length ? { silent: true, animation: false, data: opts.bands.map(([a, b, s]) => { const pad = (to - from) / 800; return [{ xAxis: a - pad, itemStyle: { color: css(s === "critical" ? "--critical" : "--s4"), opacity: 0.1 } }, { xAxis: b + pad }]; }) } : undefined,
      })),
    };
  });
  if (opts.onSelect) brush(el, chart, opts);
  else el._brush = null;
  return chart;
}

// Drag to choose a window. The handlers are attached once and read the newest options.
function brush(el, chart, opts) {
  const first = !el._brush;
  el._brush = opts;
  if (!first) return;
  const zr = chart.getZr();
  let start = null, box = null;
  const inside = (x) => { const w = chart.getModel().getComponent("grid").coordinateSystem.getRect(); return [Math.min(Math.max(x, w.x), w.x + w.width), w]; };
  zr.on("mousedown", (e) => { if (!el._brush || !chart.containPixel("grid", [e.offsetX, e.offsetY])) return; start = e.offsetX; e.event.preventDefault?.();
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up); });
  zr.on("dblclick", () => el._brush?.onReset?.());
  zr.setCursorStyle("crosshair");
  zr.on("mousemove", () => zr.setCursorStyle("crosshair"));
  function move(e) {
    const [x, w] = inside(e.clientX - el.getBoundingClientRect().left);
    if (!box) { if (Math.abs(x - start) < 4) return; box = h("div", { class: "brush" }); el.append(box); }
    Object.assign(box.style, { left: `${Math.min(x, start)}px`, width: `${Math.abs(x - start)}px`, top: `${w.y}px`, height: `${w.height}px` });
  }
  function up(e) {
    window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
    const [x] = inside(e.clientX - el.getBoundingClientRect().left);
    if (box) {
      box.remove(); box = null;
      const [a, b] = [Math.min(start, x), Math.max(start, x)].map((p) => Math.round(chart.convertFromPixel({ xAxisIndex: 0 }, p)));
      if (b - a > 1000) el._brush.onSelect(a, b);
    }
    start = null;
  }
}

const HEAT = [0, 1, 2, 3, 4, 5, 6];
export function heatChart(el, data, { onRow, limits } = {}) {
  const names = data.rows.map((r) => r.name).reverse(), rows = [...data.rows].reverse();
  const cells = [];
  let max = 0;
  rows.forEach((r, y) => r.v.forEach((v, x) => { if (v !== null) { cells.push([x, y, v]); if (v > max) max = v; } }));
  if (data.unit === "%" && max <= 100) max = 100;
  else if (data.cap) max = data.cap;
  else if (limits?.length) max = Math.max(max, limits[0]);
  el.style.height = `${Math.max(90, 46 + rows.length * (rows.length > 60 ? 9 : 17))}px`;
  const label = timeLabel(data.x[0], data.x[data.x.length - 1] + data.width);
  const chart = mount(el, () => ({
    animation: false,
    grid: { left: 8, right: 14, top: 6, bottom: 4, containLabel: true },
    xAxis: { type: "category", data: data.x.map(label), axisLabel: { ...axisText(), hideOverlap: true, interval: Math.max(0, Math.ceil(data.x.length / 14) - 1) }, axisTick: { show: false }, axisLine: { show: false } },
    yAxis: { type: "category", data: names, axisLabel: { ...axisText(), width: 180, overflow: "truncate", interval: rows.length > 60 ? "auto" : 0 }, axisTick: { show: false }, axisLine: { show: false } },
    visualMap: { show: false, min: 0, max: max || 1, inRange: { color: HEAT.map((i) => css(`--heat-${i}`)) } },
    tooltip: { ...tipBox(), formatter: (p) => h("div", { class: "tip" }, h("b", null, withUnit(p.value[2], data.unit)), ` ${names[p.value[1]]}`, h("div", { style: { color: css("--ink-2") } }, `highest from ${span(data.x[p.value[0]], data.x[p.value[0]] + data.width)}`)) },
    series: [{ type: "heatmap", data: cells, progressive: 0, itemStyle: { borderColor: css("--surface"), borderWidth: rows.length > 60 || data.x.length > 120 ? 0.3 : 1 }, emphasis: { itemStyle: { borderColor: css("--ink"), borderWidth: 1 } } }],
  }));
  chart.off("click");
  if (onRow) chart.on("click", (p) => onRow(rows[p.value[1]]));
  return [max, data.cap && max === data.cap];
}
export const heatKey = ([max, over], unit) => h("span", { class: "sub row", style: { gap: "6px" } }, "0", h("span", { style: { width: "110px", height: "9px", borderRadius: "2px", background: `linear-gradient(90deg, ${HEAT.map((i) => `var(--heat-${i})`).join(",")})` } }), withUnit(max, unit) + (over ? " and more" : ""));
