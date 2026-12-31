# T3 Workflows

Global Codex/Claude skill and CLI for fresh sessions, forked workers, and maintaining a custom T3 build. Requires Node 22+, Git, and authenticated T3/gh CLIs. Provider credentials stay in their existing homes.

Clone this repository into `~/t3-workflows`, create `~/.config/t3-workflows/config.json` from `profiles/config.example.json`, then run `node bin/install.mjs`. The installer links the whole skill directory into each configured account home and `~/.agents/skills`; it refuses to overwrite unrelated installations. On Windows it uses directory junctions and installs `~/.local/bin/t3w.cmd` (add that folder to user PATH). Start a new agent session to load the global skill.

```sh
t3w doctor
t3w profile --project shop
t3w capacity
t3w reports --hours 24
t3w update [--all]
```

What fits only one person's computers stays out of this repository, in `~/.config/t3-workflows`: `config.json` for one computer, and the `shared` folder for all of them. `shared/settings.json` holds settings every install shares, including `sharedInstructions`; `shared/accounts.json` holds the accounts, as in `profiles/accounts.example.json`. Per-computer global instructions live in `~/.config/t3-workflows/global-instructions.md` (override with `globalInstructionsFile` in `config.json`). `t3w update` (and `node bin/install.mjs`) combines both texts into a marked block (`<!-- BEGIN T3 MANAGED INSTRUCTIONS -->` ... `<!-- END T3 MANAGED INSTRUCTIONS -->`) in each account's own instruction file (Claude Code `CLAUDE.md`, Codex `AGENTS.md`, Antigravity `~/.gemini/GEMINI.md`, Pi `~/.pi/agent/AGENTS.md`, DeepSeek Harness `~/.dsh/AGENTS.md`), leaving all other content in those files untouched so new sessions pick up changes live without restarting T3. It also links (POSIX) or manifest-copies (Windows) `~/.gemini/GEMINI.md` into existing Antigravity profiles under `~/.t3/userdata/providers/antigravity`, migrates any enabled fork-era `globalInstructions` from T3 `settings.json` into `global-instructions.md`, and clears fork `sharedInstructions`/`globalInstructions` from `settings.json` so fork sessions do not receive them twice. Any other keys in `shared/settings.json` are still set in T3 `settings.json`, missing `providerInstances` from `shared/accounts.json` are registered, and every account's `skillHome` is linked alongside `skillHomes` and `~/.agents/skills`; existing `providerInstances` and all other settings stay untouched. To add an account across all computers, add its entry to `shared/accounts.json` and run `t3w update --all`, which copies the `shared` folder to every linked T3 peer over SSH and updates them all. Change shared instructions in `shared/settings.json` and per-computer instructions in `~/.config/t3-workflows/global-instructions.md`, not in T3 Settings.

`shared/claude-managed-settings.json` limits the models of every Claude Code session and subagent on a computer, on any account: `deniedModels` blocks the small and old ones, and `ANTHROPIC_DEFAULT_HAIKU_MODEL` and `ANTHROPIC_DEFAULT_SONNET_MODEL` say what the short names give instead, also for built-in agent types that ask for `haiku` by themselves. `t3w update` copies the file but does not install it: put it, as administrator, at `/etc/claude-code/managed-settings.json` (Windows: `C:\Program Files\ClaudeCode\managed-settings.json`). If that folder is new, open sessions read it only after `touch settings.json` in each account home. Raise the version there when a newer Sonnet comes out; the short names stay at the one named.

`spawn` creates a standalone fresh session and `fork --source-thread UUID` forks one, with account aliases from `shared/accounts.json` and model names from `references/models.json`. Inside T3, masters start and fork workers with the companion's `t3_start_allocated_assignment` and `t3_worker_spawn` instead.

```sh
t3w spawn --project /path/to/repo --provider SL --model sol --name review_worker_sol --task-file /path/to/task.txt --wait completed
```

Project resolution uses `--project` (profile name or path), then `T3_WORKFLOWS_PROJECT`, then the current primary Git checkout. It never infers a project from the installed skill location. Unknown projects use their own checkout. Profile names, paths, base prompts/names, account overrides and enabled accounts are configuration. Accounts live in `shared/accounts.json` and models in the skill's `references/models.json`; project naming policy lives in the selected profile. There is no scripted account ranking.

`T3_WORKFLOWS_CONFIG` overrides the config path. `skillHomes` lists account configuration roots. `instructionsSkip` lists the ones whose instruction files stay as they are, such as another person's account on that computer. `enabledAccounts` can limit the aliases used on a machine; other accounts are not assumed installed. The connection settings accept explicit server/home/CLI overrides as before.

Find and message sessions with the companion's `t3_session_find` and `t3_session_send`; move one with `t3_session_move`.

## Private things

These repositories are read by other people. `bin/check-private.mjs` refuses commits that add an email address or
anything on the list in `~/.config/t3-workflows/shared/private-words.txt` (names of people, computers, networks,
employers and customers, home paths), or that are not committed with GitHub's noreply address. `t3w release weekly`
runs it on the patches, and git before every push: `include.path` in the global git configuration names a file that
sets, for these remotes only, the identity and `core.hooksPath = ~/t3-workflows/hooks`. When it refuses, replace the
value with an invented one in the commit that adds it.

## Release this computer

T3 is upstream's newest stable release plus our patch series. `t3w release weekly` builds and checks
it (below), and `t3w release weekly --install JOB --computer NAME` installs that build on one computer
with `t3w release --line v2 --prebuilt-runtime DIR` (on Windows also `--desktop-build DIR`). To install a
checked build by hand, run that command on the computer itself. `--dry-run` prints the steps.
`--switch-at HH:MM` copies and prepares now and restarts T3 at that time (the computer's own clock).
`--settings FILE` writes the keys of that JSON object into the computer's `settings.json` while T3 is stopped: a
setting only the new version knows would not survive the old one.

The release stages the build beside the running server, switches, and checks health. The check fails
only for a named cause: `unresponsive` (no successful probe for `--unresponsive-seconds`, default 60,
or not ready within `--ready-seconds`), `wrong version`, `wrong migration ledger` or `exited`.
Single slow probes and logged event-loop stalls are counted in the result.

Linux activation runs outside the agents slice. On Windows, run it in desktop PowerShell or an
Interactive scheduled task; the desktop gets `--close-seconds` (default 600) to
close by itself and is never forced. A release never leaves the server down:
an abort before the switch starts the old version again, a failed health check
rolls back only while the live migration ledger and schema are unchanged, and
otherwise the new version stays up and the command exits non-zero with
"running but failed the health check". Only a server that cannot start is left
stopped, and the message gives the start command.

A release that did not finish leaves its job path in `runtime/t3w-deploy/release-in-progress.json`.
Run the same command again: when the installed version and ledger already match the
build, it checks health and clears the marker; any other leftover marker is refused for inspection.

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

An agent does this with the [t3-weekly-update skill](skills/t3-weekly-update/SKILL.md): a T3
scheduled task on one computer starts it on Mondays at 10:00. It runs `t3w release weekly`, fixes what
stops it, and installs the result. Each run takes the newest upstream
stable release and our patch series: the branches on `upstream.patchRemote` (a private
repository) listed in `upstream.series`, applied in that order, each based on an upstream stable
tag. `patches/v*` means the newest `patches/vX.Y.Z`, which is based on tag vX.Y.Z; a feature
series may keep its own branch. The run replays every series onto the new tag one patch at a
time, so a conflict names its patch and branch, and every conflicting patch is listed.

It then runs upstream's `check:changed` against the tag (lint, typecheck, knip and the tests beside
every changed file, so our patches' own tests run too) on GitHub's machines, in the private patch
repository: ten parallel jobs, about 6 minutes from start to result however busy this computer is, and never more than
15. `release/weekly-checks` holds the workflow and what each job does; the run pushes it to the branch `ci/checks`
and the commit to `refs/checks/source`, where upstream's own workflows do not start. One run takes about 50 of the
2,000 free Actions minutes a month. A check that no job names runs in the job `rest`. When a job comes near its
limit, change how the work is split there.

When GitHub starts no jobs, as when the month's minutes are used up, the run takes the same parts to our own computers
(`release/own_checks.py`), with 15 minutes of their own for all of it. `upstream.ownChecks`
lists those computers, each with the command of its queue for heavy work and the memory of each worker; the top of that file
names the keys. The first worker that its queue starts takes the longest part, so a computer that is busy, short of memory or
gone leaves its parts to the others. A part that failed runs once more, alone on its computer. What passed is kept in the
state folder and counts for every later run with the same files, base and checks, so a check on the evening before saves
the time of the run itself. On a Windows computer
these parts run in its Linux; the trial of the Windows runtime below stays on Windows itself. The word
`t3-weekly-checks` is in every command, for a queue that can let named work go first. Each worker keeps its
checkout for the next run in the computer's `folder` there. A new one takes minutes, on a busy computer most of the 15, so
rehearse the first: `t3w release weekly --check COMMIT BASE --job JOB` does only these checks.

The run then builds the Linux and Windows runtimes
with upstream's release scripts, with the resource monitor from upstream's checked release
archives. The Linux runtime starts in the trial sandbox on a snapshot of this computer's
`state.sqlite`. The Windows one starts on the computer in `upstream.windows`, in a job there, on a
snapshot of its data with the trial's isolation, and is then stopped. Stock upstream refuses the
fork's database, so until the switch `upstream.carryOver` (`BRANCH:FILE` on the patch remote)
names the SQL that prepares both copies the way the switch will; without it both start from
`statev2.sqlite`. The migration ledger the trial ends with goes into the build, and a release checks
each computer's V2 database against it. The Windows desktop app is built too. A package that names a folder of
this computer stops the run as soon as it is built. Each large copy first checks the free disk space.
The Linux trial holds the database once: its snapshot becomes the trial's own database.

On a day when this computer has no room for the build, `upstream.buildOn` names another Linux computer: `name`, `ssh`,
`folder`, its `queue` for heavy work with `{gb}`, and `gb` (8 without). The commit and these scripts go to its `folder`, the
packages and the build run there through its queue, and the three archives come back. It needs Git, Python, rsync and, for
the Windows desktop app, wine and libsecret-1-dev: no sign-in and none of our configuration. The checks before the build and both trials after
it stay here, where the data is. Its folder keeps the packages and the finished steps for the next start.

When everything passes, the first series, rebased, is pushed as `patches/v<new>`, and the build is
published for other people's computers: a release on the patch remote, and on its `main` this package
(without what `.gitattributes` keeps back) and the folders `companion`, `storage` and `queue` of the `companion` branch. The one
command in the README there runs `t3w release setup`, which installs, updates, repairs or goes back. After T3 it installs storage
and the queue with `companion/programs/programs.py`; a problem there is said in a sentence and does not stop T3, nor the reverse. The README, the install
scripts and `kit` on `main` are edited there. `--publish JOB` publishes a `--quick` build once it is
installed and works, or a build whose steps were run by hand: when its job has passed the checks and both trials, the
next run does not build it again. Nothing is installed on our computers until `--install`. The skill installs without asking only with `upstream.release: true`;
otherwise it reports the build and waits for a yes.

A problem that can pass by itself is tried again after 1, 5 and 15 minutes: another process's Git lock, a
dropped connection, a port in use, a step killed for lack of memory. A Git lock that no process has open is
removed from the run's own worktree. Test files that fail are run once more, alone, and a job that GitHub loses is
repeated once, both within the 15 minutes. `retries` and `secondTry` in
`weekly.json` name everything that needed another try, and `notRun` the changed test files that vitest does not know. Each build has 4 hours. A run says so when it is ended for its memory.

Any other failure stops the run: nothing is pushed or installed.
`~/.local/state/t3-workflows/upstream/weekly-failed.json` holds the cause and the conflict diffs, and a critical
desktop notification names the failing step, or each conflicting patch with its files, at most once a day for the
same release. Start the same command again to go on: it takes the unfinished job again and, for the same commits,
skips what finished there, down to each job of the checks that has passed (`outputs/steps.json`, and `outputs/checks` with the
full output of every check). New commits start from the beginning, with the packages that job has.

A run whose series and release already passed does nothing. `t3w release weekly --force`
reruns it, and `--onto REF` tries another target without pushing. `--quick` only builds, in about
5 minutes: for a small change of ours that was already tested and adds no migration, on the
release that last passed in full. The next weekly run still checks it in full.

To work across machines, link their T3 servers once with `t3w peer link SSH_ALIAS --local-url URL --remote-url URL` (plain http only to `*.ts.net` names; otherwise https) and pair their companions with `manage.mjs join`; see the skill's [linked computers](skills/t3-fork-session/references/linked-computers.md). `t3w peer check` retests both directions; `--access` (default full-access) applies on both sides, and companion worker actions need full access.

For worker profile changes, `t3w worker-profile --thread-id UUID --provider AD --model sol` prints validated `t3_worker_control` input. For orchestration succession and user-requested reclaim of selected handed-off workers, see the global skill’s [handoff workflow](skills/t3-fork-session/references/orchestrator-handoff.md).

Peer messages are sent on the first call, from the authenticated sender; the
recipient is checked again at delivery. Normal worker assignments and
reports retain their dedicated tools. On `workerRetirementWarning` servers, a
retired session can launch and supervise new workers; its first successful action
returns one informational warning, remembered across restarts. No confirmation
or reclaim is needed for new workers. `t3_worker_reclaim` restores selected
previously transferred workers when a new direct user instruction requests it
(`workerReclaim` capability).

A copied-data V2 trial can run alongside the live custom release on Linux. See [side-by-side V2 trial](docs/v2-trial.md) for lifecycle commands, archived refresh, containment and the separate parity gate.
