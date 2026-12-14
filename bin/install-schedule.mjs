#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const clis = process.argv.includes("--clis");
const name = clis ? "t3-cli-update" : "t3-upstream-update";
const script = fileURLToPath(new URL(clis ? "./update-clis.mjs" : "../release/weekly.py", import.meta.url));
const description = clis ? "Update T3 provider CLIs and check accounts" : "Rebuild T3 on the newest upstream stable release with our patches";
if (process.platform === "win32" && clis) {
  execFileSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", `
    $ErrorActionPreference = 'Stop'
    $action = New-ScheduledTaskAction -Execute $env:T3W_NODE -Argument ('"' + $env:T3W_SCRIPT + '"') -WorkingDirectory $HOME
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 10am
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 25)
    # Normal priority keeps CLI startup within T3's auth timeout on busy desktops.
    $settings.Priority = 4
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
    Register-ScheduledTask -TaskName '${name}' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force
  `], { stdio: "inherit", env: { ...process.env, T3W_NODE: process.execPath, T3W_SCRIPT: script } });
} else {
  if (process.platform !== "linux") throw new Error("Install the weekly upstream update on the Linux coordinator only.");
  const directory = path.join(homedir(), ".config", "systemd", "user");
  mkdirSync(directory, { recursive: true });
  const searchPath = path.join(homedir(), ".local", "bin") + ":/usr/local/bin:/usr/bin:/bin";
  writeFileSync(path.join(directory, name + ".service"), `[Unit]
Description=${description}
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment="PATH=${searchPath}"
ExecStart="${clis ? process.execPath : "/usr/bin/python3"}" "${script}"
TimeoutStartSec=${clis ? "25min" : "5h"}
`);
  writeFileSync(path.join(directory, name + ".timer"), `[Unit]
Description=${clis ? "Weekly T3 CLI updates" : "Weekly T3 upstream update"}

[Timer]
OnCalendar=${clis ? "Sun" : "Mon"} *-*-* 10:00:00
Persistent=true
RandomizedDelaySec=10min

[Install]
WantedBy=timers.target
`);
  const systemctl = (...args) => execFileSync("systemctl", ["--user", ...args], { stdio: "inherit" });
  if (!clis) {
    // The weekly update replaces the old read-only upstream review.
    try { execFileSync("systemctl", ["--user", "disable", "--now", "t3-upstream-review.timer"], { stdio: "ignore" }); } catch { /* not installed */ }
    for (const unit of ["t3-upstream-review.timer", "t3-upstream-review.service"]) rmSync(path.join(directory, unit), { force: true });
  }
  systemctl("daemon-reload");
  systemctl("enable", "--now", name + ".timer");
  systemctl("list-timers", name + ".timer", "--no-pager");
}
