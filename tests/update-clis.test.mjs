import assert from "node:assert/strict";
import test from "node:test";
import { accountFailures, upgrade } from "../bin/update-clis.mjs";

const release = { command: "codex", install: ["npm", "install", "--global", "@openai/codex@latest"] };
const latest = async () => Response.json({ version: "1.2.3" });

test("leave a current CLI alone and verify the executable again after upgrading", async () => {
  const calls = [];
  let version = "1.2.2";
  const execute = (...args) => {
    calls.push(args);
    if (args[0] === "npm") version = "1.2.3";
    return "codex-cli " + version;
  };
  assert.equal(await upgrade(release, execute, latest), "1.2.3");
  await upgrade(release, execute, latest);
  const probe = ["codex", "--version"];
  assert.deepEqual(calls, [probe, release.install, probe, probe]);
  await assert.rejects(upgrade(release, () => "1.2.2", latest), /expected 1.2.3/);
  await assert.rejects(upgrade(release, () => { throw Error("cannot start"); }, latest), /cannot start/);
});

test("check each enabled login, including missing and stale instances", () => {
  const ready = {
    driver: "codex", enabled: true, status: "ready", version: "1.2.3",
    auth: { status: "authenticated" },
  };
  const settings = {
    providers: { antigravity: { enabled: true } },
    providerInstances: { second: ready, off: { ...ready, enabled: false } },
  };
  const providers = [
    { ...ready, instanceId: "codex" },
    { ...ready, instanceId: "key", auth: { type: "apiKey", status: "unknown" } },
    { ...ready, instanceId: "off", enabled: false, status: "disabled" },
    { ...ready, instanceId: "antigravity", driver: "antigravity" },
    { ...ready, instanceId: "second" },
  ];
  const versions = { codex: "1.2.3", antigravity: "1.2.3" };
  assert.deepEqual(accountFailures(settings, providers, versions), []);
  providers.pop();
  providers.pop();
  providers.push({ ...ready, instanceId: "stale", version: "1.2.2" },
    { ...ready, instanceId: "XL", driver: "claudeAgent", status: "warning", auth: { status: "unauthenticated" } },
    { ...ready, instanceId: "unclear", driver: "claudeAgent", auth: { status: "unknown" } });
  assert.deepEqual(accountFailures(settings, providers, versions), [
    "second missing from T3", "antigravity missing from T3", "stale T3 uses 1.2.2, expected 1.2.3",
    "XL warning (unauthenticated)", "unclear ready (unknown)",
  ]);
});
