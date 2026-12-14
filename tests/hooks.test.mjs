import assert from "node:assert/strict";
import test from "node:test";
import { runHooks } from "../bin/hooks.mjs";

test("local hooks run by action, preserve arguments and allow a single named check", () => {
  const calls = [];
  const run = (file, args) => calls.push([file, ...args]);
  const config = { hooks: {
    one: { update: ["node", "a b", "$value"], doctor: ["check", "one"] },
    two: { doctor: ["check", "two"] },
  } };
  runHooks({}, "doctor", [], run);
  runHooks(config, "update", [], run);
  runHooks(config, "doctor", ["--only", "two"], run);
  assert.deepEqual(calls, [[process.execPath, "a b", "$value"], ["check", "two"]]);
  assert.throws(() => runHooks(config, "update", ["--only", "two"], run));
  assert.throws(() => runHooks(config, "doctor", ["--only"], run));
  assert.throws(() => runHooks(config, "doctor", [], () => { throw Error("failed check"); }), /failed check/);
});
