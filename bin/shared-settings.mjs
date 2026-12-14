import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";

const readJson = (file) => JSON.parse(readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
const writeJsonAtomic = (file, value, originalText, suffix) => {
  const temporary = `${file}.${suffix}-${process.pid}`;
  writeFileSync(temporary, JSON.stringify(value, null, 2) + (originalText.endsWith("\n") ? "\n" : ""));
  renameSync(temporary, file);
};

/**
 * Sets every key of the repository's shared settings in one T3 settings file and leaves the
 * rest of that file alone. The server watches the file, so a change applies without a restart.
 * Returns the keys that differed; with `check` nothing is written.
 */
export function applySharedSettings(sharedFile, settingsFile, { check = false } = {}) {
  if (!existsSync(settingsFile)) return [];
  const shared = readJson(sharedFile);
  const text = readFileSync(settingsFile, "utf8");
  const current = JSON.parse(text.replace(/^\uFEFF/, ""));
  const changed = Object.keys(shared).filter((key) => !isDeepStrictEqual(current[key], shared[key]));
  if (!changed.length || check) return changed;
  writeJsonAtomic(settingsFile, { ...current, ...shared }, text, "shared");
  return changed;
}

/**
 * Registers missing providerInstances from the account registry in one T3 settings file,
 * leaving existing instances untouched so per-computer toggles, paths and secrets stay intact.
 * Returns the instance IDs that were missing; with `check` nothing is written.
 */
export function applyAccountInstances(accounts, settingsFile, { check = false, expand = (value) => value } = {}) {
  if (!existsSync(settingsFile)) return [];
  const text = readFileSync(settingsFile, "utf8");
  const current = JSON.parse(text.replace(/^\uFEFF/, ""));
  const existing = current.providerInstances ?? {};
  const next = { ...existing };
  const added = [];
  for (const [alias, account] of Object.entries(accounts ?? {})) {
    if (!account?.instanceId || !account.driver || Object.hasOwn(next, account.instanceId)) continue;
    const config = {};
    for (const [key, value] of Object.entries(account.providerConfig ?? {})) {
      config[key] = typeof value === "string" && (value === "~" || value.startsWith("~/")) ? expand(value) : structuredClone(value);
    }
    if (!Object.hasOwn(config, "binaryPath")) {
      const sibling = Object.values(existing).find((entry) => entry?.driver === account.driver && typeof entry?.config?.binaryPath === "string" && entry.config.binaryPath);
      if (sibling) config.binaryPath = sibling.config.binaryPath;
    }
    next[account.instanceId] = {
      driver: account.driver,
      displayName: account.displayName ?? alias,
      enabled: true,
      config,
    };
    added.push(account.instanceId);
  }
  if (!added.length || check) return added;
  writeJsonAtomic(settingsFile, { ...current, providerInstances: next }, text, "accounts");
  return added;
}
