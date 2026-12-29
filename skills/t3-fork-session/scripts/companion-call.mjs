#!/usr/bin/env node
// t3w companion TOOL [input.json]: calls one companion tool as the session this shell belongs to,
// for a session whose own connection to the companion is gone.
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [name, file] = process.argv.slice(2);
const threadId = process.env.T3CODE_THREAD_ID;
const home = process.env.T3_COMPANION_HOME ?? path.join(homedir(), ".t3-companion");
const transport = path.join(home, "bin", "transport.mjs");
try {
  if (!name) throw new Error("Usage: t3w companion TOOL [input.json]");
  if (!threadId) throw new Error("T3CODE_THREAD_ID is not set: run this in the shell of a T3 session. Nothing was sent.");
  if (!existsSync(transport)) throw new Error(`No companion at ${home}; set T3_COMPANION_HOME.`);
  const input = file ? JSON.parse(readFileSync(file, "utf8").replace(/^\uFEFF/, "")) : {};
  const { local } = await import(pathToFileURL(transport).href);
  // The last line names the next call; a companion from before next.mjs has none.
  const { withNext = (error) => error.message } = await import(pathToFileURL(path.join(home, "bin", "next.mjs")).href).catch(() => ({}));
  const reply = await local(home, "tool", { name, input, session: { threadId } }).catch((error) => {
    throw new Error(withNext(error, name));
  });
  console.log(JSON.stringify(reply, null, 2));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
