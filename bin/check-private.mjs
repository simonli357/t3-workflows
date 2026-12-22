#!/usr/bin/env node
// Refuses commits that carry private things. hooks/pre-push runs it before every push and `t3w release weekly`
// on the rebased patches. The forbidden words stay out of this repository: private-words.txt in the private
// shared folder holds one regular expression a line, matched without regard to case.
//   check-private.mjs                    git's pre-push lines on stdin
//   check-private.mjs REPOSITORY RANGE   these commits
//   check-private.mjs --text NAME        stdin as plain text
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { sharedDir } from "../skills/t3-fork-session/scripts/config.mjs";

const EMAIL = /[\w.+-]+@(?:[a-z][\w-]*\.)+[a-z]{2,}/gi; // not name@1.2.3.patch
const PUBLIC_EMAIL = /^(?:git|noreply)@|@users\.noreply\.github\.com$|[@.](?:example|test|invalid)(?:\.\w+)?$/i;

export function readWords(file = path.join(sharedDir, "private-words.txt")) {
  if (!existsSync(file)) throw new Error(`No list of private words at ${file}; copy it from another computer.`);
  const words = readFileSync(file, "utf8").split(/\r?\n/).filter((line) => line.trim() && !line.startsWith("#"));
  if (!words.length) throw new Error(`The list of private words is empty: ${file}`);
  return new RegExp(words.map((word) => `(?:${word})`).join("|"), "i");
}

/** What is private in one line of text, or undefined. A lock file may name the authors of packages. */
export function findPrivate(line, words, file = "") {
  return line.match(words)?.[0] ?? (/\block\b/.test(file) ? undefined : line.match(EMAIL)?.find((address) => !PUBLIC_EMAIL.test(address)));
}

/** Checks the identity, message, file names and added lines of each commit `git log` selects. */
export function checkCommits(repository, selection, words) {
  const log = spawnSync("git", ["-C", repository, "log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
    "--format=%x00%h%x00%an <%ae>%x00%cn <%ce>%x00%B%x00", ...selection], { encoding: "utf8", maxBuffer: 2 ** 30 });
  if (log.status !== 0) throw new Error(log.stderr || String(log.error));
  const found = [];
  const parts = log.stdout.split("\0");
  for (let i = 1; i + 4 < parts.length; i += 5) {
    const [commit, author, committer, message, diff] = parts.slice(i, i + 5);
    const add = (where, line) => {
      const hit = findPrivate(line, words, where);
      if (hit) found.push(`${commit} ${where}: ${hit}`);
    };
    // Someone else's patch keeps its author; whoever commits it here uses GitHub's noreply address.
    if (words.test(author)) found.push(`${commit} author: ${author}`);
    add("committer", committer);
    for (const line of message.split("\n")) add("message", line);
    let file = "";
    for (const line of diff.split("\n")) {
      if (line.startsWith("diff --git ")) add("file name", (file = line.slice(line.lastIndexOf(" b/") + 3)));
      else if (line.startsWith("+") && !line.startsWith("+++ ")) add(file, line.slice(1));
    }
  }
  return found;
}

/** Git's pre-push input: only commits that no remote and no tag has yet, so upstream's own are left alone. */
export function checkPush(input, words, repository = ".") {
  const found = [];
  for (const line of input.split("\n").filter(Boolean)) {
    const [, local, remoteRef] = line.split(" ");
    if (/^0+$/.test(local)) continue;
    const hit = findPrivate(remoteRef, words);
    if (hit) found.push(`branch ${remoteRef}: ${hit}`);
    found.push(...checkCommits(repository, [local, "--not", "--remotes", "--tags"], words));
  }
  return found;
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  try {
    const [first, second] = process.argv.slice(2);
    const words = readWords();
    const stdin = () => readFileSync(0, "utf8");
    const found = first === "--text"
      ? stdin().split("\n").flatMap((line, i) => { const hit = findPrivate(line, words); return hit ? [`${second} line ${i + 1}: ${hit}`] : []; })
      : first ? checkCommits(first, [second], words) : checkPush(stdin(), words);
    if (found.length) {
      console.error(`Refused: private things in what would leave this computer.\n${[...new Set(found)].slice(0, 30).join("\n")}\n`
        + "Replace them with invented values in the commit that adds them. If these are upstream's commits, fetch its tags first.");
      process.exitCode = 1;
    }
  } catch (error) { console.error(error.message); process.exitCode = 1; }
}
