#!/usr/bin/env node
import { existsSync, readFileSync, realpathSync } from "node:fs";
// Counts worker reports per master and worker, to spot assignments sliced too thin.
// Reads the companion's database on this computer (where masters receive reports) read-only.
import { homedir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { settings } from "./config.mjs";

export function summarize(rows, titles, hours) {
  const masters = new Map();
  for (const row of rows) {
    const master = masters.get(row.target_id) ?? { masterId: row.target_id, master: titles.get(row.target_id) ?? row.target_id, done: 0, review: 0, blocked: 0, notes: 0, notices: 0, runs: new Map(), workers: new Map() };
    const key = row.kind === "notice" ? "notices" : row.kind === "note" ? "notes" : row.kind;
    master[key] += 1;
    // Finished reports that arrive together are delivered as one digest message.
    if (row.run_id && (row.kind === "done" || row.kind === "review")) master.runs.set(row.run_id, (master.runs.get(row.run_id) ?? 0) + 1);
    master.workers.set(row.worker_id, (master.workers.get(row.worker_id) ?? 0) + 1);
    masters.set(row.target_id, master);
  }
  return [...masters.values()].map((m) => {
    const reports = m.done + m.review + m.blocked + m.notes + m.notices;
    return {
      master: m.master, masterId: m.masterId, reports, perHour: Number((reports / hours).toFixed(1)),
      done: m.done, review: m.review, blocked: m.blocked, notes: m.notes, notices: m.notices,
      digests: [...m.runs.values()].filter((count) => count > 1).length,
      busiestWorkers: [...m.workers.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5)
        .map(([id, count]) => ({ worker: titles.get(id) ?? id, reports: count })),
    };
  }).sort((a, b) => b.reports - a.reports);
}

/** Reports created in the last `hours`. Masters' titles come from T3's own database, also read-only. */
export async function readReports({ companionHome, home, hours }) {
  const { DatabaseSync } = await import("node:sqlite");
  const file = path.join(companionHome, "companion.sqlite");
  if (!existsSync(file)) throw new Error(`No companion database at ${file}; set T3_COMPANION_HOME.`);
  const live = path.join(companionHome, "workers.json");
  const review = (existsSync(live) ? JSON.parse(readFileSync(live, "utf8")).outcomes?.review : undefined) ?? "done, needs review";
  const db = new DatabaseSync(file, { readOnly: true });
  let rows, workers;
  try {
    const since = new Date(Date.now() - hours * 3_600_000).toISOString();
    rows = db.prepare(`SELECT j.id, j.worker AS worker_id, w.owner AS target_id, j.run_id,
        CASE WHEN j.kind = 'done' AND instr(j.prompt, char(10) || 'Outcome: ' || ? || char(10)) > 0 THEN 'review' ELSE j.kind END AS kind
      FROM workers_jobs j JOIN workers_threads w ON w.thread_id = j.worker
      WHERE j.kind IN ('done', 'blocked', 'note', 'notice') AND j.created_at >= ? AND w.owner IS NOT NULL`).all(review, since);
    workers = db.prepare("SELECT thread_id, plan FROM workers_threads").all();
  } finally { db.close(); }
  const titles = new Map(workers.map((w) => [w.thread_id, JSON.parse(w.plan).title]).filter(([, title]) => title));
  const state = path.join(home, "userdata", "statev2.sqlite");
  const masters = [...new Set(rows.map((row) => row.target_id))];
  if (masters.length && existsSync(state)) {
    const t3 = new DatabaseSync(state, { readOnly: true });
    try {
      for (const r of t3.prepare(`SELECT thread_id, title FROM orchestration_v2_projection_threads WHERE thread_id IN (${masters.map(() => "?").join(",")})`).all(...masters))
        titles.set(r.thread_id, r.title);
    } finally { t3.close(); }
  }
  return summarize(rows, titles, hours);
}

async function main() {
  const { values } = parseArgs({ options: { hours: { type: "string", default: "24" }, home: { type: "string" }, "companion-home": { type: "string" }, json: { type: "boolean", default: false } } });
  const hours = Number(values.hours);
  if (!(hours > 0)) throw new Error("--hours must be a positive number.");
  const home = values.home ?? process.env.T3CODE_HOME ?? settings.connection?.home ?? path.join(homedir(), ".t3");
  const companionHome = values["companion-home"] ?? process.env.T3_COMPANION_HOME ?? path.join(homedir(), ".t3-companion");
  const result = await readReports({ companionHome, home, hours });
  if (values.json) { console.log(JSON.stringify({ hours, masters: result }, null, 2)); return; }
  if (!result.length) { console.log(`No worker reports in the last ${hours} h.`); return; }
  console.log(`Worker reports in the last ${hours} h (digests = finished reports delivered together):`);
  for (const m of result) {
    console.log(`${m.master}: ${m.reports} reports (${m.perHour}/h) — done ${m.done}, needs review ${m.review}, blocked ${m.blocked}, notes ${m.notes}, runtime notices ${m.notices}, digests ${m.digests}`);
    for (const w of m.busiestWorkers) console.log(`    ${w.worker}: ${w.reports}`);
  }
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  main().catch((error) => { console.error(error.message); process.exitCode = 1; });
}
