#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const clis = process.argv.includes("--clis");
const name = clis ? "t3-cli-update" : "t3-upstream-review";
const script = fileURLToPath(new URL(clis ? "./update-clis.mjs" : "./check-upstream.mjs", import.meta.url));
const description = clis ? "Update T3 provider CLIs and check accounts" : "Review upstream T3 releases without installing updates";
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
  if (process.platform !== "linux") throw new Error("Install the weekly upstream review on the Linux coordinator only.");
  const directory = path.join(homedir(), ".config", "systemd", "user");
  mkdirSync(directory, { recursive: true });
  const searchPath = clis ? path.join(homedir(), ".local", "bin") + ":/usr/local/bin:/usr/bin:/bin" : process.env.PATH;
  writeFileSync(path.join(directory, name + ".service"), `[Unit]
Description=${description}
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment="PATH=${searchPath}"
ExecStart="${process.execPath}" "${script}"${clis ? "" : " --review"}
TimeoutStartSec=25min
${clis ? "" : "Restart=on-failure\nRestartSec=1h\n"}`);
  writeFileSync(path.join(directory, name + ".timer"), `[Unit]
Description=${clis ? "Weekly T3 CLI updates" : "Weekly upstream T3 review"}

[Timer]
OnCalendar=${clis ? "Sun" : "Mon"} *-*-* 10:00:00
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
