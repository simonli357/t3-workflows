#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { homedir, hostname } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { T3Client } from "../skills/t3-fork-session/scripts/fork-session.mjs";

const windows = process.platform === "win32";
const bin = path.join(homedir(), ".local", "bin");
const cli = (name) => path.join(bin, windows ? name + ".exe" : name);
const manifest = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/";
const releases = {
  claudeAgent: {
    url: "https://downloads.claude.ai/claude-code-releases/latest",
    plainText: true, command: cli("claude"), install: [cli("claude"), "install", "latest"],
  },
  codex: {
    url: "https://registry.npmjs.org/@openai/codex/latest",
    command: "codex", install: ["npm", "install", "--global", "@openai/codex@latest"],
  },
  antigravity: {
    url: manifest + (windows ? "windows" : "linux") + "_amd64.json",
    command: cli("agy"), install: [cli("agy"), "update"],
  },
};

function run(command, ...args) {
  // npm and Codex are .cmd shims on Windows. Only pass fixed arguments to cmd.
  const shim = windows && (command === "npm" || command === "codex");
  return execFileSync(shim ? "cmd.exe" : command, shim ? ["/d", "/c", command + ".cmd", ...args] : args, {
    encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], windowsHide: true, timeout: 300_000,
  }).trim();
}

export async function upgrade({ url, plainText, command, install }, execute = run, request = fetch) {
  const response = await request(url, { signal: AbortSignal.timeout(30_000) });
  if (!response.ok) throw new Error("release lookup failed, HTTP " + response.status);
  const latest = plainText ? (await response.text()).trim() : (await response.json()).version;
  if (!/^\d+\.\d+\.\d+$/.test(latest)) throw new Error("invalid release version");
  const version = () => execute(command, "--version").match(/\b\d+\.\d+\.\d+\b/)?.[0];
  let current;
  try { current = version(); } catch { /* Try the installer if startup failed. */ }
  if (current !== latest) {
    execute(...install);
    if (version() !== latest) throw new Error("expected " + latest + " after update");
  }
  return latest;
}

export function accountFailures(settings, providers, versions) {
  const failures = [];
  const configured = { ...settings.providerInstances };
  for (const driver of Object.keys(releases)) {
    configured[driver] ??= { driver, enabled: settings.providers?.[driver]?.enabled };
  }
  for (const [id, entry] of Object.entries(configured)) {
    if (entry.enabled && Object.hasOwn(releases, entry.driver) &&
        !providers.some(p => p.instanceId === id && p.enabled && p.driver === entry.driver)) {
      failures.push(id + " missing from T3");
    }
  }
  for (const p of providers) {
    if (!p.enabled || !Object.hasOwn(releases, p.driver)) continue;
    // Codex profiles on another provider (DeepSeek) have no OpenAI login. T3 V1 calls them apiKey; V2 gives no type.
    const key = p.driver === "codex" && ["apiKey", undefined].includes(p.auth.type) && p.auth.status === "unknown";
    if (p.status !== "ready" || !(key || p.auth.status === "authenticated")) {
      failures.push(p.instanceId + " " + p.status + " (" + p.auth.status + ")");
    } else if (versions[p.driver] && p.version !== versions[p.driver]) {
      failures.push(p.instanceId + " T3 uses " + p.version + ", expected " + versions[p.driver]);
    }
  }
  return failures;
}

function notify(message) {
  const title = "T3 CLI update failed on " + hostname();
  if (!windows) return run("notify-send", title, message);
  run("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", `
    $ErrorActionPreference = 'Stop'
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
    $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
    $xml.GetElementsByTagName('text').Item(0).AppendChild($xml.CreateTextNode('${title.replaceAll("'", "''")}')) > $null
    $xml.GetElementsByTagName('text').Item(1).AppendChild($xml.CreateTextNode('${message.replaceAll("'", "''")}')) > $null
    $app = (Get-StartApps | Where-Object AppID -like '*\\WindowsPowerShell\\v1.0\\powershell.exe' | Select-Object -First 1).AppID
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
  `);
}

async function main() {
  const failures = [];
  const versions = {};
  for (const [driver, release] of Object.entries(releases)) {
    try {
      versions[driver] = await upgrade(release);
      console.log(driver, versions[driver]);
    } catch (error) {
      failures.push(driver + " update or startup failed");
      console.error(error.message);
    }
  }
  const client = new T3Client();
  try {
    await client.connect();
    const settings = await client.rpc("server.getSettings", {}).promise;
    // Antigravity's ordinary health check only initializes ACP. Fetch its
    // model catalog to actually exercise the saved Google sign-in.
    let { providers } = await client.rpc("server.refreshProviders", {}).promise;
    for (const { instanceId, driver, enabled } of providers) {
      if (!enabled || driver !== "antigravity") continue;
      try {
        ({ providers } = await client.rpc("server.refreshProviders", { instanceId, refreshModels: true }).promise);
      } catch {
        failures.push(instanceId + " could not verify sign-in");
      }
    }
    failures.push(...accountFailures(settings, providers, versions));
    for (const p of providers) {
      if (p.enabled && Object.hasOwn(releases, p.driver)) console.log(p.instanceId, p.version, p.status, p.auth.status);
    }
  } catch {
    failures.push("could not check T3 accounts");
  } finally {
    await client.close().catch(() => failures.push("could not close T3 connection"));
  }
  if (failures.length) {
    process.exitCode = 1;
    console.error(failures.join("\n"));
    notify(failures.join(", "));
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main();
