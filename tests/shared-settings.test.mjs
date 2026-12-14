import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { applyAccountInstances, applySharedSettings } from "../bin/shared-settings.mjs";

test("shared settings replace non-instruction keys and leave sharedInstructions to instruction files", () => {
  const dir = mkdtempSync(path.join(process.env.T3W_TEST_TMP ?? tmpdir(), "shared-settings-"));
  const shared = path.join(dir, "shared.json");
  const settings = path.join(dir, "settings.json");
  writeFileSync(shared, JSON.stringify({ sharedInstructions: "Shared rule.", sidebarAutoSettleOnMerge: true }));
  const own = { globalInstructions: { enabled: true, text: "Own rule." }, sidebarAutoSettleOnMerge: false };
  writeFileSync(settings, JSON.stringify(own, null, 2) + "\n");

  assert.deepEqual(applySharedSettings(shared, settings, { check: true }), ["sidebarAutoSettleOnMerge"]);
  assert.equal(JSON.parse(readFileSync(settings, "utf8")).sidebarAutoSettleOnMerge, false);

  assert.deepEqual(applySharedSettings(shared, settings), ["sidebarAutoSettleOnMerge"]);
  assert.deepEqual(JSON.parse(readFileSync(settings, "utf8")), { ...own, sidebarAutoSettleOnMerge: true });
  assert.deepEqual(applySharedSettings(shared, settings), []);
  assert.deepEqual(applySharedSettings(shared, path.join(dir, "absent.json")), []);

  // A shared-settings.json with only sharedInstructions writes nothing to T3 settings.json.
  writeFileSync(shared, JSON.stringify({ sharedInstructions: "Shared rule." }));
  assert.deepEqual(applySharedSettings(shared, settings), []);
});

test("account instances register missing providers without touching existing ones", () => {
  const dir = mkdtempSync(path.join(process.env.T3W_TEST_TMP ?? tmpdir(), "account-instances-"));
  const settings = path.join(dir, "settings.json");
  const initial = {
    providerInstances: {
      claudeAgent: { driver: "claudeAgent", displayName: "ARA", enabled: true, config: { binaryPath: "/bin/claude", homePath: "" } },
      claude_eol: { driver: "claudeAgent", displayName: "ES", enabled: false, config: { binaryPath: "/bin/claude", homePath: "/home/u/.claude-eol" } },
    },
  };
  writeFileSync(settings, JSON.stringify(initial, null, 2) + "\n");
  const registry = {
    ARA: { instanceId: "claudeAgent", driver: "claudeAgent", providerConfig: { homePath: "" } },
    ES: { instanceId: "claude_eol", driver: "claudeAgent", providerConfig: { homePath: "~/.claude-eol" } },
    NEW: { instanceId: "claude_new", driver: "claudeAgent", providerConfig: { homePath: "~/.claude-new" } },
    AG: {
      instanceId: "antigravity", driver: "antigravity", displayName: "Antigravity",
      providerConfig: { authMethod: "oauth-personal", binaryPath: "", customModels: [] },
    },
  };
  const expand = (value) => value.replace(/^~/, "/home/u");

  assert.deepEqual(applyAccountInstances(registry, settings, { check: true, expand }), ["claude_new", "antigravity"]);
  assert.deepEqual(JSON.parse(readFileSync(settings, "utf8")), initial);

  assert.deepEqual(applyAccountInstances(registry, settings, { expand }), ["claude_new", "antigravity"]);
  const updated = JSON.parse(readFileSync(settings, "utf8"));
  // Existing disabled instance stays disabled and untouched.
  assert.deepEqual(updated.providerInstances.claude_eol, initial.providerInstances.claude_eol);
  // New Claude account expands homePath and inherits sibling binaryPath.
  assert.deepEqual(updated.providerInstances.claude_new, {
    driver: "claudeAgent", displayName: "NEW", enabled: true,
    config: { homePath: "/home/u/.claude-new", binaryPath: "/bin/claude" },
  });
  // Antigravity keeps explicit empty binaryPath and displayName.
  assert.deepEqual(updated.providerInstances.antigravity, {
    driver: "antigravity", displayName: "Antigravity", enabled: true,
    config: { authMethod: "oauth-personal", binaryPath: "", customModels: [] },
  });
  assert.deepEqual(applyAccountInstances(registry, settings, { expand }), []);
  assert.deepEqual(applyAccountInstances(registry, path.join(dir, "absent.json"), { expand }), []);
});
