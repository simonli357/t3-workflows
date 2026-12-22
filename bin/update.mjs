#!/usr/bin/env node
import { runHooks } from "./hooks.mjs";
import { execFile, spawnSync } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { settings, sharedDir } from "../skills/t3-fork-session/scripts/config.mjs";
import { T3Client } from "../skills/t3-fork-session/scripts/fork-session.mjs";
import { readPeers } from "../skills/t3-fork-session/scripts/peers.mjs";

const execFileAsync = promisify(execFile);
const DEFAULT_REMOTE_CMD = "node t3-workflows/bin/t3w.mjs update";
const POSIX_FALLBACK_CMD = "~/.local/bin/node t3-workflows/bin/t3w.mjs update";
const SAFE_SSH = /^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/;

function runSync(cmd, argv, cwd) {
  const result = spawnSync(cmd, argv, { cwd, stdio: "inherit" });
  if (result.status !== 0) throw new Error(`${cmd} failed (${result.status}): ${result.error?.message ?? "see output"}`);
}

function captureSync(cmd, argv, cwd) {
  return spawnSync(cmd, argv, { cwd, encoding: "utf8" });
}

function commandFromConfig(name, config) {
  const entries = [...(config?.upstream?.remoteEnvironments ?? []), ...(config?.capacity?.remoteEnvironments ?? [])];
  const match = entries.find((entry) => (entry.label === name || entry.ssh === name) && /t3w\.mjs/.test(entry.command ?? ""));
  if (!match) return null;
  return `${match.command.slice(0, match.command.indexOf("t3w.mjs") + "t3w.mjs".length)} update`;
}

export function resolveRemoteHosts({ config = settings, peers = [] } = {}) {
  if (Array.isArray(config.updateHosts)) {
    return config.updateHosts.map((host) => ({
      label: host.label ?? host.ssh,
      ssh: host.ssh,
      command: host.command ?? null,
    }));
  }
  const hosts = [];
  const seen = new Set();
  for (const peer of peers) {
    const label = peer.label;
    if (!label || seen.has(label.toLowerCase())) continue;
    seen.add(label.toLowerCase());
    hosts.push({ label, ssh: label, command: commandFromConfig(label, config) });
  }
  return hosts;
}

async function discoverPeers() {
  const v1 = readPeers();
  if (v1.length) return v1;
  const client = new T3Client({ timeout: 15 });
  try {
    if (await client.detect() !== 2) return [];
    await client.connect();
    return (await client.rpc("peerLinks.list", {}).promise).links ?? [];
  } catch {
    return [];
  } finally {
    await client.close().catch(() => {});
  }
}

export async function runRemoteUpdate(host, { exec = execFileAsync, timeout = 600_000, shared = sharedDir } = {}) {
  if (!SAFE_SSH.test(host.ssh ?? "")) throw new Error(`Invalid SSH alias for ${host.label}: ${host.ssh}`);
  // The private settings all of this person's computers share travel beside the repository, never in it.
  if (existsSync(shared)) await exec("scp", ["-rq", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", shared, `${host.ssh}:.config/t3-workflows/`], { encoding: "utf8", timeout, windowsHide: true });
  const invoke = (command) => exec("ssh", ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", host.ssh, command], {
    encoding: "utf8", timeout, maxBuffer: 16 * 1024 * 1024, windowsHide: true,
  });
  const primary = host.command ?? DEFAULT_REMOTE_CMD;
  try {
    const { stdout, stderr } = await invoke(primary);
    return { label: host.label, ok: true, output: [stdout, stderr].filter(Boolean).join("") };
  } catch (error) {
    if (!host.command && error?.code === 127) {
      const { stdout, stderr } = await invoke(POSIX_FALLBACK_CMD);
      return { label: host.label, ok: true, output: [stdout, stderr].filter(Boolean).join("") };
    }
    const output = [error?.stdout, error?.stderr, error?.message].filter(Boolean).join("\n");
    return { label: host.label, ok: false, output };
  }
}

export async function runUpdate({
  all = false,
  root = fileURLToPath(new URL("..", import.meta.url)),
  config = settings,
  peers,
  run = runSync,
  capture = captureSync,
  remote = runRemoteUpdate,
  log = console.log,
} = {}) {
  const dirty = capture("git", ["status", "--porcelain"], root);
  if (dirty.status !== 0 || dirty.stdout.trim()) throw new Error("Commit or resolve local package changes before updating.");
  if (all) {
    run("git", ["fetch", "--quiet"], root);
    const ahead = capture("git", ["rev-list", "--count", "@{u}..HEAD"], root);
    if (ahead.status !== 0) throw new Error("Set an upstream branch and push local commits before running t3w update --all.");
    if (Number(ahead.stdout.trim()) > 0) throw new Error("Push local commits before running t3w update --all.");
  }
  run("git", ["pull", "--ff-only"], root);
  const checks = fileURLToPath(new URL("./run-checks.mjs", import.meta.url));
  if (existsSync(checks)) run(process.execPath, [checks], root);
  run(process.execPath, [fileURLToPath(new URL("./install.mjs", import.meta.url))], root);
  runHooks(config, "update", []);
  if (!all) return [];
  const hosts = resolveRemoteHosts({ config, peers: peers ?? await discoverPeers() });
  if (!hosts.length) throw new Error("No linked computers found; configure updateHosts or link peers with t3w peer link.");
  const results = await Promise.all(hosts.map((host) => remote(host)));
  for (const result of results) {
    log(`\n=== ${result.label} (${result.ok ? "ok" : "FAILED"}) ===\n${result.output.trim()}`);
  }
  const failed = results.filter((r) => !r.ok).map((r) => r.label);
  if (failed.length) throw new Error(`Remote update failed on: ${failed.join(", ")}.`);
  return results;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const args = process.argv.slice(2);
  if (args.includes("--help") || args.includes("-h")) {
    console.log("t3w update [--all | --only NAME]\nPulls pushed t3-workflows commits, runs checks, links skill homes (including every account's skillHome), syncs shared and per-computer global instructions into each provider's instruction file, applies the other shared settings, and registers missing T3 providerInstances. --all copies this computer's ~/.config/t3-workflows/shared to every linked computer and applies the same update there over SSH.");
  } else if (args.includes("--only")) {
    runHooks(settings, "update", args);
  } else {
    const all = args.includes("--all") || args.includes("--all-hosts");
    runUpdate({ all }).catch((error) => { console.error(error.message); process.exitCode = 1; });
  }
}
