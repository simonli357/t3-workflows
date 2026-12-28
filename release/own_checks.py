"""The parts of weekly-checks/checks.yml on our own computers, for when GitHub starts no jobs (weekly.py).

`upstream.ownChecks` lists the computers, the fastest first:
  name     as in upstream.computers, whose ssh and repo it then has; without ssh it is this computer
  queue    the command that runs a program when this computer has room for it, with {gb} for the memory it asks for
  workers  the memory of each worker in GB; a worker does one part after the other
  shell    for a Windows computer: what starts a program in its Linux, such as ["wsl", "-d", "NAME", "-e"]
  folder   where the checks live there and keep their checkouts for the next run, best on the disk of the package store: a new
           checkout takes minutes. Without it they get a workenv job, which needs room for 5 GB and is emptied after they passed
           A Git of their own in `folder`/git goes before the computer's: they need 2.47 or later, as on GitHub's machines
  env      settings for the checks there; without VITEST_MAX_WORKERS a worker runs one test file at a time for every 2 GB

Every worker asks its computer's queue at once. The first that starts takes the longest part, and so on, so a computer that is
busy, short of memory or gone does less and the others do its part. A part that failed runs once more when nothing else of ours
runs on that computer; what then fails has failed. When no part is left, a free worker also does the one that has run longest,
if that takes longer than it should: the first result counts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import tarfile
import threading
import time

HERE = Path(__file__).resolve().parent / 'weekly-checks'
WORD = 't3-weekly-checks'  # the folder's name, by which a queue can know these checks
# Seconds that a part takes on GitHub's machines, and the memory it needs in GB; for a part that is not here, OTHER.
PARTS = {'types': (136, 6), 'types ChatView': (34, 8), 'knip': (40, 5), 'i18n': (16, 3), 'rest': (50, 3), 'tests': (120, 5)}
SHARES = 10  # of the tests: twice GitHub's five, so that a busy computer finishes one in time and less is lost with one
OTHER = (60, 4)
LONGEST = 600  # seconds for one part
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=4',
       # One connection for all: a busy computer refuses some of many, and each takes seconds.
       '-o', 'ControlMaster=auto', '-o', 'ControlPersist=60', '-o', f'ControlPath=/tmp/t3-checks-{os.getpid()}-%C']
LEFT_OUT = re.compile(r'\.repos|apps/mobile/modules/t3-terminal/Vendor/.*\.a')  # as in checks.yml: large, and no check reads them


def needs(part):
    return PARTS.get(part) or PARTS.get(part.split()[0]) or OTHER


def queued(queue, command, seconds):
    """Whether a program passed in time in a queue. On a busy computer one outside it gets a small share of the processors."""
    process = subprocess.Popen([word.format(gb=1) for word in queue] + command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        return not process.wait(seconds)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return False


def pack(src, commit, base, file, queue=None):
    """A bundle with one commit for each of the two trees; the name of the first. The same trees give the same commits."""
    env = {**os.environ, **{f'GIT_{who}_{what}': value for who in ('AUTHOR', 'COMMITTER')
                            for what, value in (('NAME', 'checks'), ('EMAIL', 'checks@localhost'), ('DATE', '2000-01-01T00:00:00Z'))}}

    def git(*args, text=''):
        done = subprocess.run(['git', '-C', str(src), *args], input=text, capture_output=True, text=True, env=env, timeout=300)
        if done.returncode:
            raise RuntimeError(f'git {args[0]} failed (exit {done.returncode}): {done.stderr[-500:]}')
        return done.stdout.strip()

    def tree(name, path=''):
        entries = []
        for entry in git('ls-tree', '-z', name).split('\0'):
            if not entry:
                continue
            (mode, kind, sha), file = entry.split('\t')[0].split(), entry.split('\t', 1)[1]
            if LEFT_OUT.fullmatch(path + file):
                continue
            if kind == 'tree' and ('apps/mobile/modules/t3-terminal/Vendor/'.startswith(path + file + '/')
                                   or path.startswith('apps/mobile/modules/t3-terminal/Vendor/')):
                sha = tree(sha, path + file + '/')
            entries.append(f'{mode} {kind} {sha}\t{file}\0')
        return git('mktree', '-z', text=''.join(entries))

    first = git('commit-tree', tree(base + '^{tree}'), '-m', 'base')
    second = git('commit-tree', tree(commit + '^{tree}'), '-p', first, '-m', 'checked')
    git('update-ref', 'refs/own-checks', second)
    # Quick rather than small: a third of the time for a sixth more to send.
    create = ['-c', 'pack.window=0', '-c', 'pack.compression=1', 'bundle', 'create', '--quiet', str(file), 'refs/own-checks']
    file.parent.mkdir(exist_ok=True)
    if not (queue and queued(queue, ['git', '-C', str(src), *create], 60)):
        git(*create)
    if first != second:  # for a computer that has the base from an earlier run
        git('bundle', 'create', '--quiet', str(small(file)), 'refs/own-checks', '^' + first)
    git('update-ref', '-d', 'refs/own-checks')
    return first, second


def small(bundle):
    return bundle.with_name('changes.bundle')


class Computer:
    def __init__(self, entry):
        self.name, self.ssh, self.shell = entry['name'], entry.get('ssh'), entry.get('shell', [])
        self.queue, self.workers, self.env = entry['queue'], entry['workers'], entry.get('env', {})
        self.folder, self.busy, self.alone, self.said = entry.get('folder'), 0, False, []
        self.keeps = bool(self.folder)

    def command(self, *args):
        args = [str(a) for a in args]
        if not self.ssh:
            return args
        # Windows hands the line to cmd, which knows no quotes of a Unix shell.
        return [*SSH, self.ssh, ' '.join([*self.shell, *args]) if self.shell else shlex.join(args)]

    def call(self, *args, data=None, timeout=120):
        return subprocess.run(self.command(*args), input=data, capture_output=True, timeout=max(5, timeout))

    def bring(self, files, base, mark, left):
        """Our files in its folder, unless they are there: `checks/mark` says which. It is emptied first and written last, so that
        half a copy is not taken for a whole. When the checkouts of all its workers have the base, only our changes go there."""
        there = self.call('cat', f'{self.folder}/checks/mark').stdout.decode(errors='replace').strip()
        if there == mark:
            return
        if all(self.call('git', '-C', f'{self.folder}/lane{n}', 'cat-file', '-e', base).returncode == 0 for n in range(len(self.workers))):
            files, mark = {**files, 'source.bundle': small(files['source.bundle'])}, mark + ' changes'
            if there == mark:
                return
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode='w') as tar:
            tar.addfile(tarfile.TarInfo('checks/mark'))
            for name, file in files.items():
                tar.add(file, name)
            last = tarfile.TarInfo('checks/mark')
            last.size = len(mark)
            tar.addfile(last, io.BytesIO(mark.encode()))
        self.call('mkdir', '-p', self.folder)
        for last in (False, False, True):  # a connection may drop, or be refused for a moment
            try:
                done = self.call('tar', '-xf', '-', '-C', self.folder, data=packed.getvalue(), timeout=left())
                if not done.returncode:
                    return
                problem = done.stderr.decode(errors='replace').replace('\0', '')[-300:]
            except subprocess.TimeoutExpired:
                problem = 'too slow'
            if last or left() < 60:
                raise RuntimeError(f'could not copy the source: {problem}')
            time.sleep(5)


class Checks:
    """What is still to do, who does what, and the results. Every method is called with the lock held."""

    def __init__(self, parts, limit, done, keep=lambda passed: None):
        self.limit, self.results, self.changed = limit, dict(done), threading.Condition()
        self.waiting = sorted((p for p in parts if p not in done), key=lambda p: -needs(p)[0])
        self.parts, self.first, self.runs = parts, {}, []  # first: the failed result of a part that gets its second try
        self.keep = keep  # called with what has passed so far, for a run that is ended before its end
        self.sizes, self.stopped = [], False  # the memory of every worker that is or may still come

    def over(self):
        return self.stopped or len(self.results) == len(self.parts) or time.time() > self.limit

    def fits(self, part, gb):
        return gb >= min(needs(part)[1], max(self.sizes))  # what is too large for all gets the largest worker

    def useful(self, gb):
        # An unfinished run may still need a retry or replacement. A slow copy of a passed part cannot.
        return not self.over() and any(p not in self.results and self.fits(p, gb) for p in self.parts)

    def take(self, computer, gb):
        """The next part for a free worker, or None when there is nothing left to do."""
        while self.useful(gb):
            if not computer.alone:
                fits = [p for p in self.waiting if self.fits(p, gb)]
                found = next((p for p in fits if p not in self.first), None)
                if not found and fits and not computer.busy:  # a second try runs alone here
                    found = fits[0]
                    computer.alone = True
                if found:
                    self.waiting.remove(found)
                elif not self.waiting:
                    slow = [r for r in self.runs if time.time() - r['since'] > needs(r['part'])[0] + 30 and r['computer'] is not computer
                            and r['part'] not in self.results and r['part'] not in self.first and self.fits(r['part'], gb)
                            and sum(o['part'] == r['part'] for o in self.runs) == 1]
                    found = min(slow, key=lambda r: r['since'])['part'] if slow else None
                if found:
                    run = {'part': found, 'computer': computer, 'since': time.time()}
                    self.runs.append(run)
                    computer.busy += 1
                    return run
            self.changed.wait(2)
        return None

    def give(self, run, result):
        """The result of a part, or None when its worker was lost."""
        part, computer = run['part'], run['computer']
        self.runs.remove(run)
        computer.busy -= 1
        computer.alone = False
        others = any(r['part'] == part for r in self.runs)
        if part in self.results:
            pass
        elif result is None:
            if not others and part not in self.waiting:
                self.waiting.insert(0, part)
        elif result['code'] and part not in self.first:
            self.first[part] = result
            if not others:
                self.waiting.append(part)
        elif result['code'] and others:
            pass
        else:
            self.results[part] = {**result, 'computer': computer.name, 'first': self.first.get(part)}
            self.keep({p: r for p, r in self.results.items() if not r['code']})
            if part in self.waiting:
                self.waiting.remove(part)
        self.changed.notify_all()


def records(result):
    return {name: json.loads(text) for name, text in result['files'].items() if name.endswith('.json')}


def again(first):
    """What a second try runs: of the tests only the files that failed, of the rest everything."""
    failed = [r for r in records(first).values() if not r['passed']]
    names = [name for r in failed for name in r.get('failing', [])]
    return {'CHECK_ONLY': '\n'.join(names)} if names and all(r.get('failing') for r in failed) else {}


def work(checks, computer, number, gb, base, say):
    try:
        serve(checks, computer, number, gb, base, say)
    finally:
        with checks.changed:
            checks.sizes.remove(gb)
            checks.changed.notify_all()


def serve(checks, computer, number, gb, base, say):
    """One worker: started through the queue of its computer, and twice more when it is lost while there is work."""
    for wait in (0, 10, 30):
        with checks.changed:
            if checks.changed.wait_for(lambda: not checks.useful(gb), wait):
                return
        if wait:
            try:
                computer.bring_again()  # a checkout that could not be brought up to date is gone, and its base with it
            except Exception as error:
                say(f'{computer.name}, worker {number}: {error}')
        queue = [word.format(gb=gb) for word in computer.queue]
        station = f'{computer.folder}/checks/station.py'
        command = computer.command('python3', station, 'lane', computer.folder, number, *queue, 'python3', station, 'worker', computer.folder, number)
        asked, name = time.time(), f'{computer.name}, worker {number}'
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        threading.Thread(target=watch, args=(checks, process, gb), daemon=True).start()
        heard = lambda: json.loads(process.stdout.readline() or b'{"lost": "the connection ended"}')
        run = None
        try:
            answer = heard()
            if 'ready' in answer:
                say(f'{name}: ready after {time.time() - asked:.0f} s {json.dumps(answer["ready"])}')
            while 'lost' not in answer:
                with checks.changed:
                    run = checks.take(computer, gb)
                    if not run:
                        return
                    left = checks.limit - time.time()
                    first = checks.first.get(run['part'])
                env = {'VITEST_MAX_WORKERS': str(max(2, gb // 2)), **computer.env, **(again(first) if first else {})}
                order = {'part': run['part'], 'base': base, 'seconds': max(20, min(LONGEST, round(left - 10))), 'env': env}
                process.stdin.write(json.dumps(order).encode() + b'\n')
                process.stdin.flush()
                answer = heard()
                if 'lost' not in answer:
                    say(f'{name}: {run["part"]} {"failed" if answer["code"] else "passed"} after {answer["seconds"]} s, '
                        f'at most {answer["memory"]} of {gb} GB')
                    if answer['code']:
                        say('\n'.join(r['cause'][-1500:] for r in records(answer).values() if not r['passed']) or answer['output'][-1500:])
                    with checks.changed:
                        checks.give(run, answer)
                    run = None
            problem = answer['lost']
        except (OSError, ValueError) as error:
            problem = str(error)
        finally:
            finish(process)
        with checks.changed:
            if run:
                checks.give(run, None)
            if not checks.useful(gb):
                return
        problem = (problem + ' ' + process.stderr.read().decode(errors='replace').replace('\0', '').strip())[-600:]
        computer.said.append(f'worker {number}: {problem}')
        say(f'{name}: lost: {problem}')


def watch(checks, process, gb):
    """Ends the worker when there is nothing left to do for it, also while it waits in a queue or does a part twice."""
    while process.poll() is None:
        with checks.changed:
            if not checks.useful(gb):
                break
            checks.changed.wait(2)
    finish(process)


def finish(process):
    try:
        process.stdin.close()  # the lane reads it, ends its worker and then itself
    except OSError:
        pass
    try:
        process.wait(8)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def check(entries, make_folder, src, commit, base, parts, out, kept, limit, say):
    """Runs the parts that have not passed yet and returns one line about where they ran, and for each part that has no result
    why. What passed is in the folder `kept` for every later run with the same files, base and checks, also under the name of
    another commit. `out/results` then holds the records as GitHub's artifacts do."""
    out.mkdir(parents=True, exist_ok=True)
    computers, results, started = [Computer(e) for e in entries], out / 'results', time.time()
    bundle = out / WORD / 'source.bundle'
    base_commit, checked = pack(src, commit, base, bundle, next((c.queue for c in computers if not c.ssh), None))
    say(f'The source is packed after {time.time() - started:.0f} s')
    (out / 'commit').write_text(checked)
    files = {'source.bundle': bundle, 'checks/commit': out / 'commit',
             **{f'checks/{name}': HERE / name for name in ('vp', 'times.json', 'station.py')}}
    mark = hashlib.sha256(b''.join(hashlib.sha256(f.read_bytes()).digest() for n, f in files.items() if f != bundle)).hexdigest()[:16]
    kept.mkdir(parents=True, exist_ok=True)
    passed_file = kept / f'{mark}.json'
    known = json.loads(passed_file.read_text()) if passed_file.exists() else {}
    done = {part: r for part, r in known.items() if part in parts}
    if done:
        say(f'Passed before with the same files: {", ".join(done)}')
    for old in sorted(kept.glob('*.json'), key=lambda f: -f.stat().st_mtime)[9:]:
        if old != passed_file:
            old.unlink()
    folders_file = out / 'folders.json'
    folders = json.loads(folders_file.read_text()) if folders_file.exists() else {}

    def keep(passed):
        new = passed_file.with_suffix('.new')
        new.write_text(json.dumps({**known, **passed}))  # also what passed before and is not asked for this time
        new.replace(passed_file)

    checks = Checks(parts, limit, done, keep)
    checks.sizes = [gb for c in computers for gb in c.workers]

    def join(computer):
        """Brings one computer in; its workers go on by themselves."""
        try:
            if not computer.folder:
                computer.folder = folders.get(computer.name) or f'{make_folder(computer.name)}/{WORD}'
                folders[computer.name] = computer.folder
                folders_file.write_text(json.dumps(folders))
            one = threading.Lock()

            def bring():
                with one:
                    computer.bring(files, base_commit, mark, lambda: checks.limit - time.time())
            computer.bring_again = bring
            bring()
            say(f'{computer.name}: has the source after {time.time() - started:.0f} s')
        except Exception as error:
            computer.said.append(str(error)[-600:])
            say(f'{computer.name}: left out: {error}')
            with checks.changed:
                for gb in computer.workers:
                    checks.sizes.remove(gb)
                checks.changed.notify_all()
            return
        with ThreadPoolExecutor(len(computer.workers)) as pool:
            for number, gb in enumerate(computer.workers):
                pool.submit(work, checks, computer, number, gb, base_commit, say)

    joining = [threading.Thread(target=join, args=(c,), daemon=True) for c in computers]
    try:
        for thread in joining:
            thread.start()
        with checks.changed:
            while not checks.over() and any(t.is_alive() for t in joining):
                checks.changed.wait(2)
    finally:
        with checks.changed:
            checks.stopped = True
            checks.changed.notify_all()
        for thread in joining:
            thread.join(20)
    shutil.rmtree(results, ignore_errors=True)
    missing = {}
    for number, part in enumerate(parts):
        # A part that failed once and had no time for its second try has failed.
        result = checks.results.get(part) or checks.first.get(part)
        if result:
            write(results / f'results-{number}', result)
            if result['code'] and all(r['passed'] for r in records(result).values()):
                missing[part] = f"exit {result['code']}: {result['output'][-1500:]}"
        else:
            missing[part] = 'no result. ' + ('; '.join(f'{c.name}: ' + (' / '.join(c.said) or 'no room in its queue in this time, or not finished')
                                                       for c in computers))
    if len(checks.results) == len(parts) and not any(r['code'] for r in checks.results.values()):
        for computer in computers:  # 5 GB on each that nobody needs any more
            if computer.folder and not computer.keeps:
                subprocess.Popen(computer.command('python3', f'{computer.folder}/checks/station.py', 'clean', computer.folder),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    where = {c.name: [p for p in parts if checks.results.get(p, {}).get('computer') == c.name] for c in computers}
    return ('our own computers in {:.0f} s: '.format(time.time() - started)
            + '; '.join(f'{name}: {", ".join(does) or "nothing"}' for name, does in where.items())), missing


def write(folder, result):
    """The records of a part as if it had run once; what failed in its first try and then passed is named in secondTry."""
    folder.mkdir(parents=True)
    first = result.get('first')
    for name, text in (first['files'] if first else {}).items():
        (folder / f'first-{name}l' if name.endswith('.json') else folder / f'first-{name}').write_text(text)
    found, before = records(result), records(first) if first else {}
    for name, text in result['files'].items():
        if name in found:
            record = found[name]
            old = next((r for r in before.values() if r['check'] == record['check'] and not r['passed']), None)
            if old:
                record['secondTry'] = sorted({*record['secondTry'], *(old.get('failing') or [f"{record['part']}: vp {record['check']}"])})
                record['notRun'] = sorted({*record['notRun'], *old['notRun']})
            text = json.dumps(record, indent=2)
        (folder / name).write_text(text)
    if first and not before:  # it ended without any record, such as at its time limit
        (folder / 'first.txt').write_text(first['output'])
