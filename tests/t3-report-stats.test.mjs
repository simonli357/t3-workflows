import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { readReports, summarize } from "../skills/t3-fork-session/scripts/report-stats.mjs";

test("report stats rank masters and their busiest workers, counting digests separately", () => {
  const rows = [
    { id: "report:a:1", worker_id: "a", target_id: "m", kind: "done", run_id: "r1" },
    { id: "report:a:2", worker_id: "a", target_id: "m", kind: "done", run_id: "r1" },
    { id: "report:b:1", worker_id: "b", target_id: "m", kind: "blocked", run_id: "r2" },
    { id: "report:b:2", worker_id: "b", target_id: "m", kind: "review", run_id: "r3" },
    { id: "report:b:3", worker_id: "b", target_id: "m", kind: "note", run_id: "r4" },
    { id: "notice:x:terminal", worker_id: "b", target_id: "m", kind: "notice", run_id: null },
    { id: "report:c:1", worker_id: "c", target_id: "n", kind: "done", run_id: "r5" },
  ];
  const [first, second] = summarize(rows, new Map([["m", "sim master"], ["a", "worker_a"]]), 2);
  assert.deepEqual(
    { master: first.master, reports: first.reports, perHour: first.perHour, done: first.done, review: first.review, blocked: first.blocked, notes: first.notes, notices: first.notices, digests: first.digests },
    { master: "sim master", reports: 6, perHour: 3, done: 2, review: 1, blocked: 1, notes: 1, notices: 1, digests: 1 },
  );
  assert.deepEqual(first.busiestWorkers, [{ worker: "b", reports: 4 }, { worker: "worker_a", reports: 2 }]);
  assert.equal(second.master, "n");
});

test("report stats read the companion's reports and name masters from T3", async () => {
  const home = mkdtempSync(path.join(tmpdir(), "t3w-reports-"));
  const companionHome = path.join(home, "companion");
  mkdirSync(path.join(home, "userdata"));
  mkdirSync(companionHome);
  try {
    const db = new DatabaseSync(path.join(companionHome, "companion.sqlite"));
    db.exec(`CREATE TABLE workers_threads (thread_id TEXT, owner TEXT, plan TEXT);
      CREATE TABLE workers_jobs (id TEXT, worker TEXT, kind TEXT, prompt TEXT, run_id TEXT, created_at TEXT);`);
    db.prepare("INSERT INTO workers_threads VALUES ('w', 'm', ?)").run(JSON.stringify({ title: "probe_worker" }));
    const old = new Date(Date.now() - 2 * 3_600_000).toISOString();
    for (const [index, [kind, prompt, at]] of [
      ["done", "[h]\nWorker: w\nOutcome: done\nFinished.", new Date().toISOString()],
      ["done", "[h]\nWorker: w\nOutcome: done, needs review\nPlease merge.", new Date().toISOString()],
      ["blocked", "[h]\nWorker: w\nOutcome: blocked, needs the user\nKey.", new Date().toISOString()],
      ["work", "the assignment", new Date().toISOString()],
      ["done", "[h]\nWorker: w\nOutcome: done\nOld.", old],
    ].entries()) db.prepare("INSERT INTO workers_jobs VALUES (?, 'w', ?, ?, NULL, ?)").run(`report:w:${index}`, kind, prompt, at);
    db.close();
    const t3 = new DatabaseSync(path.join(home, "userdata", "statev2.sqlite"));
    t3.exec("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, title TEXT); INSERT INTO orchestration_v2_projection_threads VALUES ('m', 'probe_master');");
    t3.close();
    const [master] = await readReports({ companionHome, home, hours: 1 });
    assert.deepEqual({ master: master.master, done: master.done, review: master.review, blocked: master.blocked, reports: master.reports },
      { master: "probe_master", done: 1, review: 1, blocked: 1, reports: 3 });
    assert.deepEqual(master.busiestWorkers, [{ worker: "probe_worker", reports: 3 }]);
  } finally { rmSync(home, { recursive: true, force: true }); }
});
