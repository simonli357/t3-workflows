# Quota, load and usage diagnostics

Read-only; none of this starts a worker or stops a start. The companion chooses
the account itself, so run these only when the user asks about capacity or a
choice needs explaining.

- `t3_allocate_account` previews the account, model, effort and computer a start
  would get, with the reason. Give `difficulty`, `stakes` and `hours` as for a
  start; it reserves nothing.
- `t3_recommend_computer` gives memory, CPU and working sessions on every linked
  computer and ranks those with a checkout of your own project, whose ID there
  is `projectId` (give `projectId` to ask about another project). An offline
  computer is listed with nulls, not zeros.
- `t3_usage_measurements` gives every account's quota windows and rates and
  recent turns with context size, timing and token costs (`lookbackHours`,
  `turnLimit`, `instanceId`, `threadId`). Quota rates are account-wide: do not
  attribute a change to one worker, or convert tokens or API prices into
  subscription percentages. Session age includes idle time.

From a terminal:

```bash
t3w capacity               # this computer, quotas refreshed first
t3w capacity --cached      # skip the provider refresh
t3w capacity --all-hosts   # add the configured peers
t3w capacity --load-only   # only agent counts by account, model and effort
```

- Each account lists its quota windows (used/remaining, reset time, reading age)
  and active sessions. `limitedSessions` and `limitedUntil` come from past
  provider rejections.
- `load.byModelEffort` separates `working`, `starting`, `waiting`,
  `backgroundOnly` and `uncertain`. Masters count too. A worker-style name is not
  proof of ownership; `t3_worker_list` gives your actual workers.
- A failed or unreachable computer is unknown, not zero. Check `complete` before
  estimating spare capacity. Never add quota percentages from different computers.

Peers are listed in `~/.config/t3-workflows/config.json` under
`capacity.remoteEnvironments`, each with `label`, SSH alias `ssh`, and `command`
(`node /path/to/t3-workflows/skills/t3-fork-session/scripts/check-capacity.mjs` on
that computer).
