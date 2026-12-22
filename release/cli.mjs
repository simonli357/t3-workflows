#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
const scripts = { setup: './setup.py', trial: './trial.py', weekly: './weekly.py', switchover: './switchover.py' };
const sub = scripts[process.argv[2]];
const result = spawnSync(process.env.T3W_PYTHON ?? (process.platform === 'win32' ? 'python' : 'python3'),
  [fileURLToPath(new URL(sub ?? './release.py', import.meta.url)), ...process.argv.slice(sub ? 3 : 2)], { stdio: 'inherit' });
if (result.error) console.error(result.error.message);
process.exitCode = result.status ?? 1;
