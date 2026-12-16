# Purge old settled sessions

Only when the user asks, and only on the computers they named. Never purge by
editing the database, and never purge just to test this procedure.

Call `t3_purge_settled_threads` with `settledForDays` once per computer
(`computer`, a label or environment ID, for another one). It is a dry run unless
`dryRun: false`: run it first and show the user what would go. It keeps pinned,
running, moving and owned sessions, sessions with queued work, and any session
that shares a native session with a kept one, each with its reason. A real run
deletes the sessions and their Claude and Codex transcripts; stock's hourly
storage sweep removes their checkpoint refs.

Stock also removes storage around sessions in Settings → Storage: settled and
merged worktrees, browser artifacts and logs, each after its own number of days.
Archiving (`t3_thread_organize`, `action: "archive"`) hides a session but frees
nothing.

## Report

For any cleanup the user asked for, from the real run's results, never a preview:

- Per computer: what was removed, kept and failed, with reasons, and the bytes
  freed. Group by computer → project, with workspace roots where project names
  are ambiguous; match by environment ID and thread ID, not title.
- A computer that was unreachable or not run is not zero. An interrupted or
  timed-out request is not a success.
