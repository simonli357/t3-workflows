---
name: t3-weekly-update
description: Update our T3 to the newest upstream release with our patches - run the weekly build, fix patch conflicts and failed checks, test it, install it on every computer, and report. Use for the Monday scheduled run, or when asked to update T3, rebase the T3 patches, or install a T3 build that was held back.
---

# T3 weekly update

You own the result: the newest stable upstream T3 with all our patches, working on
every computer, or a short report of the one thing that stops it. Never hand the
user a conflict or a failed check to fix.

The script does the mechanical work; `~/t3-workflows/README.md`, "Weekly upstream
update", explains what it checks. The patches are branches on
`upstream.patchRemote` (`upstream.series` in `~/.config/t3-workflows/config.json`),
and the companion service is its `companion` branch.

## 1. Build and check

1. Pull `~/t3-workflows`. Compare upstream's newest stable release and the series
   heads with `~/.local/state/t3-workflows/upstream/weekly.json`.
2. In the background, with its log in your job: `t3w release weekly`. It takes an
   hour or more and changes nothing on any computer. After any stop, the same command
   goes on after the last finished step. "Already passed" means nothing
   is new: compare the version each computer serves with the commit in
   `weekly.json`, and if they match, report "T3 is up to date" and stop.
3. For a small change of our own between weekly updates (screens, texts), test what
   changed and run `t3w release weekly --quick`: it only builds, in about 5 minutes.
   The full run is for a new upstream release or a change to the server's data.
   Once it is installed and works, `t3w release weekly --publish JOB` offers it to other people's
   computers too; a full run publishes by itself.
4. If this computer is short of memory or busy, run it on another Linux computer, with
   `T3_WORKFLOWS_CONFIG` pointing at a copy of this computer's `config.json` in your job
   there and `VITEST_MAX_WORKERS=3 NODE_OPTIONS=--max-old-space-size=6144`. Copy the
   job's `outputs/{runtimes,linux,win}` back here before installing.
   A computer without T3 or our checkout can still do the build alone: name it in
   `upstream.buildOn` (README) and start the run here; the checks and trials stay here.

## 2. Fix what stops it

`~/.local/state/t3-workflows/upstream/weekly-failed.json` names the failing step, or
every conflicting patch with its files. Passing problems (a Git lock, a dropped connection, a
port in use) were already tried 4 times over 21 minutes, so find what keeps them there.

- **Conflict:** read upstream's change and the patch's own commit message, then port
  the patch to the new code. If upstream now does the same thing, drop the patch and
  say so in the report. Keep each patch a separate commit.
- **Private things found:** the run names the commit and the word. Replace it with an invented value in the patch
  that adds it.
- **Failed check or trial:** find the cause. Fix it in the patch that owns it, or in
  `~/t3-workflows` if the script is wrong. The full output of each check is in the job's
  `outputs/checks`. A failed test already ran twice, the second time alone. Never skip one, and
  report the ones that `secondTry` in `weekly.json` names. When GitHub refused the jobs, the checks ran on our own
  computers. A part with "no result" there found no room in time: start again, which runs only what has not passed.
- Put ported patches on a new `patches/v<new>` branch; leave the old branch as it is.
  For the other series, push the old head as `<branch>-v<old>` before replacing it.
- Run step 1 again until it passes. Never install a build that did not.

## 3. Test what the user uses

On a scratch server with copied data, never `~/.t3/userdata`: a new conversation
answers, an old one opens, and Fork, Delete settled threads, Usage, Computers,
Provider allocation and Move work. Read upstream's release notes for changes that
affect these or the companion. If T3's protocol changed, fix and push the companion
first. Delete the scratch threads.

## 4. Install

With `upstream.release` false in the config, report the build and what is new, ask
for a yes, and stop here. Continue once the user says yes. With `true`, go on.

Installing restarts T3 on that computer and interrupts its running turns and their
background commands. Install each one when no other session there is running a turn
or a background task. If one is busy, do the others, then use `schedule_task` (type
`once`, bound to this thread) to come back in an hour.

1. The other computers in `upstream.computers`, one after the other:
   `t3w release weekly --install JOB --computer NAME`
2. This computer last, because your own session runs there. Start it outside T3's service
   as your last action, then end the turn:
   `systemd-run --user --collect --unit=t3-weekly-install --setenv=PATH="$PATH" -p StandardOutput=append:JOB/outputs/install.log -p StandardError=append:JOB/outputs/install.log ~/.local/bin/t3w release weekly --install JOB --computer THIS_COMPUTER`
   Schedule a `once` task, bound to this thread, 15 minutes later to verify it.
3. On each computer check the version served at
   `http://127.0.0.1:3773/.well-known/t3/environment`, and that
   `node ~/.t3-companion/bin/manage.mjs doctor` shows every link connected. If the
   companion branch changed, run `manage.mjs update` there too.
4. On each computer run `release/cut_turns.py STOP` (STOP: when T3 stopped there, in UTC).
   It names the threads whose turn was cut and has not gone on; write each one a line so
   that it continues. On Windows expect some once more in the update from 400a79b8a24b:
   the version being closed does the closing, and the fix is in the next one.

`t3w release` goes back to the previous version by itself when the new one is
unhealthy. Find the cause before trying again.

## 5. Clean up and report

Delete the run's job and worktree on every computer by exact path, only after the
install is verified. Keep the previous runtime. Never touch the old fork's runtime or
`~/.t3/userdata/state.sqlite`.

Report in a few plain lines: the version now on each computer, what is new that the
user will notice, what you had to fix, and anything still broken.
