import assert from "node:assert/strict";
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readlinkSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { hostname, tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  combineInstructions,
  MANAGED_BEGIN,
  MANAGED_END,
  resolveInstructionTargets,
  syncAntigravityProfiles,
  syncManagedInstructions,
  updateManagedBlock,
} from "../bin/instructions.mjs";

const tmpRoot = () => mkdtempSync(path.join(process.env.T3W_TEST_TMP ?? tmpdir(), "t3w-instructions-"));

test("updateManagedBlock preserves user content before, after, CRLF, and cleans up when emptied", () => {
  const original = "# Local rules\n\n- Keep my line.\n";
  const first = updateManagedBlock(original, "Shared rule.\n\nHost rule.");
  assert.equal(
    first,
    `# Local rules\n\n- Keep my line.\n\n${MANAGED_BEGIN}\nShared rule.\n\nHost rule.\n${MANAGED_END}\n`,
  );
  // Idempotent on repeat.
  assert.equal(updateManagedBlock(first, "Shared rule.\n\nHost rule."), first);

  // Preserves content both before and after the marked block verbatim.
  const withAfter = `${first}\n# User footer\nKeep footer.\n`;
  const updated = updateManagedBlock(withAfter, "New shared.\n\nNew host.");
  assert.equal(
    updated,
    `# Local rules\n\n- Keep my line.\n\n${MANAGED_BEGIN}\nNew shared.\n\nNew host.\n${MANAGED_END}\n\n# User footer\nKeep footer.\n`,
  );

  // Removing the managed body restores original user content cleanly.
  assert.equal(updateManagedBlock(first, ""), original);
  assert.equal(updateManagedBlock(updated, ""), "# Local rules\n\n- Keep my line.\n\n# User footer\nKeep footer.\n");

  // Windows CRLF line endings are preserved.
  const crlf = "# Local\r\n- Rule\r\n";
  const crlfUpdated = updateManagedBlock(crlf, "Shared\nLocal");
  assert.equal(crlfUpdated, `# Local\r\n- Rule\r\n\r\n${MANAGED_BEGIN}\r\nShared\r\nLocal\r\n${MANAGED_END}\r\n`);
  assert.equal(updateManagedBlock(crlfUpdated, ""), crlf);

  // Missing file: created only when body is non-empty.
  assert.equal(updateManagedBlock(null, ""), null);
  assert.equal(updateManagedBlock(null, "Only shared."), `${MANAGED_BEGIN}\nOnly shared.\n${MANAGED_END}\n`);

  // Malformed or marker-containing input is rejected rather than corrupting the file.
  assert.throws(() => updateManagedBlock(`${MANAGED_BEGIN}\ndangling\n`, "Shared"), /Malformed/);
  assert.throws(() => updateManagedBlock(`${MANAGED_END}\n${MANAGED_BEGIN}\n`, "Shared"), /Malformed/);
  assert.throws(() => combineInstructions(MANAGED_BEGIN, "x"), /cannot contain block markers/);
});

test("resolveInstructionTargets discovers all five providers and skips absent homes", () => {
  const home = tmpRoot();
  for (const rel of [
    ".claude",
    ".claude-eva",
    ".codex",
    ".codex-deepseek",
    ".gemini",
    ".pi/agent",
    ".dsh",
    ".dsh-custom",
  ]) {
    mkdirSync(path.join(home, rel), { recursive: true });
  }
  const expand = (value) => (value === "~" ? home : value.startsWith("~/") ? path.join(home, value.slice(2)) : path.resolve(value));

  const targets = resolveInstructionTargets({
    home,
    accounts: {
      BIZ: { driver: "claudeAgent", skillHome: "~/.claude", providerConfig: { homePath: "" } },
      ES: { driver: "claudeAgent", skillHome: "~/.claude-eva", providerConfig: { homePath: "~/.claude-eva" } },
      MISSING: { driver: "claudeAgent", skillHome: "~/.claude-missing", providerConfig: { homePath: "~/.claude-missing" } },
      SL: { driver: "codex", skillHome: "~/.codex", providerConfig: { homePath: "~/.codex" } },
      AG: { driver: "antigravity", skillHome: "~/.gemini/config" },
    },
    skillHomes: ["~/.codex", "~/.codex-deepseek", "~/.claude", "~/.gemini/config"],
    t3Settings: {
      providerInstances: {
        deepseek_codex: { driver: "codex", config: { homePath: path.join(home, ".codex-deepseek") } },
        pi: { driver: "pi", config: {} },
        dsh_local: {
          driver: "acpRegistry",
          config: { source: "local", commandPath: "/usr/local/bin/dsh", commandArgs: ["--profile", "acp"] },
          environment: [{ name: "DSH_HOME", value: path.join(home, ".dsh-custom"), sensitive: false }],
        },
      },
    },
    expand,
  });

  const relTargets = targets.map((file) => path.relative(home, file).replace(/\\/g, "/")).sort();
  assert.deepEqual(relTargets, [
    ".claude-eva/CLAUDE.md",
    ".claude/CLAUDE.md",
    ".codex-deepseek/AGENTS.md",
    ".codex/AGENTS.md",
    ".dsh-custom/AGENTS.md",
    ".dsh/AGENTS.md",
    ".gemini/GEMINI.md",
    ".pi/agent/AGENTS.md",
  ]);
});

test("syncManagedInstructions migrates fork settings, updates all five providers, and prevents duplication", () => {
  const root = tmpRoot();
  const home = path.join(root, "home");
  const t3Home = path.join(home, ".t3");
  const settingsFile = path.join(t3Home, "userdata", "settings.json");
  const sharedFile = path.join(root, "shared-settings.json");
  const globalFile = path.join(home, ".config", "t3-workflows", "global-instructions.md");
  const antigravityProfile = path.join(t3Home, "userdata", "providers", "antigravity", "profile-a");

  for (const dir of [
    path.join(home, ".claude"),
    path.join(home, ".codex"),
    path.join(home, ".gemini"),
    path.join(home, ".pi", "agent"),
    path.join(home, ".dsh"),
    path.dirname(settingsFile),
    antigravityProfile,
  ]) {
    mkdirSync(dir, { recursive: true });
  }

  const localClaudeHeader = "# Local working rules\n\n- Keep my local rule.\n";
  const localCodexHeader = "# Local working rules\n\n- Keep codex rule.\n";
  writeFileSync(path.join(home, ".claude", "CLAUDE.md"), localClaudeHeader);
  writeFileSync(path.join(home, ".codex", "AGENTS.md"), localCodexHeader);
  writeFileSync(sharedFile, JSON.stringify({ sharedInstructions: "Shared rule v1." }));
  writeFileSync(
    settingsFile,
    JSON.stringify(
      {
        sharedInstructions: "Shared rule v1.",
        globalInstructions: { enabled: true, text: "Host rule v1." },
        providerInstances: {
          claudeAgent: { driver: "claudeAgent", config: { homePath: "" } },
          codex: { driver: "codex", config: { homePath: path.join(home, ".codex") } },
          antigravity: { driver: "antigravity", config: {} },
          pi: { driver: "pi", config: {} },
          deepseekHarness: { driver: "deepseekHarness", config: { homePath: path.join(home, ".dsh") } },
        },
      },
      null,
      2,
    ) + "\n",
  );

  const expand = (value) => (value === "~" ? home : value.startsWith("~/") ? path.join(home, value.slice(2)) : path.resolve(value));
  const opts = { sharedFile, globalFile, settingsFile, t3Home, home, expand };

  // Check mode reports work without modifying disk.
  const dry = syncManagedInstructions({ ...opts, check: true });
  assert.equal(dry.migrated, true);
  assert.equal(dry.updatedFiles.length, 5);
  assert.deepEqual(dry.clearedSettings.sort(), ["globalInstructions", "sharedInstructions"]);
  assert.equal(existsSync(globalFile), false);

  // Apply mode migrates globalInstructions, updates all 5 files, syncs Antigravity profile, and clears fork keys.
  const first = syncManagedInstructions(opts);
  assert.equal(first.migrated, true);
  assert.equal(first.updatedFiles.length, 5);
  assert.equal(first.updatedProfiles.length, 1);
  assert.deepEqual(first.clearedSettings.sort(), ["globalInstructions", "sharedInstructions"]);

  assert.equal(readFileSync(globalFile, "utf8"), "Host rule v1.\n");
  for (const rel of [".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/GEMINI.md", ".pi/agent/AGENTS.md", ".dsh/AGENTS.md"]) {
    const content = readFileSync(path.join(home, rel), "utf8");
    assert.ok(content.includes("Shared rule v1."), `${rel} missing shared rule`);
    assert.ok(content.includes("Host rule v1."), `${rel} missing host rule`);
    assert.ok(content.includes(`T3 host runtime facts (separate from global instructions): {"host":"${hostname()}"}`), `${rel} missing host facts`);
  }
  assert.ok(readFileSync(path.join(home, ".claude", "CLAUDE.md"), "utf8").startsWith(localClaudeHeader));
  assert.ok(readFileSync(path.join(home, ".codex", "AGENTS.md"), "utf8").startsWith(localCodexHeader));

  // Fork server keys are cleared so sessions do not receive either text twice.
  const postSettings = JSON.parse(readFileSync(settingsFile, "utf8"));
  assert.equal(Object.hasOwn(postSettings, "sharedInstructions"), false);
  assert.equal(Object.hasOwn(postSettings, "globalInstructions"), false);

  // Antigravity profile exposes ~/.gemini/GEMINI.md.
  const profileGemini = path.join(antigravityProfile, "GEMINI.md");
  assert.equal(readFileSync(profileGemini, "utf8"), readFileSync(path.join(home, ".gemini", "GEMINI.md"), "utf8"));
  if (process.platform !== "win32") {
    assert.equal(lstatSync(profileGemini).isSymbolicLink(), true);
    assert.equal(readlinkSync(profileGemini), path.join(home, ".gemini", "GEMINI.md"));
  }

  // Re-running is a clean no-op.
  const second = syncManagedInstructions({ ...opts, check: true });
  assert.equal(second.migrated, false);
  assert.deepEqual(second.updatedFiles, []);
  assert.deepEqual(second.updatedProfiles, []);
  assert.deepEqual(second.clearedSettings, []);

  // Editing global-instructions.md updates all 5 files live and leaves user content outside the block untouched.
  writeFileSync(globalFile, "Host rule v2.\n");
  const third = syncManagedInstructions(opts);
  assert.equal(third.updatedFiles.length, 5);
  assert.deepEqual(third.clearedSettings, []);
  const claudeAfter = readFileSync(path.join(home, ".claude", "CLAUDE.md"), "utf8");
  assert.ok(claudeAfter.startsWith(localClaudeHeader));
  assert.ok(claudeAfter.includes("Host rule v2."));
  assert.equal(claudeAfter.includes("Host rule v1."), false);
  assert.equal(readFileSync(profileGemini, "utf8").includes("Host rule v2."), true);

  // Refuses to silently wipe re-enabled divergent fork globalInstructions.
  writeFileSync(
    settingsFile,
    JSON.stringify({ ...postSettings, globalInstructions: { enabled: true, text: "Conflicting UI edit." } }, null, 2) + "\n",
  );
  assert.throws(() => syncManagedInstructions(opts), /still have enabled globalInstructions that differ/);
});

test("syncAntigravityProfiles on win32 mirrors upstream .t3-rule-copies.json and preserves profile-owned rules", () => {
  const root = tmpRoot();
  const t3Home = path.join(root, ".t3");
  const userGemini = path.join(root, ".gemini", "GEMINI.md");
  const managedProfile = path.join(t3Home, "userdata", "providers", "antigravity", "managed");
  const customProfile = path.join(t3Home, "userdata", "providers", "antigravity", "custom");
  mkdirSync(path.dirname(userGemini), { recursive: true });
  mkdirSync(managedProfile, { recursive: true });
  mkdirSync(customProfile, { recursive: true });
  writeFileSync(userGemini, "Managed v1\n");
  writeFileSync(path.join(customProfile, "GEMINI.md"), "Profile's own rule\n");

  const first = syncAntigravityProfiles(t3Home, userGemini, { platform: "win32" });
  assert.deepEqual(first, [path.join(managedProfile, "GEMINI.md")]);
  assert.equal(readFileSync(path.join(managedProfile, "GEMINI.md"), "utf8"), "Managed v1\n");
  assert.deepEqual(JSON.parse(readFileSync(path.join(managedProfile, ".t3-rule-copies.json"), "utf8")), {
    "GEMINI.md": "Managed v1\n",
  });
  assert.equal(readFileSync(path.join(customProfile, "GEMINI.md"), "utf8"), "Profile's own rule\n");

  // Updating user GEMINI.md refreshes the manifest-tracked copy and keeps customProfile untouched.
  writeFileSync(userGemini, "Managed v2\n");
  const second = syncAntigravityProfiles(t3Home, userGemini, { platform: "win32" });
  assert.deepEqual(second, [path.join(managedProfile, "GEMINI.md")]);
  assert.equal(readFileSync(path.join(managedProfile, "GEMINI.md"), "utf8"), "Managed v2\n");
  assert.equal(readFileSync(path.join(customProfile, "GEMINI.md"), "utf8"), "Profile's own rule\n");

  // Re-running is a no-op.
  assert.deepEqual(syncAntigravityProfiles(t3Home, userGemini, { platform: "win32", check: true }), []);
});

test("resolveInstructionTargets follows symlinked instruction files without breaking the link", () => {
  if (process.platform === "win32") return;
  const home = tmpRoot();
  mkdirSync(path.join(home, ".claude"), { recursive: true });
  mkdirSync(path.join(home, ".claude-alt"), { recursive: true });
  const realFile = path.join(home, ".claude", "CLAUDE.md");
  const linkedFile = path.join(home, ".claude-alt", "CLAUDE.md");
  writeFileSync(realFile, "# Shared local\n");
  symlinkSync(realFile, linkedFile);

  const targets = resolveInstructionTargets({
    home,
    skillHomes: [path.join(home, ".claude"), path.join(home, ".claude-alt")],
  });
  assert.deepEqual(targets, [realFile]);
});

test("homes named in instructionsSkip keep their own instructions only", () => {
  const home = tmpRoot();
  for (const dir of [".claude", ".codex", ".claude-studio"]) mkdirSync(path.join(home, dir));
  const targets = resolveInstructionTargets({ home, skillHomes: [path.join(home, ".claude-studio")], skipHomes: ["~/.claude", "~/.codex"] });
  assert.deepEqual(targets, [path.join(home, ".claude-studio", "CLAUDE.md")]);
});
