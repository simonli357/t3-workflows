---
name: report-progress
description: Give the user a thorough progress report - what changed and how each new method works, the decisions made and why, results with numbers, new findings, defects and mistakes, what runs now and the plan - with pictures or videos embedded where the work is visual. Use when the user types /report-progress, "report progress" or "progress since 3 AM", or asks what was done, what changed, what got fixed, what is going on or what is left.
---

# Report progress

A report only: start, stop or change nothing while making it, and never message a
worker to ask for status.

## 1. Since when

Run `date -u`. The last report's time and items are in
`~/.local/state/report-progress/<session id>.md` (`$CLAUDE_CODE_SESSION_ID`, or
`$CODEX_THREAD_ID`). A time the user names ("since 3 AM") goes before it. With neither,
report since this session started or took over from its predecessor, and say which.

Then read everything from that time on, not its headings: the work log or state notes
in full, every merged change's own description, and the worker reports. What was said in
chat counts as known to the user only when they answered it.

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

- **Every area:** list the areas the user has asked about (for a robot: position finding,
  map, people, route, driving, glass, installs, simulator). Each one is in the report, also
  when nothing happened in it or when it got worse. Look up the problems the user was last
  told about, and say for each one whether it is cured, better, unchanged or not started.
- **Every big change:** read how it works, until you can explain it without its file names.
  A big change is a new or replaced algorithm, a removed part, a changed default, a design
  the user discussed, or a decision between two ways.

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

The user wants to see the work, so always look for pictures and videos, also when nobody
made them for this report: in the evidence folders, in pull requests and issues, in the
workers' reports, and on the computers where tests, simulators and apps ran. Search by time
(`find ... -newermt`) for png, jpg, gif, mp4, webm and mkv.

- Copy what you use to this computer, into a folder that stays. Open every picture and, of a
  video, a few frames, before you embed it: it must show what you say it shows.
- Embed them in the message with absolute paths as `![what it shows](/path/file.png)`; a
  video is embedded the same way, as mp4. A path in the text is not enough.
- Put each one beside the change or defect it shows, with one line that says what to look
  at, and any defect visible in it. Prefer before beside after, or the result beside a
  photograph. Three to eight in a thorough report, and a video before a still when motion
  is the point (a robot driving, an app in use).
- A visual result without a picture: make one from the recording or the result if that takes
  a few minutes (a plan view, a chart of the figures, a short clip). Otherwise say that there
  is none, and have the next run filmed.
- Say which result on disk is the current best and give its path.

## 5. Write the report

**The thorough form is the default.** The limits on answer length in the global
instructions do not hold for it. Its length follows from what happened: a day with many
changes takes two to three pages, a quiet hour half a page. Plain words, each term
explained at its first use, headings and short paragraphs. Never one vague sentence for a
change that took hours; never a list of file names, numbers of pull requests or internal
steps either. An issue or pull request number may follow an item, never stand for it.

1. **Where it stands**: two to four sentences. The overall state, what matters most of
   what changed, and where it runs: installed, merged, only in a simulator, or only replayed.
2. **Big changes and decisions**: one heading each, the most important first. For each:
   - *What was wrong before*, with the example that showed it.
   - *What we decided*, what else was considered and why that lost. Say who decided.
   - *How it works*: three to six sentences that let the user explain it to somebody else:
     what goes in, what is done with it step by step, what comes out, and why this is
     better than what was there. Name the published method if it is one.
   - *Result*: the figures before and after, how many cases, and how it was tested.
   - *What got worse or is not proven.* Write it also when the change is kept.
3. **Smaller fixes**: one line each, with the effect the user notices.
4. **New findings**: what we now know and did not know before, with its cause, and
   whether the cause is proven or suspected.
5. **Mistakes and corrections**: what we broke, believed or told the user wrongly, how it
   came out, and what was done. Include changes that were merged and taken out again.
   Never leave this out to look better; write "none found" only after looking.
6. **Defects still open**: each with how often or how badly it happens, whether the
   installed version has it, who works on it and since when, or that nobody does.
7. **Tests**: what was run, how many, passed and failed, and what the tests cannot show.
8. **The plan**: what runs now and when it ends, then the next steps in order with times,
   and what could stop them. Then the tasks of step 2 that are not named yet, one line each
   with `Done`, `In progress`, `Blocked` or `Not started`.
9. **From you**: only what the user must decide or do and can do from where they are, each
   with your recommendation and what happens until then. Leave it out when empty.

Leave out a part that has nothing, but not parts 5 and 6. Say "reported by a worker, not
checked" where that is so. A table fits figures side by side; explanations are text. Put
each picture and video beside the part it shows.

Before sending, read it as the user: for each change, would they ask "how does it work?",
"how do you know?" or "is that on the machine now?" Answer it in the text.

**The short form** is only for a question in passing, such as "how's it going" or "are we
done": at most five lines and 120 words. What runs now and when it ends, what got finished,
what comes next, what it waits for, what the user must decide.

## 6. Remember this report

Write to the state file from step 1, replacing its content: the time, the task
list with each task's status, and one line per item reported as done, running and
open. Note also what the user said was missing, and put it in the next report.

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
