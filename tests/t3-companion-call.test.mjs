import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const t3w = fileURLToPath(new URL("../bin/t3w.mjs", import.meta.url));

test("t3w companion calls one tool as the calling session, and refuses without one", (t) => {
  const home = mkdtempSync(path.join(tmpdir(), "companion-call-"));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  mkdirSync(path.join(home, "bin"));
  // Stands in for the installed companion: answers with what it was asked.
  writeFileSync(path.join(home, "bin", "transport.mjs"), `export async function local(dir, method, args) {
    if (args.name === "broken") throw new Error("Unknown tool broken");
    return { dir, method, ...args };
  }`);
  const file = path.join(home, "input.json");
  writeFileSync(file, JSON.stringify({ owner: "any" }));
  const run = (args, threadId) => {
    const { T3CODE_THREAD_ID: _, ...env } = process.env;
    return spawnSync(process.execPath, [t3w, "companion", ...args], { encoding: "utf8", timeout: 20_000,
      env: { ...env, T3_COMPANION_HOME: home, ...(threadId ? { T3CODE_THREAD_ID: threadId } : {}) } });
  };
  const called = run(["t3_worker_list", file], "thread-1");
  assert.equal(called.status, 0, called.stderr);
  assert.deepEqual(JSON.parse(called.stdout), { dir: home, method: "tool", name: "t3_worker_list", input: { owner: "any" }, session: { threadId: "thread-1" } });
  assert.deepEqual(JSON.parse(run(["t3_worker_list"], "thread-1").stdout).input, {});
  const refused = run(["t3_worker_list", file]);
  assert.equal(refused.status, 1);
  assert.equal(refused.stdout, "");
  assert.match(refused.stderr, /T3CODE_THREAD_ID is not set/);
  const failed = run(["broken"], "thread-1");
  assert.deepEqual([failed.status, failed.stderr.trim()], [1, "Unknown tool broken"]);
});
