#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

if (!process.argv.includes("--clis")) throw new Error("Only --clis is a system timer. T3 runs the upstream update as a scheduled task with the t3-weekly-update skill.");
const name = "t3-cli-update";
const script = fileURLToPath(new URL("./update-clis.mjs", import.meta.url));
if (process.platform === "win32") {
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
  const directory = path.join(homedir(), ".config", "systemd", "user");
  mkdirSync(directory, { recursive: true });
  const searchPath = path.join(homedir(), ".local", "bin") + ":/usr/local/bin:/usr/bin:/bin";
  writeFileSync(path.join(directory, name + ".service"), `[Unit]
Description=Update T3 provider CLIs and check accounts
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment="PATH=${searchPath}"
ExecStart="${process.execPath}" "${script}"
TimeoutStartSec=25min
`);
  writeFileSync(path.join(directory, name + ".timer"), `[Unit]
Description=Weekly T3 CLI updates

[Timer]
OnCalendar=Sun *-*-* 10:00:00
Persistent=true
RandomizedDelaySec=10min

[Install]
WantedBy=timers.target
`);
  const systemctl = (...args) => execFileSync("systemctl", ["--user", ...args], { stdio: "inherit" });
  systemctl("daemon-reload");
  systemctl("enable", "--now", name + ".timer");
  systemctl("list-timers", name + ".timer", "--no-pager");
}
