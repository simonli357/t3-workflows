---
name: report-progress
description: Give the user a progress report - what was done since the last report, what is running now, what is not done or not started, blockers and decisions needed - with pictures or videos embedded where the work is visual. Use when the user types /report-progress or "report progress", or asks what is going on, what was done, or what is left.
---

# Report progress

A report only: start, stop or change nothing while making it, and never message a
worker to ask for status.

## 1. Since when

Run `date -u`. The last report's time and items are in
`~/.local/state/report-progress/<session id>.md` (`$CLAUDE_CODE_SESSION_ID`, or
`$CODEX_THREAD_ID`). With no file, report since this session started or took over
from its predecessor, and say which.

## 2. List the user's tasks

List every task the user has given this session or its predecessors (the
conversation, the handoff it started from, and the task list in the state file),
in the user's own short wording, including ones given in passing. Keep finished
tasks on the list until they have been reported as done once.

A task is a result the user wants to have: something built, fixed, measured,
recorded, written or delivered. An instruction about how to do the work is not a
task and never gets a row or a line of its own: which account, model, effort or
worker to use, where files go, rules of conduct, a pause or a resume, a question
already answered. Follow such instructions silently. Mention one only where it
explains a task's status (for example "paused by you").

## 3. Collect the facts now

Do not answer from memory; check each item you will state.

- **Each task from step 2:** its status and the fact that proves it.

- **Work in progress:** your workers' state and last message (the T3 skill's
  session lookup), live runs and jobs on every computer used, and when each is
  expected to finish.
- **Finished since the last report:** worker reports, merged and open pull
  requests, installs and deploys, results written to evidence folders.
- **Not done:** assigned but unfinished, queued, not started, and waiting on
  something (name what).
- **Blockers:** errors, usage limits, hosts that do not answer, memory or disk
  that is short, and anything only the user can decide or do.

## 4. Pictures and videos

When a result is visual (a cloud, a view of the app, a render, a recording), copy
its newest pictures or video to this computer, look at them yourself, and embed
three to six with absolute paths, each with one line saying what it shows and any
defect visible in it. Prefer a picture next to its reference (photograph, before).
Say which result on disk is the current best and give its path. Skip this section
when nothing is visual or nothing is new.

## 5. Write the report

**Short form**, for "how's it going", "are we done" and the like: at most five lines and
120 words. What runs now and when it ends; what got finished since the last report; what
comes next; what it waits for; what the user must decide, with your default. Leave out a
line that has nothing. The long form below is for `/report-progress` and for a user who
asks for details or the whole list.

About one page without the pictures, in plain words; longer only when much
happened. Give enough that the user need not ask "and what does that mean?": for
each item what changed for them, how it was checked, and what is still wrong or
missing in it. Depth means more facts about the result, not internal steps, file
names or a log of the work. Name each item by what it is; an issue or pull
request number may follow it as a reference, never stand alone.

1. Two or three opening sentences: the overall state, what changed most since the
   last report, and whether the user has to do anything.
2. **Your tasks**: a table with one row per task from step 2: the task, its status
   (`Done`, `In progress`, `Blocked`, `Not started`), and why in one to three sentences: what
   proves it done, what is running and when it should finish, what blocks it and
   who can unblock it, or what it waits for. Never mark a task done that was not
   verified; say "reported by a worker, not checked" when that is the case.
3. **Done since `<time>`**: two to four sentences per outcome: what the user can now
   do or see, the number before and after or the check that proves it, and its known
   limits. Group small ones in one line.
4. **Running now**: for each item what it will give the user, how far it is, what is
   left, on which computer, and the expected finish.
5. **Not done or not started**: one or two sentences each: what is missing, what it
   waits for, and when it goes on.
6. **What comes next**: the next two to four results in order, with their dates, and
   what could delay them.
7. **Blockers and decisions for you**: only what the user must act on, each with your
   recommendation and what happens until they answer; leave the heading out when
   there is none.

Do not repeat in sections 3 to 6 what the task table already says. Mark what you
verified yourself and what a worker only reported. Give an item that has not
changed since the last report one line at most.

## 6. Remember this report

Write to the state file from step 1, replacing its content: the time, the task
list with each task's status, and one line per item reported as done, running and
open.

## Briefing over all masters

Asked for a briefing over all masters or all sessions (a schedule may ask for it each
morning), write one message for one screen, at most about 200 words. Steps 1 and 6 hold:
the time of the last briefing is in `~/.local/state/report-progress/briefing.md`. Writing
that file is always part of the briefing, also when the request says "read only".

1. List the open workers of every master (`t3_worker_list` with `owner: "any"`; the owners
   are the masters) and the masters without workers that ran since the last briefing
   (`t3_thread_list` per linked computer). Leave out settled and paused ones.
2. Read only each master's last answers since the last briefing (`t3_session_find` with
   `threadId` and few `messages`). Message nobody, start nothing.
3. Take every open question from the state file. It stays under "Needs you" until the user
   answered it, the master withdrew it or its date passed; look for that in the master's
   thread. Never drop one because it is older than the last briefing.
4. Write, leaving out what is empty:
   - **Needs you**: numbered, each with the master, the question in one sentence, the
     recommendation and what happens without an answer. First of all.
   - **Finished**: one line per master: the result the user can use, with its link or file.
   - **Running**: one line per master, with the expected end.
   - **Stands still**: who and why (limit, failure, waits for what).
   Say "reported" for what was not checked. Names of masters as links. No tables, no
   numbers of commits, pull requests or tests.
5. Count the words without the links; over 200, shorten: join what belongs together, one
   sentence per line, and leave out running work that needs nothing from the user. Never
   shorten by dropping a question.
6. In the state file list every open question with its master, the date it was asked, your
   recommendation and what happens without an answer.
