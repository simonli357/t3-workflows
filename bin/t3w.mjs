#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { accounts, models, settings, configPath, resolveProject, projectProfile } from "../skills/t3-fork-session/scripts/config.mjs";
import { T3Client } from "../skills/t3-fork-session/scripts/fork-session.mjs";
const [command, ...args] = process.argv.slice(2);
const routes = { release: "../release/cli.mjs", deploy: "../deploy/cli.mjs", move: "../skills/t3-fork-session/scripts/move-session.mjs", "worker-profile": "../skills/t3-fork-session/scripts/worker-profile.mjs", fork: "../skills/t3-fork-session/scripts/fork-session.mjs", capacity: "../skills/t3-fork-session/scripts/check-capacity.mjs", find: "../skills/t3-fork-session/scripts/find-session.mjs", "refresh-bases": "../skills/t3-fork-session/scripts/refresh-bases.mjs", peer: "../skills/t3-fork-session/scripts/peers.mjs", reports: "../skills/t3-fork-session/scripts/report-stats.mjs", install: "./install.mjs", doctor: "./install.mjs", update: "./update.mjs", "install-schedule": "./install-schedule.mjs", "update-clis": "./update-clis.mjs" };
try {
  if (command === "environment") {
    const client = new T3Client({ timeout: 30 });
    try { await client.connect(); console.log(JSON.stringify((await client.rpc("server.getConfig", {}).promise).environment)); }
    finally { await client.close(); }
  } else if (command === "profile") {
    const i = args.indexOf("--project");
    const explicit = i >= 0 ? args[i + 1] : undefined;
    let project = null;
    try { project = resolveProject(explicit); }
    catch (error) { if (explicit !== undefined || process.env.T3_WORKFLOWS_PROJECT) throw error; }
    console.log(JSON.stringify({ configPath, project, profile: project ? (projectProfile(project) ?? { baseProject: project, basePrompt: "understand project" }) : null, accounts, models }, null, 2));
  } else if (command === "spawn" || routes[command]) {
    const r = spawnSync(command === "deploy" ? "/home/simonli/.local/opt/node-v24.22.0/bin/node" : process.execPath, [fileURLToPath(new URL(routes[command === "spawn" ? "fork" : command], import.meta.url)), ...(command === "spawn" ? ["--fresh"] : []), ...(command === "doctor" ? ["--check"] : []), ...args], { stdio: "inherit" });
    if (r.error) throw r.error;
    process.exitCode = r.status ?? 1;
  } else {
    console.log("t3w release [--ref origin/main] [--dry-run] | release weekly [--onto REF] [--force] | release switchover --help | release trial ...\nt3w deploy help\nt3w profile [--project NAME_OR_PATH]\nt3w capacity [--cached]\nt3w spawn --project NAME_OR_PATH --provider ACCOUNT --model MODEL --name TITLE --task-file FILE --mcp-plan [--environment PEER]\nt3w fork --project NAME_OR_PATH --provider ACCOUNT --model MODEL --name TITLE --task-file FILE [--source-thread UUID] --mcp-plan\nt3w worker-profile --thread-id UUID [--provider ACCOUNT] [--model MODEL] [--effort EFFORT] [--environment PEER]\nt3w fork --self-fork --provider ACCOUNT --model MODEL --name TITLE --task-file FILE --handoff-plan\nt3w move NAME --to COMPUTER [--project NAME_OR_PATH_OR_ID] [--mcp-plan]\nt3w move --status REQUEST_ID [--cancel]\nt3w find NAME [--environment NAME]\nt3w reports [--hours 24] [--json]\nt3w peer link SSH_ALIAS --local-url URL --remote-url URL | peer list | peer check | peer remove NAME\nt3w refresh-bases --project NAME_OR_PATH [--apply]\nt3w environment | install | doctor | update [--all] | update-clis | install-schedule [--clis]");
    if (command && !["help", "--help", "-h"].includes(command)) process.exitCode = 1;
  }
} catch (error) { console.error(error.message); process.exitCode = 1; }
