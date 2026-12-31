#!/usr/bin/env python3
"""The user's own password list, a text file in their Drive, for agent sessions.

  passwords.py list            names only, never a value
  passwords.py get "WORDS"     the one value whose section and name hold all WORDS, on standard output:
                               use it inside $(...) or redirect it to a file, never let it print
  passwords.py add "NAME"      stores the value read from standard input; an entry of that name is replaced

Lines of the list: "  name: value" below a section line. After "password: " only the next word counts,
otherwise the first word (a value that "add" stored counts whole). The place is in
~/.config/t3-workflows/passwords.json: {"file": "REMOTE:path"}, read with rclone."""
import fcntl, json, os, re, subprocess, sys, time

HEAD = "ADDED BY SESSIONS (name = value, the whole rest of the line is the value)"
SECRET = re.compile(r"password|passphrase|wi-fi|pin\b|key\b|secret|licen[cs]e|login|account|google|github", re.I)
HOME = os.path.expanduser("~")
PLACE = json.load(open(os.path.join(HOME, ".config/t3-workflows/passwords.json")))["file"]
COPY = os.path.join(HOME, ".config/t3-workflows/passwords.copy")


def rclone(*args, data=None):
    for wait in (2, 5, 10, 20, None):
        r = subprocess.run(["rclone", *args], input=data, capture_output=True)
        if r.returncode == 0:
            return r.stdout
        if wait is None:
            sys.exit("The list could not be reached: " + r.stderr.decode("utf-8", "replace")[-200:])
        time.sleep(wait)


def lately():
    """The list; Drive is slow at times, so a copy only this user can read answers for ten minutes, or when Drive does not."""
    try:
        if time.time() - os.path.getmtime(COPY) < 600:
            return open(COPY, encoding="utf-8").read()
    except OSError:
        pass
    try:
        r = subprocess.run(["rclone", "cat", PLACE], capture_output=True, timeout=25)
        if r.returncode == 0 and r.stdout.strip():
            keep(r.stdout.decode("utf-8"))
            return r.stdout.decode("utf-8")
    except subprocess.TimeoutExpired:
        pass
    return open(COPY, encoding="utf-8").read() if os.path.exists(COPY) else rclone("cat", PLACE).decode("utf-8")


def keep(text):
    with open(os.open(COPY + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(COPY + ".new", COPY)


def entries(text):
    section = ""
    for number, line in enumerate(text.splitlines()):
        if line and not line[0].isspace():
            section = line.split(" (")[0].split(",")[0].strip()
            if section.startswith("FOR AGENTS"):
                return
            continue
        if section and HEAD.startswith(section):
            name, mark, value = line.strip().partition(" = ")
            if mark:
                yield number, section, name, value
            continue
        name, mark, value = line.strip().rpartition("password: ") if "password: " in line else line.strip().partition(": ")
        if not mark or not value.strip():
            continue
        name = (name + "password") if mark == "password: " else name
        name = re.sub(r"(: )\S+, password$", " password", name)
        yield number, section, name, value.split()[0].rstrip(",;")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("list", "get", "add") or (sys.argv[1] != "list" and len(sys.argv) != 3):
        sys.exit(__doc__)
    text = lately()
    if not text.strip():
        sys.exit("The list is empty or was moved: look for it in the Drive before changing anything.")
    found = list(entries(text))
    if sys.argv[1] == "list":
        for _, section, name, _ in found:
            if SECRET.search(section + " " + name):
                print(f"{section} | {name}")
        return
    if sys.argv[1] == "get":
        words = sys.argv[2].lower().split()
        hits = [e for e in found if all(w in e[2].lower() for w in words)]
        hits = hits or [e for e in found if all(w in (e[1] + " " + e[2]).lower() for w in words)]
        if len(hits) > 1:
            hits = [e for e in hits if e[2].lower().endswith("password")] or hits
        if len(hits) != 1:
            sys.exit(f"{len(hits)} entries fit" + "".join(f"\n{s} | {n}" for _, s, n, _ in hits[:9]))
        sys.stdout.write(hits[0][3])
        return
    name, value = sys.argv[2].strip(), sys.stdin.read().strip("\r\n")
    if not value.strip() or "\n" in value or not name or " = " in name or "\n" in name:
        sys.exit("One name without ' = ' and one value on one line.")
    with open(os.path.join(HOME, ".config/t3-workflows/passwords.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        text = rclone("cat", PLACE).decode("utf-8")
        lines, new = text.splitlines(), f"  {name} = {value}"
        old = [n for n, s, m, _ in entries(text) if HEAD.startswith(s) and m == name]
        if old:
            lines[old[0]] = new
        elif HEAD in lines:
            lines.insert(lines.index(HEAD) + 1, new)
        else:
            at = next((i for i, l in enumerate(lines) if l.startswith("FOR AGENTS")), len(lines))
            lines[at:at] = [HEAD, new, ""]
        out = "\n".join(lines) + "\n"
        rclone("rcat", PLACE, data=out.encode("utf-8"))
        if rclone("cat", PLACE).decode("utf-8") != out:
            sys.exit("The list in the Drive is not what was written: check it now (Drive keeps the earlier version).")
        keep(out)
    print("kept:", name)


main()
