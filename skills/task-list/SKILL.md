---
name: task-list
description: Show and keep the user's one list of tasks over all masters, projects and computers, in the order they should be done. Use when the user asks for the list of tasks, what comes first or next, or says that a task goes earlier, later or off the list; and as a master whenever the user wants something new, an estimate changes, or a result is delivered.
---

# Task list

One list for all masters, kept by T3's companion and shown on T3's page "Tasks". The heavy queue
of every computer follows its order. The tool is `t3_tasks` (Claude Code: `mcp__companion__t3_tasks`).

## Show it

1. `t3_tasks` with `picture: true`, and `project` or `team` when the user asked for only that.
2. `html_render` with the returned `path` and `height`, title "Tasks".

Add no other text than what the user must decide or know. Never type the list out as well.

## Write a task

Write the result the user wants in their words, never a worker or a queue step. They read it without having read anything else: if it needs an explanation, write it again.
Start with the part they know, then the action, e.g. part `Map window`, what `open large maps without a pause`.

| Field | Meaning |
| --- | --- |
| `team` | Use the short name shown in the list to add or move a task to another team |
| `hours` | The work that is left, as the computers need it |
| `gb`, `cores`, `diskGb`, `card` | The most memory, processors and disk it takes on one computer at once, and whether it needs the graphics card |
| `group` | Tasks that matter equally much; a name stands for one group over all projects |
| `date` | When the user wants it. Leave it out when they named none |
| `waitsFor`, `othersWait` | Tasks that must be done before it; somebody outside the list waits for it |
| `steps` | Words that only its steps in the heavy queues have in their name, folder or command |

Writing, reading, planning and mail use **0 GB and 0 cores**. If an estimate is unknown, say so
instead of entering 1. With both zero and no graphics card, a task is **light** regardless of disk.
Start light tasks immediately alongside other work, without waiting for list order, memory or the
heavy queue. Only `waitsFor` can delay them.

**Points** put the list in order: importance, more when the date is near or something waits for the
task, less when it is long or takes much of a computer. Never correct points by a wrong estimate.

## Keep it true (masters)

- The user wants something new: `set` it before you start a worker, and give its id as `task` to
  `t3_start_allocated_assignment` or `t3_worker_send`.
- An estimate, a date or what it waits for changes: `set` with its `id` and only what changed.
- The user has the result: `done` with its id. It also ends by itself when its workers are settled, each
  reported its work done, and none of its steps runs or waits; a new worker opens it again.
- The answer names tasks untouched for a day or left by workers that reported no result: end or correct
  each; its `id` alone in `set` says that all of it is still right.
- Heavy steps: `heavy --task ID ...`, above all over SSH, where a step does not know its session.

## The user says earlier, later or stop

Only on the user's word, in the same turn, also for another master's task:

- "first": `set` with `first: true`. Earlier or later: `nudge` one higher or lower than it is, 0 for its usual place.
- A whole group matters more or less: `groups` with its name and `importance`.
- "stop that": stop its workers and waiting steps, then `done`. Taken off the list on the page, its
  master gets a message that says the same; do not take it up again by yourself.
