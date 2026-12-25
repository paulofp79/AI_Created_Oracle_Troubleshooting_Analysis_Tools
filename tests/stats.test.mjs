import { test } from "node:test";
import assert from "node:assert/strict";
import { byRoute, statistics } from "../static/js/stats.js";

test("the mean counts every probe once, p95 is nearest-rank, directions stay apart", () => {
  const rows = [[0, 0, 0], [0, 0, 10], [0, 1, 200], [1, 0, 300]];           // route 0 is a → b, route 1 is b → a
  const [there, back] = byRoute(rows);
  assert.deepEqual([there.mean, there.max, there.count], [70, 200, 3]);
  assert.equal(back.count, 1);
  assert.equal(statistics(Array.from({ length: 20 }, (_, i) => i + 1)).p95, 19);
});

test("one queue can be chosen, and nothing measured is not zero", () => {
  assert.equal(byRoute([[0, 0, 10], [0, 1, 200]], 1)[0].mean, 200);
  assert.deepEqual(byRoute([]), []);
  assert.deepEqual(statistics([]), { count: 0, mean: null, p95: null, max: null });
});
