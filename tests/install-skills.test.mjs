import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));

test("the installer links every skill into each account home, verifies it, and takes it away", () => {
  const home = mkdtempSync(path.join(tmpdir(), "t3w-install-"));
  try {
    const t3 = path.join(home, ".t3"), config = path.join(home, "config.json");
    mkdirSync(path.join(t3, "userdata"), { recursive: true });
    mkdirSync(path.join(home, ".claude"));
    writeFileSync(path.join(t3, "userdata", "settings.json"), "{}");
    writeFileSync(config, "{}");
    const install = (...args) => {
      const done = spawnSync(process.execPath, [path.join(root, "bin", "install.mjs"), ...args], {
        encoding: "utf8", timeout: 60000, env: { ...process.env, HOME: home, USERPROFILE: home, T3_WORKFLOWS_CONFIG: config, T3CODE_HOME: t3 },
      });
      assert.equal(done.status, 0, done.stderr);
      return done.stdout;
    };
    install();
    for (const folder of [".claude", ".agents"])
      for (const name of ["t3-fork-session", "report-progress", "t3-weekly-update", "task-list"])
        assert.equal(realpathSync(path.join(home, folder, "skills", name)), realpathSync(path.join(root, "skills", name)));
    assert.match(install("--check"), /Verified .*task-list/);
    install("--remove");
    assert.ok(!existsSync(path.join(home, ".claude", "skills", "task-list")));
  } finally { rmSync(home, { recursive: true, force: true }); }
});

test("the task-list skill is short and has the name and description a session finds it by", () => {
  const text = readFileSync(path.join(root, "skills", "task-list", "SKILL.md"), "utf8").replaceAll("\r\n", "\n");
  assert.match(text, /^---\nname: task-list\ndescription: .{50,}\n---\n/);
  assert.ok(text.split("\n").length <= 60);
});
