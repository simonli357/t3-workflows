#!/usr/bin/env node
import { runHooks } from "./hooks.mjs";
import { chmodSync, existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, readlinkSync, realpathSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { accounts, defaultAccounts, settings, sharedDir, configPath, expandPath } from "../skills/t3-fork-session/scripts/config.mjs";
import { syncManagedInstructions } from "./instructions.mjs";
import { applyAccountInstances, applySharedSettings } from "./shared-settings.mjs";
const check = process.argv.includes("--check");
const remove = process.argv.includes("--remove");
if (check) {
  runHooks(settings, "doctor", process.argv.slice(2));
  if (process.argv.includes("--only")) process.exit(0);
}
const root = fileURLToPath(new URL("..", import.meta.url));
const home = homedir();
const configuredHomes = settings.skillHomes ?? readdirSync(home).filter((n) => /^\.(codex|claude)(-.+)?$/.test(n) && lstatSync(path.join(home,n)).isDirectory()).map((n) => path.join(home,n));
const accountHomes = Object.values(accounts).map((account) => account.skillHome).filter(Boolean);
const targets = [...new Set([path.join(home,".agents","skills"), ...[...configuredHomes, ...accountHomes].map((h) => path.join(expandPath(h), "skills"))])];
function link(target, source, directory = true) {
  let info;
  try { info = lstatSync(target); } catch (error) { if(error.code!=="ENOENT") throw error; }
  if (remove) {
    if (info?.isSymbolicLink() && existsSync(target) && realpathSync(target) === realpathSync(source)) unlinkSync(target);
    return;
  }
  // Another checkout of this package, such as an older one: this one takes over.
  if (info?.isSymbolicLink() && !check && /[\\/]t3-workflows[\\/](skills|bin)[\\/][^\\/]+[\\/]?$/.test(readlinkSync(target)) && !(existsSync(target) && realpathSync(target) === realpathSync(source))) {
    unlinkSync(target);
    info = undefined;
  }
  if (info) {
    if (!info.isSymbolicLink()) throw new Error(`Refusing to overwrite unmanaged installation ${target}. Migrate it explicitly.`);
    if (existsSync(target) && realpathSync(target) === realpathSync(source)) return;
    if (check) throw new Error(`Incorrect installation: ${target}`);
    throw new Error(`Existing link points elsewhere: ${target}; inspect before replacing it.`);
  }
  if (check) throw new Error(`Missing installation: ${target}`);
  mkdirSync(path.dirname(target), {recursive:true});
  symlinkSync(source,target,directory && process.platform === "win32" ? "junction" : directory ? "dir" : "file");
}
for (const target of targets) {
  const dest = path.join(target,"t3-fork-session");
  link(dest,path.join(root,"skills","t3-fork-session"));
  if(remove) {for(const name of ["report-progress","task-list"]) link(path.join(target,name),path.join(root,"skills",name));continue;}
  for(const name of ["SKILL.md","scripts/config.mjs","scripts/fork-session.mjs","scripts/report-stats.mjs"])
    if(!readFileSync(path.join(dest,name),"utf8").trim()) throw new Error(`Empty installed file: ${dest}/${name}`);
  console.log(`${check ? "Verified" : "Installed"} ${dest}`);
  for(const name of ["report-progress","t3-weekly-update","task-list"].filter((name)=>existsSync(path.join(root,"skills",name)))) {
    const skill = path.join(target,name);
    link(skill,path.join(root,"skills",name));
    if(!readFileSync(path.join(skill,"SKILL.md"),"utf8").trim()) throw new Error(`Empty installed file: ${skill}/SKILL.md`);
    console.log(`${check ? "Verified" : "Installed"} ${skill}`);
  }
}
const bin = path.join(home,".local","bin");
if (process.platform === "win32") {
  const target = path.join(bin,"t3w.cmd");
  const content = `@echo off\r\n"${process.execPath}" "${path.join(root,"bin","t3w.mjs")}" %*\r\n`;
  if(remove) unlinkSync(target);
  else if(check) {if(!existsSync(target)||readFileSync(target,"utf8").toLowerCase()!==content.toLowerCase())throw new Error(`Missing or stale ${target}`);}
  else {mkdirSync(bin,{recursive:true});writeFileSync(target,content);}
} else {
  if(!check) chmodSync(path.join(root,"bin","t3w.mjs"),0o755);
  link(path.join(bin,"t3w"),path.join(root,"bin","t3w.mjs"),false);
}
if (remove) {
  console.log("Removed the global skills and t3w.");
  process.exit(0);
}
const t3Home = process.env.T3CODE_HOME ?? settings.connection?.home ?? path.join(home, ".t3");
const t3Settings = path.join(t3Home, "userdata", "settings.json");
const sharedFile = path.join(sharedDir, "settings.json");
const globalInstructionsFile = settings.globalInstructionsFile
  ? expandPath(settings.globalInstructionsFile)
  : path.join(path.dirname(configPath), "global-instructions.md");
const sharedKeys = applySharedSettings(sharedFile, t3Settings, { check });
if (check && sharedKeys.length) throw new Error(`Stale shared settings in ${t3Settings}: ${sharedKeys.join(", ")}`);
if (sharedKeys.length) console.log(`Updated shared settings in ${t3Settings}: ${sharedKeys.join(", ")}`);
const addedInstances = applyAccountInstances(accounts, t3Settings, { check, expand: expandPath });
if (check && addedInstances.length) throw new Error(`Missing T3 provider instances in ${t3Settings}: ${addedInstances.join(", ")}`);
if (addedInstances.length) console.log(`Registered T3 provider instances in ${t3Settings}: ${addedInstances.join(", ")}`);
const instructionResult = syncManagedInstructions({
  sharedFile,
  globalFile: globalInstructionsFile,
  settingsFile: t3Settings,
  t3Home,
  home,
  accounts,
  skillHomes: settings.skillHomes,
  extraFiles: settings.instructionFiles,
  skipHomes: settings.instructionsSkip,
  env: process.env,
  expand: expandPath,
  check,
});
if (check) {
  if (instructionResult.migrated) throw new Error(`Unmigrated globalInstructions in ${t3Settings}; run t3w update to migrate to ${globalInstructionsFile}`);
  if (instructionResult.updatedFiles.length) throw new Error(`Stale managed instructions in: ${instructionResult.updatedFiles.join(", ")}`);
  if (instructionResult.updatedProfiles.length) throw new Error(`Stale Antigravity profile links/copies: ${instructionResult.updatedProfiles.join(", ")}`);
  if (instructionResult.clearedSettings.length) throw new Error(`Duplicate server-side instruction keys remain in ${t3Settings}: ${instructionResult.clearedSettings.join(", ")}`);
} else {
  if (instructionResult.migrated) console.log(`Migrated globalInstructions to ${globalInstructionsFile}`);
  for (const file of instructionResult.updatedFiles) console.log(`Updated managed instructions in ${file}`);
  for (const link of instructionResult.updatedProfiles) console.log(`Synced Antigravity profile rule ${link}`);
  if (instructionResult.clearedSettings.length) console.log(`Cleared duplicate server-side instruction keys in ${t3Settings}: ${instructionResult.clearedSettings.join(", ")}`);
}
if (Array.isArray(settings.enabledAccounts)) {
  const hidden = Object.keys(defaultAccounts).filter((key) => !settings.enabledAccounts.includes(key));
  if (hidden.length) console.log(`Note: enabledAccounts in ${configPath} hides registry accounts: ${hidden.join(", ")}`);
}
console.log("Global skill and command verified. New sessions discover the installation.");
