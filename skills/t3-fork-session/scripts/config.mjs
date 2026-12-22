import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";

export const configPath = process.env.T3_WORKFLOWS_CONFIG ?? path.join(homedir(), ".config", "t3-workflows", "config.json");
export const settings = existsSync(configPath) ? JSON.parse(readFileSync(configPath, "utf8").replace(/^\uFEFF/, "")) : {};
/** Private settings that are the same on all of one person's computers; `t3w update --all` copies this folder. */
export const sharedDir = path.join(path.dirname(configPath), "shared");
const registry = path.join(sharedDir, "accounts.json");
// Without a registry of several accounts there is one Claude and one Codex sign-in, which T3 has by itself.
export const defaultAccounts = existsSync(registry) ? JSON.parse(readFileSync(registry, "utf8")).accounts : {
  CLAUDE: { instanceId: "claudeAgent", driver: "claudeAgent", skillHome: "~/.claude", builtIn: true, models: ["opus", "sonnet", "fable"] },
  CODEX: { instanceId: "codex", driver: "codex", skillHome: "~/.codex", builtIn: true, models: ["sol", "astra"] },
};
export const accounts = Object.fromEntries(Object.entries({ ...defaultAccounts, ...settings.accounts }).filter(([key, value]) => value && (!settings.enabledAccounts || settings.enabledAccounts.includes(key))));
export const models = { ...JSON.parse(readFileSync(new URL("../references/models.json", import.meta.url), "utf8")), ...settings.models };
export function resolveAccount(name, map = accounts) {
  if (!name) return undefined;
  const target = String(name).toLowerCase();
  const key = Object.keys(map).find((k) => {
    const a = map[k];
    return [k, a?.instanceId, a?.displayName].some((v) => v && String(v).toLowerCase() === target);
  });
  return key ? [key, map[key]] : undefined;
}
export function modelProfile(account, modelKey, catalog = models) {
  const base = catalog[modelKey];
  return base ? { ...base, ...account?.modelOverrides?.[modelKey] } : undefined;
}
export const expandPath = (value) => value === "~" ? homedir() : value.startsWith("~/") ? path.join(homedir(), value.slice(2)) : path.resolve(value);
const canonical = (value) => { const p = expandPath(value); return existsSync(p) ? realpathSync.native(p) : p; };
const samePath = (a, b) => process.platform === "win32" ? canonical(a).toLowerCase() === canonical(b).toLowerCase() : canonical(a) === canonical(b);
export function projectProfile(project) {
  return Object.entries(settings.projects ?? {}).find(([key, p]) => key === project || (p.baseProject && samePath(p.baseProject, project)))?.[1];
}
export function resolveProject(explicit, cwd = process.cwd(), config = settings, { fresh = false } = {}) {
  let selected = explicit ?? process.env.T3_WORKFLOWS_PROJECT;
  if (selected && config.projects?.[selected]) return canonical(config.projects[selected].baseProject);
  if (selected) return canonical(selected);
  let root;
  try { root = path.dirname(execFileSync("git", ["-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim()); }
  catch { root = canonical(cwd); }
  if (fresh && existsSync(path.join(root, ".git"))) return canonical(root);
  const matches = Object.values(config.projects ?? {}).filter((p) => [p.baseProject, ...(p.repositories ?? [])].some((r) => r && samePath(r, root)));
  if (matches.length > 1) throw new Error("Multiple workflow profiles match this checkout; specify --project PROFILE_OR_PATH.");
  if (matches.length === 1) return canonical(matches[0].baseProject);
  if (existsSync(path.join(root, ".git"))) return canonical(root);
  throw new Error("No project resolved from this directory. Use --project PROFILE_OR_PATH; global skill location never selects a project.");
}
export function baseFor(account, project) {
  return projectProfile(project)?.bases?.[account] ?? accounts[account]?.base;
}
