# Pins and allocation policy

## Pin what the user chose for this worker

In `t3_start_allocated_assignment`, and in `t3_allocate_account`, which previews
the same choice without starting anything:

- Account: `account`, its instance ID.
- Model: `model`, the exact model ID, with the table's effort (or the account
  pin's, when that is for this model); add `effort` to pin that too. `effort`
  alone keeps the table's model.
- Provider family: `driver` (such as `"claudeAgent"` or `"codex"`), only when
  the user asked for that family. Without it the server ranks the accounts of
  every enabled provider that has a table together, so never add it to steer
  the choice yourself.

A pin is exact and wins over the table, the account pins and Fable mode. When it
cannot run (drained, not offered, not valid) nothing starts and `reason` says
why; no other model or effort stands in. `chosen` in the result is what the
worker runs. Preserve every pin on retries.

## A pin ends after 24 hours

A pin is for the worker the user named. When he gives a choice for more than
one worker ("change the WORK workers to HOME Fable", "use TEAM from now on", "only
Opus"), it covers the workers he named and new starts for at most 24 hours from
his message. This holds for account, model, effort and computer.

- Note the time he said it, and name the pin and its end in your report each
  time you start a worker under it.
- After 24 hours stop pinning and let the server choose. Tell him in one line
  the first time. Never extend a pin yourself, and do not ask him to renew it.
- When unsure whether his words cover a new worker, do not pin.
- A choice that should last belongs in the allocation policy (order, goals,
  caps, Fable accounts), where he can see and change it: offer that instead of
  keeping a pin.
- In a handoff, pass a pin with the time it was given and when it ends. Never
  pass one that has ended.

## How the server chooses

Rate the hardest decision and the greatest consequence separately. Reading a
hard bug without editing can be 7/2. Watching training is 2/2, or 2/5 if the
worker may restart it. Drafting is not sending. Use the full brief when the
prompt only points to one. If the worker's authority is unclear, score the
work that is clearly assigned and keep the review boundary. Stakes of 8 or
more can add 15 minutes to the wait for a reset.

The table gives a model and effort for the scores. Each account's limits are
projected to the job's end (learned costs, every working session on the login,
outside use). The account furthest behind its daily goal (its Fable goal on its
Fable limit) leads; close ones on the same side follow the order. One that will
run out before the job ends takes part while it carries a real start (an hour,
two points): its workers then move to another account. That needs "Switch worker
accounts after a usage limit" on and no named account. Only a
used-up window, a provider rejection or a hard cap stops an account. Fitting
nowhere, a start waits for a reset within 30 minutes (45 at stakes 8+), else
takes the nearest rung that fits (two at most), else the fallback, else the
account lasting longest. A Codex account never changes model.

Without `driver`, every account that is on for workers, of each enabled
provider that has a table, is in that one ranking, each judged on its own family's table entry; each account
line names the model it was judged on. An account is kept out by
`workersOffAccounts` (its Workers switch), one list on the coordinator for every
computer.

Never retune the policy, clear errors, redeem reset credits or start test turns
to make an account usable. Forks, moves, follow-ups and handoffs keep their
account and model.

## Policy

`t3_allocation_policy` with no fields reads it. `account` is the alias or
instance ID and covers that login on every computer. It sets the preference
order and its margin, hard caps, daily goals, Fable goals, `fableWorkers`,
`paidCredits` (false: no worker runs on an account's paid credits unless that
account is named), the accounts workers may not use (`workersOffAccounts`, the
whole list), the ladder, the fallback, table entries (`showTable` returns one) and how long a
limited worker waits before changing model. Change it only when the user asks.

Fable mode is per Claude account: `fableAccounts` is the whole list of accounts
always in it, by alias or instance ID (`["HOME"]` for only HOME, `["SPARE", "TEAM"]` for
SPARE and TEAM, `[]` for none). A worker on one of them runs Fable low, medium or
high, only those stand in, and the account is out while its Fable limit is used
up. A Fable goal (`setFableGoals: [{account: "TEAM", percentPerDay: 14}]`, percent
of the Fable limit a day; `clearFableGoals` removes it) also puts an account in
Fable mode for an unpinned worker when it would end the job at or behind that
line on Fable and Fable fits there; ahead of it, the account runs the table's
choice. A worker on any other account gets the table's choice, and each account
is judged on what it would run. A pinned model is kept. Turning an account on
turns `fableWorkers` on, and `fableWorkers: false` empties the list and turns
off what a Fable goal would turn on.
