const test = require("node:test");
const assert = require("node:assert");
const F = require("../../morning_brief/static/fold.js");

const memory = (data = {}) => ({ getItem: (k) => (k in data ? data[k] : null), setItem: (k, v) => { data[k] = v; }, data });
const throwing = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
const win = (key, open) => ({ dataset: { fold: key }, open });
const root = (wins) => ({ querySelectorAll: () => wins });

test("read returns null for unknown values and when storage throws", () => {
  assert.strictEqual(F.read(memory({ "fold:a": "banana" }), "a"), null);
  assert.strictEqual(F.read(memory(), "a"), null);
  assert.strictEqual(F.read(throwing, "a"), null);
  assert.strictEqual(F.read(memory({ "fold:a": "open" }), "a"), "open");
});

test("write swallows a throwing storage and stores open/closed", () => {
  F.write(throwing, "a", true);
  const m = memory();
  F.write(m, "a", false);
  F.write(m, "b", true);
  assert.deepStrictEqual(m.data, { "fold:a": "closed", "fold:b": "open" });
});

test("decide: stored beats rendered in both directions, null falls back to rendered", () => {
  assert.strictEqual(F.decide("closed", true), false);
  assert.strictEqual(F.decide("open", false), true);
  assert.strictEqual(F.decide(null, true), true);
  assert.strictEqual(F.decide(null, false), false);
});

test("applyAll folds a window the user folded even when the server rendered it open (attention)", () => {
  const w = win("today", true);
  F.applyAll(root([w]), memory({ "fold:today": "closed" }));
  assert.strictEqual(w.open, false);
});

test("applyAll opens a stored-open window the server rendered closed", () => {
  const w = win("house", false);
  F.applyAll(root([w]), memory({ "fold:house": "open" }));
  assert.strictEqual(w.open, true);
});

test("applyAll leaves windows alone when nothing changes and with null storage", () => {
  const a = win("a", true), b = win("b", false);
  F.applyAll(root([a, b]), memory({ "fold:a": "open" }));
  F.applyAll(root([a, b]), null);
  assert.deepStrictEqual([a.open, b.open], [true, false]);
});

test("applyAll never writes to storage (a swap cannot overwrite the user's choice)", () => {
  const m = memory({ "fold:a": "closed" });
  const a = win("a", true);
  F.applyAll(root([a]), m);
  assert.deepStrictEqual(m.data, { "fold:a": "closed" });
});

test("onSummaryClick stores the state the click is about to produce, ignores missing storage and unkeyed windows", () => {
  const m = memory();
  F.onSummaryClick(m, win("a", true));
  F.onSummaryClick(m, win("b", false));
  assert.deepStrictEqual(m.data, { "fold:a": "closed", "fold:b": "open" });
  F.onSummaryClick(null, win("c", true));
  F.onSummaryClick(m, { dataset: {}, open: true });
  F.onSummaryClick(throwing, win("d", true));
  assert.strictEqual(Object.keys(m.data).length, 2);
});

test("applyAll survives a throwing storage", () => {
  const w = win("a", true);
  F.applyAll(root([w]), throwing);
  assert.strictEqual(w.open, true);
});

test("openTarget opens the details inside the section id and returns false for an unknown id", () => {
  const inner = { open: false };
  const section = { matches: () => false, querySelector: () => inner };
  const doc = { getElementById: (id) => (id === "today" ? section : null) };
  assert.strictEqual(F.openTarget(doc, "today"), true);
  assert.strictEqual(inner.open, true);
  assert.strictEqual(F.openTarget(doc, "nope"), false);
});
