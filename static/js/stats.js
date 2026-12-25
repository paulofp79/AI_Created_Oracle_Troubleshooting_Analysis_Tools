// Numbers of the RDS probe page. No browser needed: tested in tests/stats.test.mjs.
export function statistics(values) {
  if (!values.length) return { count: 0, mean: null, p95: null, max: null };
  const v = [...values].sort((a, b) => a - b);
  return { count: v.length, mean: v.reduce((a, b) => a + b, 0) / v.length, p95: v[Math.ceil(v.length * 0.95) - 1], max: v[v.length - 1] };
}
// rows: [route, queue, µs]. One entry per direction; the mean counts every probe once.
export function byRoute(rows, queue = null) {
  const routes = new Map();
  for (const [r, q, us] of rows) if (queue === null || q === queue) { if (!routes.has(r)) routes.set(r, []); routes.get(r).push(us); }
  return [...routes].map(([route, values]) => ({ route, values, ...statistics(values) }));
}
