import {
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  readlinkSync,
  realpathSync,
  renameSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { homedir, hostname } from "node:os";
import path from "node:path";

export const MANAGED_BEGIN = "<!-- BEGIN T3 MANAGED INSTRUCTIONS -->";
export const MANAGED_END = "<!-- END T3 MANAGED INSTRUCTIONS -->";

const readJsonOptional = (file) => {
  if (!file || !existsSync(file)) return null;
  return JSON.parse(readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
};

let tempCounter = 0;

const writeFileAtomic = (file, content, suffix) => {
  mkdirSync(path.dirname(file), { recursive: true });
  tempCounter += 1;
  const temporary = `${file}.${suffix}-${process.pid}-${tempCounter}`;
  try {
    writeFileSync(temporary, content, "utf8");
    renameSync(temporary, file);
  } catch (error) {
    try {
      unlinkSync(temporary);
    } catch {
      /* ignore cleanup error */
    }
    throw error;
  }
};

const normalizeNewlines = (text) => String(text ?? "").replace(/\r\n/g, "\n");

export function combineInstructions(sharedText, globalText) {
  const parts = [normalizeNewlines(sharedText).trim(), normalizeNewlines(globalText).trim()].filter(Boolean);
  const body = parts.join("\n\n");
  if (
    body.split("\n").some((line) => line === MANAGED_BEGIN || line === MANAGED_END)
  ) {
    throw new Error("Managed instructions text cannot contain block markers.");
  }
  return body;
}

/** What every session is told about where it runs, as the fork's server once sent with each turn. */
export function hostFacts(host = hostname(), workenv = path.join(homedir(), ".local", "bin", process.platform === "win32" ? "workenv.cmd" : "workenv")) {
  return `T3 host runtime facts (separate from global instructions): ${JSON.stringify({ host })}. ` +
    "Your session workspace is your working directory." + (existsSync(workenv) ? " When it is inside a workenv job (the nearest folder above it " +
    "that holds .workenv.json), that job's tmp, build, cache, downloads, outputs and evidence folders are the defaults " +
    "for what you generate." : "");
}
/**
 * Replaces or inserts the marked T3 block in one instruction file while preserving every byte
 * outside the markers. Returns null when no file exists and body is empty.
 */
export function updateManagedBlock(existingText, body, { filePath = "instruction file" } = {}) {
  const normalizedBody = normalizeNewlines(body).trim();
  if (
    normalizedBody &&
    normalizedBody.split("\n").some((line) => line === MANAGED_BEGIN || line === MANAGED_END)
  ) {
    throw new Error(`Managed instructions text cannot contain block markers (${filePath}).`);
  }
  const eol = existingText?.includes("\r\n") ? "\r\n" : "\n";
  const blockLines = normalizedBody
    ? [MANAGED_BEGIN, ...normalizedBody.split("\n"), MANAGED_END].map((line) => line + eol)
    : [];

  if (existingText === null || existingText === undefined) {
    return normalizedBody ? blockLines.join("") : null;
  }

  const lines = existingText.match(/[^\n]*\n|[^\n]+/g) ?? [];
  const beginIndices = [];
  const endIndices = [];
  for (let i = 0; i < lines.length; i += 1) {
    const bare = lines[i].replace(/\r?\n$/, "");
    if (bare === MANAGED_BEGIN) beginIndices.push(i);
    else if (bare === MANAGED_END) endIndices.push(i);
  }
  if (
    beginIndices.length > 1 ||
    endIndices.length > 1 ||
    beginIndices.length !== endIndices.length ||
    (beginIndices.length === 1 && endIndices[0] < beginIndices[0])
  ) {
    throw new Error(`Malformed T3 managed instructions markers in ${filePath}.`);
  }

  if (beginIndices.length === 1) {
    const before = lines.slice(0, beginIndices[0]);
    const after = lines.slice(endIndices[0] + 1);
    if (normalizedBody) {
      return [...before, ...blockLines, ...after].join("");
    }
    if (before.length === 0 && after.length === 0) return "";
    if (after.length === 0) {
      if (before.length >= 2 && before.at(-1).trim() === "") before.pop();
      return before.join("");
    }
    if (before.length === 0) {
      if (after[0].trim() === "") after.shift();
      return after.join("");
    }
    if (before.at(-1).trim() === "" && after[0].trim() === "") after.shift();
    return [...before, ...after].join("");
  }

  if (!normalizedBody) return existingText;
  if (existingText.trim() === "") return blockLines.join("");
  if (existingText.endsWith("\r\n\r\n") || existingText.endsWith("\n\n")) {
    return existingText + blockLines.join("");
  }
  if (existingText.endsWith("\n")) {
    return existingText + eol + blockLines.join("");
  }
  return existingText + eol + eol + blockLines.join("");
}

function readInstanceEnv(instance, name, platform = process.platform) {
  const env = instance?.environment;
  if (!env) return "";
  if (Array.isArray(env)) {
    const target = platform === "win32" ? name.toLowerCase() : name;
    const entry = env.find((item) => {
      if (typeof item?.name !== "string") return false;
      return (platform === "win32" ? item.name.toLowerCase() : item.name) === target;
    });
    return typeof entry?.value === "string" ? entry.value.trim() : "";
  }
  if (typeof env === "object") {
    const value = env[name];
    return typeof value === "string" ? value.trim() : "";
  }
  return "";
}

const isDirectory = (dir) => {
  try {
    return existsSync(dir) && lstatSync(dir).isDirectory();
  } catch {
    return false;
  }
};

const isDirectoryFollowSymlink = (dir) => {
  try {
    return existsSync(dir) && lstatSync(realpathSync(dir)).isDirectory();
  } catch {
    return false;
  }
};

const pickAgentsFile = (dir) => {
  const override = path.join(dir, "AGENTS.override.md");
  return existsSync(override) ? override : path.join(dir, "AGENTS.md");
};

const isDshLocalAcp = (instance) =>
  instance?.driver === "acpRegistry" &&
  instance?.config?.source === "local" &&
  /(^|[\\/])dsh(\.(cmd|exe|bat))?$/i.test(String(instance?.config?.commandPath ?? "").trim());

/**
 * Discovers every existing account/provider instruction file across Claude Code, Codex,
 * Antigravity, Pi and DeepSeek Harness. Only targets directories that already exist on disk.
 */
export function resolveInstructionTargets({
  home = homedir(),
  accounts = {},
  skillHomes = [],
  t3Settings = null,
  extraFiles = [],
  skipHomes = [],
  env = {},
  platform = process.platform,
  expand = (value) => (value === "~" ? home : value.startsWith("~/") ? path.join(home, value.slice(2)) : path.resolve(value)),
} = {}) {
  const resolveDir = (raw, fallback) => {
    const trimmed = typeof raw === "string" ? raw.trim() : "";
    return trimmed ? path.resolve(expand(trimmed)) : path.resolve(fallback);
  };

  const claudeDirs = [path.join(home, ".claude")];
  const codexDirs = [path.join(home, ".codex")];
  const geminiDirs = [path.join(home, ".gemini")];
  const piDirs = [path.join(home, ".pi", "agent")];
  const dshDirs = [path.join(home, ".dsh")];

  if (typeof env.PI_CODING_AGENT_DIR === "string" && env.PI_CODING_AGENT_DIR.trim()) {
    piDirs.push(resolveDir(env.PI_CODING_AGENT_DIR, path.join(home, ".pi", "agent")));
  }
  if (typeof env.DSH_HOME === "string" && env.DSH_HOME.trim()) {
    dshDirs.push(resolveDir(env.DSH_HOME, path.join(home, ".dsh")));
  }

  for (const homeEntry of skillHomes ?? []) {
    if (typeof homeEntry !== "string" || !homeEntry.trim()) continue;
    const resolved = path.resolve(expand(homeEntry.trim()));
    const base = path.basename(resolved);
    if (/^\.claude($|-)/i.test(base)) claudeDirs.push(resolved);
    else if (/^\.codex($|-)/i.test(base)) codexDirs.push(resolved);
  }

  for (const account of Object.values(accounts ?? {})) {
    if (!account?.driver) continue;
    if (account.driver === "claudeAgent") {
      claudeDirs.push(resolveDir(account.providerConfig?.homePath || account.skillHome, path.join(home, ".claude")));
    } else if (account.driver === "codex") {
      codexDirs.push(resolveDir(account.providerConfig?.homePath || account.skillHome, path.join(home, ".codex")));
    } else if (account.driver === "pi") {
      piDirs.push(resolveDir(account.providerConfig?.homePath || account.skillHome, path.join(home, ".pi", "agent")));
    } else if (account.driver === "deepseekHarness") {
      dshDirs.push(resolveDir(account.providerConfig?.homePath || account.skillHome, path.join(home, ".dsh")));
    }
  }

  for (const instance of Object.values(t3Settings?.providerInstances ?? {})) {
    if (!instance?.driver) continue;
    if (instance.driver === "claudeAgent") {
      claudeDirs.push(
        resolveDir(
          instance.config?.homePath || readInstanceEnv(instance, "CLAUDE_CONFIG_DIR", platform),
          path.join(home, ".claude"),
        ),
      );
    } else if (instance.driver === "codex") {
      codexDirs.push(
        resolveDir(
          instance.config?.homePath || readInstanceEnv(instance, "CODEX_HOME", platform),
          path.join(home, ".codex"),
        ),
      );
    } else if (instance.driver === "pi") {
      piDirs.push(resolveDir(readInstanceEnv(instance, "PI_CODING_AGENT_DIR", platform), path.join(home, ".pi", "agent")));
    } else if (instance.driver === "deepseekHarness") {
      dshDirs.push(
        resolveDir(
          instance.config?.homePath || readInstanceEnv(instance, "DSH_HOME", platform),
          path.join(home, ".dsh"),
        ),
      );
    } else if (isDshLocalAcp(instance)) {
      dshDirs.push(resolveDir(readInstanceEnv(instance, "DSH_HOME", platform), path.join(home, ".dsh")));
    }
  }

  const candidates = [
    ...claudeDirs.map((dir) => path.join(dir, "CLAUDE.md")),
    ...codexDirs.map((dir) => pickAgentsFile(dir)),
    ...geminiDirs.map((dir) => path.join(dir, "GEMINI.md")),
    ...piDirs.map((dir) => pickAgentsFile(dir)),
    ...dshDirs.map((dir) => path.join(dir, "AGENTS.md")),
    ...(extraFiles ?? []).filter((file) => typeof file === "string" && file.trim()).map((file) => path.resolve(expand(file.trim()))),
  ];

  const same = (dir) => (platform === "win32" ? path.resolve(dir).toLowerCase() : path.resolve(dir));
  const skipped = new Set((skipHomes ?? []).map((dir) => same(expand(dir))));
  const targets = [];
  const seen = new Set();
  for (const candidate of candidates) {
    if (skipped.has(same(path.dirname(candidate)))) continue; // someone else's account on this computer
    if (!isDirectoryFollowSymlink(path.dirname(candidate))) continue;
    let resolved = path.resolve(candidate);
    try {
      if (lstatSync(resolved).isSymbolicLink() && existsSync(resolved)) {
        resolved = realpathSync(resolved);
      }
    } catch {
      /* file does not exist yet */
    }
    const key = platform === "win32" ? resolved.toLowerCase() : resolved;
    if (seen.has(key)) continue;
    seen.add(key);
    targets.push(resolved);
  }
  return targets;
}

/**
 * Links (POSIX) or copies with upstream's .t3-rule-copies.json manifest (Windows) ~/.gemini/GEMINI.md
 * into existing Antigravity profiles under <t3Home>/userdata/providers/antigravity so today's fork
 * build also reads the file live while staying 100% compatible with stock upstream v0.1.16.
 */
export function syncAntigravityProfiles(
  t3Home,
  userGeminiFile,
  { check = false, platform = process.platform } = {},
) {
  if (!t3Home || !userGeminiFile || !existsSync(userGeminiFile)) return [];
  const profilesRoot = path.join(t3Home, "userdata", "providers", "antigravity");
  if (!isDirectory(profilesRoot)) return [];
  const updated = [];
  const resolvedSource = path.resolve(userGeminiFile);
  const sourceText = platform === "win32" ? readFileSync(resolvedSource, "utf8") : null;

  for (const entry of readdirSync(profilesRoot, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const profileDir = path.join(profilesRoot, entry.name);
    const link = path.join(profileDir, "GEMINI.md");

    if (platform !== "win32") {
      let info = null;
      try {
        info = lstatSync(link);
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
      if (info) {
        if (info.isSymbolicLink()) {
          const existingTarget = path.resolve(profileDir, readlinkSync(link));
          if (existingTarget === resolvedSource) continue;
          updated.push(link);
          if (!check) {
            unlinkSync(link);
            symlinkSync(resolvedSource, link, "file");
          }
          continue;
        }
        // Keep any non-empty regular file the profile owns, matching upstream v0.1.16.
        if (!info.isFile() || info.size > 0) continue;
        updated.push(link);
        if (!check) {
          unlinkSync(link);
          symlinkSync(resolvedSource, link, "file");
        }
        continue;
      }
      updated.push(link);
      if (!check) symlinkSync(resolvedSource, link, "file");
      continue;
    }

    // Windows: mirror upstream copyAntigravityUserConfigFiles and its .t3-rule-copies.json manifest.
    const manifestPath = path.join(profileDir, ".t3-rule-copies.json");
    let copies = {};
    try {
      const parsed = readJsonOptional(manifestPath);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) copies = { ...parsed };
    } catch {
      copies = {};
    }
    const current = existsSync(link) ? readFileSync(link, "utf8") : undefined;
    if (current !== undefined && current !== "" && current !== copies["GEMINI.md"]) {
      continue;
    }
    if (current === sourceText && copies["GEMINI.md"] === sourceText) continue;
    updated.push(link);
    if (!check) {
      writeFileAtomic(link, sourceText, "gemini");
      copies["GEMINI.md"] = sourceText;
      writeFileAtomic(manifestPath, JSON.stringify(copies), "rules");
    }
  }
  return updated;
}

/**
 * Resolves per-computer global instructions from globalFile, migrating once from fork
 * settings.json when globalFile does not exist yet. Refuses to silently overwrite enabled
 * fork settings that diverge from an existing globalFile.
 */
export function resolveGlobalInstructions(settingsFile, globalFile, { check = false } = {}) {
  const settingsData = readJsonOptional(settingsFile);
  const forkGlobal = settingsData?.globalInstructions;
  const forkEnabled = forkGlobal?.enabled === true;
  const forkText = typeof forkGlobal?.text === "string" ? forkGlobal.text : "";
  const forkTrimmed = normalizeNewlines(forkText).trim();

  if (!existsSync(globalFile)) {
    if (forkEnabled && forkTrimmed) {
      const migratedText = `${normalizeNewlines(forkText).trimEnd()}\n`;
      if (!check) writeFileAtomic(globalFile, migratedText, "global");
      return { text: migratedText, migrated: true, clearForkGlobal: true };
    }
    return { text: "", migrated: false, clearForkGlobal: forkEnabled };
  }

  const fileText = readFileSync(globalFile, "utf8");
  const fileTrimmed = normalizeNewlines(fileText).trim();
  if (forkEnabled && forkTrimmed && forkTrimmed !== fileTrimmed) {
    throw new Error(
      `T3 settings (${settingsFile}) still have enabled globalInstructions that differ from ${globalFile}. Merge any changes into ${globalFile} and disable Global Instructions in T3 Settings, then re-run.`,
    );
  }
  return { text: fileText, migrated: false, clearForkGlobal: forkEnabled };
}

/**
 * Syncs the shared folder's sharedInstructions and per-computer global-instructions.md into
 * a marked block in every provider/account instruction file, links/copies Antigravity profiles
 * for fork compatibility, and clears duplicate server-side instruction keys in T3 settings.json.
 */
export function syncManagedInstructions({
  sharedFile,
  globalFile,
  settingsFile,
  t3Home,
  home = homedir(),
  accounts = {},
  skillHomes = [],
  extraFiles = [],
  skipHomes = [],
  env = {},
  platform = process.platform,
  expand,
  check = false,
  host = hostname(),
} = {}) {
  const shared = readJsonOptional(sharedFile) ?? {};
  const sharedText = typeof shared.sharedInstructions === "string" ? shared.sharedInstructions : "";
  const { text: globalText, migrated, clearForkGlobal } = resolveGlobalInstructions(
    settingsFile,
    globalFile,
    { check },
  );
  const instructions = combineInstructions(sharedText, globalText);
  // With no instructions to deliver, the files stay the user's own.
  const body = instructions && `${instructions}\n\n${hostFacts(host)}`;
  const t3Settings = readJsonOptional(settingsFile);
  const targets = resolveInstructionTargets({
    home,
    accounts,
    skillHomes,
    t3Settings,
    extraFiles,
    skipHomes,
    env,
    platform,
    expand,
  });

  const updatedFiles = [];
  for (const file of targets) {
    const existing = existsSync(file) ? readFileSync(file, "utf8") : null;
    const next = updateManagedBlock(existing, body, { filePath: file });
    if (next === existing) continue;
    updatedFiles.push(file);
    if (!check && next !== null) {
      writeFileAtomic(file, next, "instructions");
    }
  }

  const userGeminiFile = path.join(home, ".gemini", "GEMINI.md");
  const updatedProfiles = syncAntigravityProfiles(t3Home, userGeminiFile, { check, platform });

  const clearedSettings = [];
  if (settingsFile && existsSync(settingsFile)) {
    const raw = readFileSync(settingsFile, "utf8");
    const current = JSON.parse(raw.replace(/^\uFEFF/, ""));
    const nextSettings = { ...current };
    if (Object.hasOwn(nextSettings, "sharedInstructions")) {
      delete nextSettings.sharedInstructions;
      clearedSettings.push("sharedInstructions");
    }
    if (clearForkGlobal && Object.hasOwn(nextSettings, "globalInstructions")) {
      delete nextSettings.globalInstructions;
      clearedSettings.push("globalInstructions");
    }
    if (clearedSettings.length && !check) {
      writeFileAtomic(
        settingsFile,
        JSON.stringify(nextSettings, null, 2) + (raw.endsWith("\n") ? "\n" : ""),
        "instructions-settings",
      );
    }
  }

  return { migrated, updatedFiles, updatedProfiles, clearedSettings, targets };
}
