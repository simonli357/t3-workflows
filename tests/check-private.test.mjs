import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const hooks = fileURLToPath(new URL("../hooks", import.meta.url));

test("a push is refused for a private word, an email or a personal identity, and passes without them", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "t3w-private-"));
  try {
    const repo = path.join(dir, "repo"), config = path.join(dir, "config.json");
    const git = (...args) => execFileSync("git", args, { cwd: repo, stdio: "pipe", encoding: "utf8" });
    const me = "1+someone@users.noreply.github.com";
    const personal = ["a.person", "mail.org"].join("@"); // in two parts, or this file could not be pushed
    const commit = (text, message = "docs: text", email = me) => {
      writeFileSync(path.join(repo, "note.md"), text);
      git("add", "-A");
      git("-c", "user.name=someone", "-c", `user.email=${email}`, "commit", "-qm", message);
    };
    const push = (ref = "HEAD:main") => spawnSync("git", ["-c", `core.hooksPath=${hooks}`, "push", "origin", ref], { cwd: repo, encoding: "utf8", env: { ...process.env, T3_WORKFLOWS_CONFIG: config } });
    const refused = (pattern, ref) => {
      const result = push(ref);
      assert.notEqual(result.status, 0);
      assert.match(result.stderr, pattern);
      git("reset", "-q", "--hard", "HEAD~1");
    };
    mkdirSync(repo);
    git("init", "-qb", "main");
    execFileSync("git", ["init", "-q", "--bare", path.join(dir, "remote.git")]);
    git("remote", "add", "origin", path.join(dir, "remote.git"));

    commit("first, someone@example.test\n");
    assert.match(push().stderr, /No list of private words/);
    mkdirSync(path.join(dir, "shared"));
    writeFileSync(path.join(dir, "shared", "private-words.txt"), "# computers\nsecretbox\n/home/someone\\b\n");
    assert.equal(push().status, 0);

    commit("runs on SecretBox\n");
    refused(/note\.md: SecretBox/);
    commit("cd /home/someone/x\n");
    refused(/\/home\/someone/);
    commit(`write to ${personal}\n`);
    refused(/a\.person@mail\.org/);
    commit("fine\n", "fix: seen on secretbox");
    refused(/message: secretbox/);
    commit("fine\n", "fix: text", personal);
    refused(/committer: a\.person@mail\.org/);
    commit("fine\n");
    refused(/branch refs\/heads\/secretbox-fix/, "HEAD:refs/heads/secretbox-fix");

    // A word that a later commit takes away again is still in the history.
    commit("secretbox\n");
    commit("fine\n");
    refused(/note\.md: secretbox/);
    git("reset", "-q", "--hard", "HEAD~1");
    commit("fine, with patches/effect@4.0.1.patch\n");
    assert.equal(push().status, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
