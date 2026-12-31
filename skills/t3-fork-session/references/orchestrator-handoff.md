# Switch, renew, hand off, reclaim

Each keyword below authorizes the action without further questions. Keep every
profile constraint the user did not change.

## "switch WORKER to ACCOUNT [model] [effort]"

Keeps the session and its conversation.

Call `t3_worker_control` with `threadId` and `modelSelection`
(`{instanceId, model, options}`, for example
`{"instanceId": "claude_work", "model": "claude-sonnet-5-6", "options": [{"id": "effort", "value": "low"}]}`).
Keep every value the user did not change.

A running turn finishes on the old profile: the result shows
`pendingModelSelection` until the turn ends, then the switch applies. A turn that already stopped is not
retried: resume it with `t3_worker_send`. An assignment queued behind a usage
limit starts on the new account at once. Another provider receives a summary, not
the native history. The title keeps its old model suffix.

## "renew WORKER [on ACCOUNT [model]]"

Replaces the worker with a new session, fresh unless the user says to fork it.

1. Wait until the worker has no running turn (the user can Stop it).
2. Write its full assignment, progress, branch and worktree, evidence and next
   steps to a file, with the 5-minute wait line and only rules the user gave.
3. Start the replacement as any new worker (`t3_worker_spawn` with the old
   worker as `sourceThreadId` when it should keep the conversation).
   If the name would not change, add 2 to the keyword (`c344_camera_opus` →
   `c344_camera2_opus`).
4. Settle the old worker.

## "renew yourself"

Hands this master and its workers to a successor. Defaults: same project, account,
model and effort; fresh context; the title's generation number incremented, or 2
appended (`simulator7_work_master` → `simulator8_work_master`, `camera_stream_bug` →
`camera_stream_bug2`). "From base" forks the account's base. The successor must
be on this computer.

A working-time warning does not require this. When automatic renewal is enabled
T3 starts the successor itself: never create a competing one.

1. Act on reports that need a decision now, or list them in the prompt.
2. Write the prompt below to a temporary file.
3. With one ID from `node -p 'crypto.randomUUID()'` as the retry key, call
   `t3_orchestrator_handoff` with `threadId` (that ID), `title` and `prompt` (the
   file's text). Leave `modelSelection` out: the successor then runs on your own
   account, model and effort, which you cannot see yourself. When the user named
   another one, give only that part, for example
   `{"options": [{"id": "effort", "value": "high"}]}`. If the tool still asks for
   `modelSelection`, copy it from `t3_thread_configure` called without input.
   `projectId` only for another project of this computer. Use `selfFork: true`
   only when the user asks to keep the full history: it copies what renewal is
   meant to shed. After a self-fork, end the turn.
4. The result's `threadId` is the successor and `modelSelection` what it runs on.
   A `note` says that this differs from yours: set it back unless the user named
   it. Your question worker goes to the successor too, under its name: never
   start another.
5. Give the user the successor's title and ID, stop guards that wake this
   session, and end the turn.
6. When the successor sends its understanding and questions, answer once as it
   asks, and do nothing else.

Results: `completed` means the workers moved and the successor's first turn is
queued, not that it ran. Check `startupState` and `startupError`; on a startup
failure resume that same session, never start another successor. `queued` means
this session is still busy. `error` may have moved some workers already: fix the
cause and retry the identical input and ID, or cancel it.
`t3_orchestrator_handoff_status` inspects a handoff; `cancel=true` stops one that
has not completed and gives every worker back to this session, so ownership
changes work again. If it names workers it could not return yet, call it again.

Afterwards the workers and their future reports belong to the successor. Do not
forward stray messages to it or to past masters. If the user gives this session
new work, create and supervise new workers directly, without asking and without
reclaiming.

### Prompt

One to three pages. Point to files, branches, PRs and reports instead of pasting
them. The tool puts everything the user typed himself, to you and to the masters
before you, in front of your prompt, and your prompt under a heading that says it
does not bind. So do not restate his instructions or turn your own sentences into
rules: name each decision of yours as yours, with the reason.

```text
You are <successor title> (<successor ID>), the new master, taking over from
<old title> (<old ID>). Its workers are now yours and report to you.

Objective: the user's goal in their words, and what finished means.
My decisions so far, each with its reason.
Pins and permissions with an end: when the user gave them and when they end (a
  worker pin ends 24 hours after he gave it; drop it if that has passed).
Workers, one line each: title, ID, environment, account/model, assignment, state,
  next check.
Peers you coordinate with: title, ID, environment, what they expect.
Open items and next actions, in order.
Evidence: paths to reports, branches, PRs, logs.
Guards that wake the master, with the command to restart them for <successor ID>.
First step: check your understanding with me once, with up to 10 questions
  ("Check with the old master" in orchestrator-handoff.md of t3-fork-session).
```

The successor lists its workers and reads them before any follow-up, restarts the
guards, and sends a peer its new ID only when coordination requires it. It does
not announce the change to workers.

### Check with the old master

In its first turn, after reading the prompt, the files it names and its workers,
the successor sends the old master one message with `t3_session_send` (`to` the
old master's ID; the successor's messages reach it, everyone else's go to the
successor):

1. Its understanding in at most ten lines: the goal, what runs, what comes next,
   what the user ruled out, what is not to be reopened.
2. Up to 10 numbered questions that the prompt, the files and the old
   conversation do not answer. Fewer is fine, none is allowed.
3. The line: "Answer from what you know, in one message to me with
   `t3_session_send`: correct my understanding, answer each number in one or two
   sentences or say you don't know, add what I missed. Do no other work."

One round only: the old master's context is large and every message reads it
again. Urgent work goes on while the answer is awaited; anything the user must
approve or that cannot be undone waits for it. If no answer comes within 15
minutes, or the old master's account is used up, read its conversation with
`t3_thread_read` instead. A question about the user's wishes that neither
answers goes to the user, never into a guess.

## "reclaim WORKERS"

A former master takes back selected workers it handed off: call
`t3_worker_reclaim` with `workerThreadIds` and a stable `clientRequestId`. No
user approval is needed. The successor keeps its other workers. Running work is
not interrupted and nothing new is sent, so read each worker before following up.

## Assign, transfer or release ownership

No user approval is needed. Read first with `t3_session_ownership_read`
(`threadId`, and `threadEnvironmentId` when the session is on another computer).
Then call `t3_session_ownership` with a stable `clientRequestId`, the same
`threadId` and `threadEnvironmentId`, the new `ownerThreadId` (and
`ownerEnvironmentId` when the master is elsewhere, or `null` to release), and the
read's owner and revision as `expectedOwnerThreadId`,
`expectedOwnerEnvironmentId` and `expectedRevision`. A changed owner or revision
is refused: read again. Running work continues and undelivered reports follow
the new master. A master that owns workers cannot become a worker.
