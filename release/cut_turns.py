"""Read-only: cut_turns.py STOP (UTC, 2026-01-31T18:50:00): the threads whose turn was running when
T3 stopped, and whether each has gone on since. Prints the ones that have not, with their thread ID."""
import pathlib
import sqlite3
import sys

STOP = sys.argv[1]
STATE = pathlib.Path.home() / ".t3/userdata/statev2.sqlite"
RUNS = "orchestration_v2_projection_runs"
db = sqlite3.connect(f"{STATE.as_uri()}?mode=ro", uri=True, timeout=30)
cut = db.execute(
    f"""select run.thread_id, thread.title, run.status, exists(
          select 1 from {RUNS} later where later.thread_id = run.thread_id
            and later.requested_at >= ? and later.status != 'queued')
        from {RUNS} run join orchestration_v2_projection_threads thread using (thread_id)
        where run.requested_at < ? and run.status != 'queued'
          and (run.completed_at is null or run.completed_at >= ?)""",
    (STOP, STOP, STOP),
).fetchall()
for thread, title, status, went_on in cut:
    if not went_on:
        print("STOPPED", status, thread, title, sep=" | ")
print(sum(row[3] for row in cut), "of", len(cut), "went on")
