import assert from "node:assert/strict";
import test from "node:test";
import { resolveRemoteHosts, runRemoteUpdate, runUpdate } from "../bin/update.mjs";

test("resolveRemoteHosts pairs T3 peers with configured t3w commands or default update", () => {
  const hosts = resolveRemoteHosts({
    config: {
      upstream: { remoteEnvironments: [{ label: "win", ssh: "win", command: "node C:/t3-workflows/bin/t3w.mjs environment" }] },
    },
    peers: [{ label: "linux" }, { label: "win" }, { label: "WIN" }],
  });
  assert.deepEqual(hosts, [
    { label: "linux", ssh: "linux", command: null },
    { label: "win", ssh: "win", command: "node C:/t3-workflows/bin/t3w.mjs update" },
  ]);
  assert.deepEqual(
    resolveRemoteHosts({ config: { updateHosts: [{ label: "box", ssh: "box", command: "t3w update" }] }, peers: [{ label: "ignored" }] }),
    [{ label: "box", ssh: "box", command: "t3w update" }],
  );
});

test("runRemoteUpdate retries POSIX ~/.local/bin/node on exit 127 and rejects unsafe SSH aliases", async () => {
  const calls = [];
  const exec = async (_bin, args) => {
    calls.push(args.at(-1));
    if (calls.length === 1) throw Object.assign(new Error("not found"), { code: 127, stderr: "node: not found" });
    return { stdout: "ok\n", stderr: "" };
  };
  const result = await runRemoteUpdate({ label: "box", ssh: "box", command: null }, { exec, shared: "/no/such/folder" });
  assert.equal(result.ok, true);
  assert.deepEqual(calls, ["node t3-workflows/bin/t3w.mjs update", "~/.local/bin/node t3-workflows/bin/t3w.mjs update"]);
  await assert.rejects(runRemoteUpdate({ label: "bad", ssh: "-oProxyCommand=bad" }, { exec }), /Invalid SSH alias/);
});

test("runUpdate --all refuses unpushed commits, updates locally first, and fails if any remote fails", async () => {
  await assert.rejects(runUpdate({
    all: true,
    peers: [{ label: "peer" }],
    run: () => {},
    capture: (_cmd, argv) => argv[0] === "status" ? { status: 0, stdout: "" } : { status: 0, stdout: "1\n" },
  }), /Push local commits/);

  const steps = [];
  await assert.rejects(runUpdate({
    all: true,
    config: {},
    peers: [{ label: "okhost" }, { label: "badhost" }],
    run: (cmd, argv) => steps.push(`${cmd}:${argv[0]}`),
    capture: () => ({ status: 0, stdout: "" }),
    remote: async (host) => ({ label: host.label, ok: host.label === "okhost", output: host.label }),
    log: () => {},
  }), /Remote update failed on: badhost/);
  assert.equal(steps.length, 4);
});
