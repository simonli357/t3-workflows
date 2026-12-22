# Move a session to another computer

For "move/transfer this session to COMPUTER [on ACCOUNT]". The conversation keeps
its native session (Claude, Codex or DeepSeek Harness) and full context, on the
same account unless you name another account of the same provider.

1. Find the computer's `environmentId` with `t3_environment_links` and, when the
   checkout there is not the same Git repository, that computer's `projectId`
   with `t3_project_list` and its `environmentId`.
2. Call `t3_session_move` with `environmentId` (and `projectId` when needed).
   Omit `threadId` to move this session; give it to move a worker you manage.
   Add `providerInstanceId` (for example `claude_work`) to continue on that
   account of the same provider there.
   After moving yourself, end your turn: a running session moves when its turn
   ends, and a message sent before then keeps it here.
3. The result is the move's handoff record. The session shows a move notice
   until it commits; its Cancel works before then. Retry a lost reply with the
   same input: it returns the same move.
4. `t3_session_move_status` with `requestId` (the record's `handoffId`) or
   `threadId` reads a move from any linked computer: `pending`, `departing`,
   `departed` (with `targetThreadId`), `failed` (with `error`) or `none`.
   `cancel: true` stops it while it is pending or failed.

A moved worker keeps its master: its reports come from the new thread, and the
master's tools accept either ID. A moved master keeps its workers.

For a fresh session there with a summary instead of the native conversation
("renew it on COMPUTER"), use `t3_thread_handoff`; the thread menu's Move dialog
offers both.

The source stays behind as a read-only copy (find and send by name skip it) and
the destination gets its own worktree. Tell the user what does not travel:
credentials, running terminal processes, ignored build outputs, external
services and machine-specific tools. Committed, staged, unstaged and nonignored
untracked files do. Moving back works the same way.
