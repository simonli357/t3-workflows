import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";

const t3w = fileURLToPath(new URL("../bin/t3w.mjs", import.meta.url));

// Help names only what works on stock T3 with the companion. The fork-only routes are gone, and the
// plan flags need fork capabilities (workerFreshSessions, orchestratorHandoff): agents use the companion's tools.
// The commands are read from the dispatcher's source, never run: several of them install things.
test("t3w help names only commands that t3w routes", () => {
  const help = spawnSync(process.execPath, [t3w, "help"], { encoding: "utf8", timeout: 20_000 });
  assert.equal(help.status, 0, help.stderr);
  const source = readFileSync(t3w, "utf8");
  const routes = source.match(/const routes = \{([^}]*)\}/)[1];
  const routed = new Set([...routes.matchAll(/"?([\w-]+)"?:\s*"/g)].map((m) => m[1]).concat(["environment", "profile", "spawn"]));
  const named = new Set(help.stdout.split(/\n|\| /).map((part) => part.trim().replace(/^t3w /, "").split(" ")[0]).filter(Boolean));
  assert.deepEqual([...named].filter((command) => !routed.has(command)), []);
  for (const gone of ["deploy", "move", "find", "refresh-bases"]) assert.ok(!named.has(gone), gone);
  for (const flag of ["--mcp-plan", "--handoff-plan"]) assert.ok(!help.stdout.includes(flag), flag);
});
