// Reading-action gate tests. Run: node tests/js/gate_tests.mjs
import assert from "node:assert/strict";
import { createActionGate } from "../../static/js/actiongate.js";

let passed = 0, failed = 0;
function test(name, fn) { try { fn(); passed++; console.log("  ok   " + name); } catch (e) { failed++; console.log("  FAIL " + name + "\n       " + (e.stack || e)); } }

test("only one reading action runs at a time", () => {
  const gate = createActionGate();
  const spin = gate.begin("spin");
  assert.ok(spin); assert.equal(gate.busy, true); assert.equal(gate.active, "spin");
  assert.equal(gate.begin("reveal"), null);          // overlapping clicks are ignored
  assert.equal(gate.begin("spin"), null);
  assert.equal(gate.begin("another"), null);
});

test("finishing (success or failure alike) frees the controls", () => {
  const gate = createActionGate();
  gate.begin("spin").finish();
  assert.equal(gate.busy, false); assert.equal(gate.active, null);
  assert.ok(gate.begin("reveal"));
});

test("a stale handle cannot free a newer action", () => {
  const gate = createActionGate();
  const first = gate.begin("spin"); first.finish();
  const second = gate.begin("reveal");
  first.finish();                                    // a late, duplicate finish from the old action
  assert.equal(gate.busy, true); assert.equal(gate.active, "reveal");
  second.finish(); assert.equal(gate.busy, false);
});

test("a result that arrives after another view took over is marked stale, and the gate still clears", () => {
  const gate = createActionGate();
  const spin = gate.begin("spin");
  gate.invalidate();                                 // e.g. a history entry was opened meanwhile
  assert.equal(spin.stale, true);
  assert.equal(gate.busy, true);                     // still running until its answer lands
  spin.finish(); assert.equal(gate.busy, false);
  const next = gate.begin("spin"); assert.equal(next.stale, false);
});

test("invalidate with nothing running does nothing", () => {
  const gate = createActionGate();
  gate.invalidate(); assert.equal(gate.busy, false);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
