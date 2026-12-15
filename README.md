# T3 Workflows

Global Codex/Claude skill and CLI for fresh sessions, forked workers, and maintaining a custom T3 build. Requires Node 22+, Git, and authenticated T3/gh CLIs. Provider credentials stay in their existing homes.

Clone this private repository into `~/t3-workflows`, create `~/.config/t3-workflows/config.json` from `profiles/config.example.json`, then run `node bin/install.mjs`. The installer links the whole skill directory into each configured account home and `~/.agents/skills`; it refuses to overwrite unrelated installations. On Windows it uses directory junctions and installs `~/.local/bin/t3w.cmd` (add that folder to user PATH). Start a new agent session to load the global skill.

```sh
t3w doctor
t3w profile --project scandy
t3w capacity
t3w find 'c344_camera_sol'
t3w find 'c344_camera_sol' --messages 1
t3w refresh-bases --project scandy --apply
t3w update [--all]
```

`shared-settings.json` holds settings every install shares, including `sharedInstructions`. Per-computer global instructions live in `~/.config/t3-workflows/global-instructions.md` (override with `globalInstructionsFile` in `config.json`). `t3w update` (and `node bin/install.mjs`) combines both texts into a marked block (`<!-- BEGIN T3 MANAGED INSTRUCTIONS -->` ... `<!-- END T3 MANAGED INSTRUCTIONS -->`) in each account's own instruction file (Claude Code `CLAUDE.md`, Codex `AGENTS.md`, Antigravity `~/.gemini/GEMINI.md`, Pi `~/.pi/agent/AGENTS.md`, DeepSeek Harness `~/.dsh/AGENTS.md`), leaving all other content in those files untouched so new sessions pick up changes live without restarting T3. It also links (POSIX) or manifest-copies (Windows) `~/.gemini/GEMINI.md` into existing Antigravity profiles under `~/.t3/userdata/providers/antigravity`, migrates any enabled fork-era `globalInstructions` from T3 `settings.json` into `global-instructions.md`, and clears fork `sharedInstructions`/`globalInstructions` from `settings.json` so fork sessions do not receive them twice. Any other keys in `shared-settings.json` are still set in T3 `settings.json`, missing `providerInstances` from `skills/t3-fork-session/references/accounts.json` are registered, and every account's `skillHome` is linked alongside `skillHomes` and `~/.agents/skills`; existing `providerInstances` and all other settings stay untouched. To add an account across all computers, add its entry to `skills/t3-fork-session/references/accounts.json`, commit and push, then run `t3w update --all` (which updates this computer and every linked T3 peer over SSH). Change shared instructions in `shared-settings.json` and per-computer instructions in `~/.config/t3-workflows/global-instructions.md`, not in T3 Settings.

`spawn` creates a fresh session without a base; `fork` inherits context from a configured base or `--source-thread UUID`. Both accept the session helper's options (`spawn` adds `--fresh`). Inside T3, use `--mcp-plan` and pass the result to `t3_worker_spawn` for managed ownership, reports and follow-ups. Managed fresh creation requires a server advertising `workerFreshSessions`; the planner checks this before returning input. Global installation does not replace the server's custom worker tools. They run on the custom stable build; preserve their behavior when integrating selected upstream changes.

```sh
t3w spawn --project /path/to/repo --provider SL --model sol --name review_worker_sol --thread-id DESTINATION_UUID --task-file /path/to/task.txt --mcp-plan
```

Project resolution uses `--project` (profile name or path), then `T3_WORKFLOWS_PROJECT`, then the current primary Git checkout. Forks map that checkout to the configured base project; fresh sessions use the repository itself. It never infers a project from the installed skill location. Unknown projects use their own checkout. ScandyAutonomy and ScandyControl intentionally share fork bases in ScandyControl. Profile names, paths, base prompts/names, account overrides and enabled accounts are configuration. Default account/model profiles live in the skill's `references/accounts.json`; project naming policy lives in the selected profile. There is no scripted account ranking.

`T3_WORKFLOWS_CONFIG` overrides the config path. `skillHomes` lists account configuration roots. `enabledAccounts` can limit the aliases used on a machine; other accounts are not assumed installed. The connection settings accept explicit server/home/CLI overrides as before.

`find` returns the latest 3 individual user prompts/final replies by default. Choose
`--messages 1`, `--messages 3` or `--messages 5`; the server and helper enforce a
hard cap of **15**. Intermediate assistant updates require `--include-intermediate`.
`--chars` caps the full JSON response (default 16,000, maximum 64,000), including
metadata. Older pages and long-message continuations are explicit. This read path
requires a server advertising `boundedSessionHistory`.

## Release this computer

Run `t3w release` (default `--ref origin/main`) on the computer being updated.
It builds the pushed fork commit in a Workenv job with Node 26.8.2, rehearses
pending migrations on a temporary `VACUUM INTO` copy, then activates and checks
the server. Existing native sidecars are retained; changed dependency versions
require native packaging first. `--dry-run` prints the steps without changing
the installation. `--help` lists path overrides and the migration/health limits
(defaults: 60 seconds, 120 seconds, 2-second probe timeout).

The health check fails only for a named cause: `unresponsive` (no successful
probe for `--unresponsive-seconds`, default 60, or not ready within
`--ready-seconds`), `wrong version`, `wrong migration ledger` or `exited`.
Single slow probes and logged event-loop stalls are counted in the result.

Linux activation runs outside the agents slice. On Windows, run
`node "$HOME\t3-workflows\bin\t3w.mjs" release` in desktop PowerShell or an
Interactive scheduled task; the desktop gets `--close-seconds` (default 600) to
close by itself and is never forced. A release never leaves the server down:
an abort before the switch starts the old version again, a failed health check
rolls back only while the live migration ledger and schema are unchanged, and
otherwise the new version stays up and the command exits non-zero with
"running but failed the health check". Only a server that cannot start is left
stopped, and the message gives the start command.

Unfinished existing deployment claims block the command. A release that did not
finish leaves its job path in `runtime/t3w-deploy/release-in-progress.json`.
Run `t3w release` again: when the installed version and ledger already match the
commit, it checks health and clears the marker without rebuilding; any other
leftover marker is refused for inspection.

## Move a computer from the fork to upstream, and back

`t3w release switchover --job JOB --runtime DIR --kit DIR` (on Windows also `--desktop-build DIR`)
replaces the fork (T3 V1) with a build from the weekly upstream update. It checks the disk, stages
the build beside the running server, stops the server, keeps copies of the small files upstream
rewrites (settings, secrets, keybindings), moves a leftover `statev2.sqlite` aside, prepares the V2
copy with the kit's `prepare-v2.sql`, starts the new build and waits for the history import. The kit
is a private folder; its `kit.py` adds what only this installation needs. The fork's `state.sqlite`
and runtime stay where they are and are never written. If any step fails, the fork starts again.

`t3w release switchover --job JOB --rollback` goes back with one command. What was written since
the switch stays in `statev2.before-rollback-*.sqlite`.

On Windows the signed-in desktop session must run it. The whole desktop folder is swapped under the
installed path, so shortcuts keep working. The new server runs once without the app, because the
app gives up on a server that is still importing.

Rehearse first: `--rehearsal --prepare` copies this computer's home into the job and starts the fork
on the copy with its own service or app and port; `--rehearsal` with the normal arguments then
switches that copy. The live home is only read, through `VACUUM INTO`.

## Weekly CLI updates

Run `t3w update` and then `t3w install-schedule --clis` on each computer. This schedules
`t3w update-clis` for Sunday at 10 am local time, with catch-up after downtime and
up to ten minutes of jitter on Linux. The upstream update has its own schedule.

The job checks native Claude Code and Antigravity in `~/.local/bin` and global npm
Codex against the publishers' latest releases. It runs their installers only for
a mismatch, checks startup and refreshes the enabled accounts in T3. Set T3's
Antigravity executable to the native CLI if a managed runtime takes precedence.
The job never restarts T3 or stops sessions. Only failures notify the desktop.
Inspect `journalctl --user -u t3-cli-update` on Linux or the `t3-cli-update`
task in Windows Task Scheduler. Run `t3w update-clis` for a manual check.

## Weekly upstream update

`t3w install-schedule` (on one Linux coordinator) installs the `t3-upstream-update` timer:
Mondays at 10:00 local time, with catch-up after downtime. Each run takes the newest upstream
stable release and our patch series: the branches on `upstream.patchRemote` (a private
repository) listed in `upstream.series`, applied in that order, each based on an upstream stable
tag. `patches/v*` means the newest `patches/vX.Y.Z`, which is based on tag vX.Y.Z; a feature
series may keep its own branch. The run replays every series onto the new tag one patch at a
time, so a conflict names its patch and branch, and every conflicting patch is listed.

It then runs upstream's `vp run check:changed <tag>` (lint, typecheck, knip and the tests beside
every changed file, so our patches' own tests run too) and builds the Linux and Windows runtimes
with upstream's release scripts, with the resource monitor from upstream's checked release
archives. The Linux runtime starts in the trial sandbox on a snapshot of this computer's
`state.sqlite`. The Windows one starts on the computer in `upstream.windows`, in a job there, on a
snapshot of its data with the trial's isolation, and is then stopped. Stock upstream refuses the
fork's database, so until the switch `upstream.carryOver` (`BRANCH:FILE` on the patch remote)
names the SQL that prepares both copies the way the switch will; without it both start from
`statev2.sqlite`. The migration ledger the trial ends with goes into the build, and a release checks
each computer's V2 database against it. The Windows desktop app is built too. Each large copy first checks the
free disk space.

When everything passes, the first series, rebased, is pushed as `patches/v<new>`. Only with
`upstream.release: true` does the run then call `t3w release --line v2 --prebuilt-runtime` on each
of `upstream.computers` in order; on Windows it runs as an interactive scheduled task.
`"dry-run"` runs `t3w release --dry-run` there instead. The release stays off until the three
computers switch to the new setup.

The first failure stops the run: nothing is pushed or installed. A critical desktop notification
names the failing step, or each conflicting patch with its files, and
`~/.local/state/t3-workflows/upstream/weekly-failed.json` holds the details and the conflict
diffs. A run whose series and release already passed does nothing. `t3w release weekly --force`
reruns it, and `--onto REF` tries another target without pushing. Logs are in
`journalctl --user -u t3-upstream-update`.

`customizations.json` remains the fork's feature ledger for the parity check.

To work across machines, link their T3 servers once with `t3w peer link SSH_ALIAS --local-url URL --remote-url URL` (tailnet-only HTTPS addresses, for example Tailscale Serve). Masters can then spawn and manage workers and message sessions on the other machine; see the skill's linked-environments section. `t3w peer check` retests both directions. The scripts read the server's orchestration protocol from `/.well-known/t3/environment`: on T3 V2 the servers hold the links themselves (`t3w peer link ... [--access read-only|approval-required|auto-accept-edits|auto|full-access]`, default full-access, applied on both sides; peer requests such as placement advice, remote workers and moves need a full-access link; `peer list` shows each link's status and expiry), and `--environment NAME` workers and moves are planned through the local server, which resolves the other computer's checkout of a project from its repository. A V1 server keeps the bearer tokens in `peer-environments.bin`; a V1 and a V2 server cannot be linked to each other.

For worker profile changes, use `t3w worker-profile --thread-id UUID --provider AD --model sol` to generate validated `t3_worker_control` input. For orchestration succession and user-requested reclaim of selected handed-off workers, see the global skill’s [handoff workflow](skills/t3-fork-session/references/orchestrator-handoff.md).

Peer messages are sent on the first call, from the authenticated sender; the
recipient is checked again at delivery. Normal worker assignments and
reports retain their dedicated tools. On `workerRetirementWarning` servers, a
retired session can launch and supervise new workers; its first successful action
returns one informational warning, remembered across restarts. No confirmation
or reclaim is needed for new workers. `t3_worker_reclaim` restores selected
previously transferred workers when a new direct user instruction requests it
(`workerReclaim` capability).

A copied-data V2 trial can run alongside the live custom release on Linux. See [side-by-side V2 trial](docs/v2-trial.md) for lifecycle commands, archived refresh, containment and the separate parity gate.
