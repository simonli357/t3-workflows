# Connection options, other worker controls, use outside T3

## Connection and project

The `t3w` commands use the running T3 server and its CLI's authentication. They
accept `--server`, `--home`, `--cli` and `--timeout SECONDS` (environment:
`T3_FORK_SERVER_URL`, `T3CODE_HOME`, `T3_FORK_CLI`; `T3_FORK_TOKEN` supplies a
bearer credential). Never print or commit credentials.

The project is `--project PROFILE_OR_PATH`, else the current checkout's primary
repository; outside a checkout it is required. Configuration is
`~/.config/t3-workflows/config.json` or `T3_WORKFLOWS_CONFIG`.

## Other worker controls

- `t3_worker_wait` waits up to 45 seconds for one assignment's `requestId`; a
  timeout cancels nothing.
- `t3_worker_control` pauses or resumes a worker's reports (`notifications`),
  cancels a queued assignment (`cancelRequestId`), switches its account or model
  (`modelSelection`), or accepts a profile change made in the UI
  (`adoptCurrentSettings: true`). Stop running work with T3's Stop control.
- `t3w reports [--hours N] [--json]` counts reports per master and worker from
  this computer's companion database, to spot assignments sliced too thin.
  `T3_COMPANION_HOME` selects another companion directory.

## Outside T3

`t3w spawn` creates a standalone session; `t3w fork --source-thread UUID` forks
one. It has no master and sends no reports: say so instead of inventing a master
ID. Fresh standalone sessions start as `approval-required` and `default`;
`--runtime-mode full-access` and `--interaction-mode plan` change that.
`--dry-run` validates without creating anything; `--wait completed` waits for a
short task instead of only for startup. Stock's own `t3 thread start`, `send`,
`show` and `list` do the same with provider instance IDs and model slugs instead
of account aliases.

Inside T3, missing worker tools mean the provider session must reconnect to the
companion. Do not fall back to a standalone session.
