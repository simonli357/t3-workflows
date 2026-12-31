import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";

const tool = path.resolve(import.meta.dirname, "../bin/passwords.py");
const ready = process.platform !== "win32" && spawnSync("rclone", ["version"]).status === 0;

test("the password list shows names, gives one value and keeps new ones", { skip: !ready }, () => {
  const home = mkdtempSync(path.join(tmpdir(), "passwords-"));
  try {
    const settings = path.join(home, ".config/t3-workflows");
    const list = path.join(home, "list.txt");
    mkdirSync(settings, { recursive: true });
    writeFileSync(path.join(settings, "passwords.json"), JSON.stringify({ file: list }));
    writeFileSync(list, [
      "My list", "",
      "ROUTER on the desk (model 1), checked 1 May",
      "  Admin password: Abc-12345", "",
      "ACCOUNTS, checked 2 May",
      '  Mail (profile "T"): t@example.com, password: s3cret:x',
      "  Mail asks for a code: see the phone", "",
      "FOR AGENTS", "  Read: password: nothing", "",
    ].join("\n"));
    const env = { ...process.env, HOME: home };
    const run = (args, input) => execFileSync("python3", [tool, ...args], { env, input, encoding: "utf8" });
    const names = run(["list"]);
    assert.match(names, /ROUTER on the desk \| Admin password/);
    for (const value of ["Abc-12345", "s3cret:x", "nothing"]) assert.ok(!names.includes(value));
    assert.equal(run(["get", "router admin"]), "Abc-12345");
    assert.equal(run(["get", "mail"]), "s3cret:x");
    assert.notEqual(spawnSync("python3", [tool, "get", "camera"], { env }).status, 0);
    run(["add", "Test site"], "with spaces = and more\n");
    run(["add", "Test site"], "second value\n");
    assert.equal(run(["get", "test site"]), "second value");
    assert.equal(readFileSync(list, "utf8").match(/Test site/g).length, 1);
    assert.match(readFileSync(list, "utf8"), /ACCOUNTS, checked 2 May[\s\S]*ADDED BY SESSIONS[\s\S]*FOR AGENTS/);
    assert.equal(statSync(path.join(settings, "passwords.copy")).mode & 0o777, 0o600);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});
