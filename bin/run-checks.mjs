import { execFileSync, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
const env={...process.env,T3_WORKFLOWS_CONFIG:path.join(tmpdir(),`t3w-test-${randomUUID()}.json`)};
delete env.T3_WORKFLOWS_PROJECT;
// The native deployment fixtures require an absolute interpreter path.
env.T3W_TEST_PYTHON ??= execFileSync(process.platform === "win32" ? "python" : "python3",
  ["-c", "import sys; print(sys.executable)"], { encoding: "utf8" }).trim();
const result=spawnSync(process.execPath,["--test","deploy/*.test.mjs","tests/*.test.mjs"],{cwd:fileURLToPath(new URL("..",import.meta.url)),env,stdio:"inherit"});
if(result.error)throw result.error;
process.exitCode=result.status??1;
