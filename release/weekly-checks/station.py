#!/usr/bin/env python3
"""What own_checks.py runs on each of our computers, in a folder that holds source.bundle and this folder as `checks`.

  lane FOLDER N QUEUE...   asks the queue for heavy work for one worker and passes lines between it and own_checks.py
  worker FOLDER N          what the queue starts: unpacks the commit, installs its packages and does one part
                           of the checks after the other, in one place in the queue
  clean FOLDER             removes the checkouts

The checks run like on GitHub's machines: with an empty home, a short temporary folder and none of this computer's settings,
so that they neither see nor touch the accounts and data here. When own_checks.py goes away, the lane reads the end of its
input and everything it started ends. Python 3.8 or newer, nothing else."""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOM = 8  # GB on the disk for the checkouts and their packages, with 3 to spare for everybody else
SEEN = 'Nothing changed since the last passing run'
leaving = threading.Event()  # this worker ends


def start(args, **kwargs):
    """Runs a program and ends what it leaves running; its exit code and output."""
    child = subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True, **kwargs)
    output = child.communicate()[0].decode(errors='replace')
    if leaving.is_set():
        time.sleep(60)  # it ends within a moment; a program ended for that has not failed
    end_all()
    return child.returncode, re.sub(r'\x1b\[[0-9;]*m', '', output)


def run(args, **kwargs):
    code, output = start(args, **kwargs)
    if code:
        raise RuntimeError('{} failed (exit {}):\n{}'.format(' '.join(shlex.quote(str(a)) for a in args[:4]), code, output[-2500:]))
    return output


def adopt():
    """What loses its parent below this worker stays below it, so that end_all finds it."""
    ctypes.CDLL(None).prctl(36, 1)  # PR_SET_CHILD_SUBREAPER


def end_all():
    """Ends everything below this worker. The checks start their programs in groups of their own, so a group is not enough."""
    while True:
        parents = {}
        for stat in Path('/proc').glob('[0-9]*/stat'):
            try:
                state, parent = stat.read_text().rsplit(')', 1)[1].split()[:2]
            except (OSError, ValueError):
                continue  # it has just ended
            if state != 'Z':
                parents[int(stat.parent.name)] = int(parent)
        mine = {os.getpid()}
        while True:
            more = {pid for pid, parent in parents.items() if parent in mine} - mine
            if not more:
                break
            mine |= more
        mine.remove(os.getpid())
        if not mine:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:  # those that came to this worker when they lost their parent
                    pass
            except ChildProcessError:
                pass
            return
        for pid in mine:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.1)


def end(process):
    for sign in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sign)
            process.wait(5)
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            pass


def node(folder, version):
    """The Node release that the commit names: one that is here, or a checked download."""
    name = 'node-v{}-linux-x64'.format(version)
    for found in (Path.home() / '.local/opt' / name / 'bin', folder / name / 'bin'):
        if (found / 'npx').exists():
            return found
    base = 'https://nodejs.org/dist/v{}/'.format(version)
    sums = urllib.request.urlopen(base + 'SHASUMS256.txt', timeout=60).read().decode()
    expected = next(line.split()[0] for line in sums.splitlines() if line.split()[-1] == name + '.tar.xz')
    archive = folder / (name + '.tar.xz')
    with urllib.request.urlopen(base + archive.name, timeout=60) as response, archive.open('wb') as out:
        shutil.copyfileobj(response, out)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('Node download checksum mismatch')
    with tarfile.open(str(archive)) as bundle:
        bundle.extractall(str(folder))
    archive.unlink()
    return folder / name / 'bin'


def prepare(folder, number):
    """This worker's own checkout with packages: vitest's cache and the generated files of two workers must not meet. It stays for
    the next run, which then only brings it up to date: a new one takes minutes, and on a busy computer most of the time there is."""
    mine, bundle, took, last = folder / 'lane{}'.format(number), folder / 'source.bundle', {}, [time.time()]

    def step(name):
        took[name], last[0] = round(time.time() - last[0]), time.time()

    def update():
        run(['git', '-C', mine, 'fetch', '--quiet', bundle, 'refs/own-checks'])
        run(['git', '-C', mine, 'checkout', '--quiet', '--force', '--detach', 'FETCH_HEAD'])
        run(['git', '-C', mine, 'clean', '-ffdxq', '-e', 'node_modules'])
        for modules in (mine / 'node_modules', *mine.glob('*/*/node_modules')):  # what earlier checks left there
            for cache in ('.cache', '.vite', '.vite-temp', '.vitest'):
                shutil.rmtree(str(modules / cache), ignore_errors=True)
        step('source')
        package = json.loads((mine / 'package.json').read_text())
        with (folder / 'prepare.lock').open('w') as lock:  # Node and the browser are for all workers
            fcntl.flock(lock, fcntl.LOCK_EX)
            bin = node(folder, package['engines']['node'])
        env = dict(os.environ, PATH='{}:{}'.format(bin, os.environ['PATH']), CI='true')
        found = run([bin / 'npx', '--yes', '--package', package['packageManager'].split('+')[0], '--', 'which', 'pnpm'], cwd=str(mine), env=env)
        pnpm = next(line for line in found.splitlines() if line.endswith('/pnpm'))
        # The packages come from this computer's own store, which the empty home of the checks would hide.
        run([pnpm, 'install', '--frozen-lockfile', '--prefer-offline'], cwd=str(mine), env=env)
        step('packages')
        with (folder / 'prepare.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            run([bin / 'node', 'apps/web/node_modules/playwright/cli.js', 'install', '--only-shell', 'chromium'], cwd=str(mine), env=env)
        step('browser')
        return '{}:{}'.format(bin, os.path.dirname(pnpm)), str(bin)

    (folder / 'home').mkdir(exist_ok=True)
    path = None
    if (mine / '.git').exists():
        try:
            path, bin = update()
        except (RuntimeError, OSError):  # a run that was ended in the middle can leave it in any state
            shutil.rmtree(str(mine), ignore_errors=True)
            step('old checkout')
    if not path:
        free = shutil.disk_usage(str(folder)).free / 2 ** 30
        if free < ROOM:
            raise RuntimeError('only {:.1f} GB free on the disk, and the checks need {}'.format(free, ROOM))
        run(['git', 'init', '--quiet', mine])
        path, bin = update()
    return {'path': path, 'bin': bin, 'browsers': str(Path.home() / '.cache/ms-playwright')}, mine, took


def clean(folder):
    for old in (folder / 'home', *folder.glob('lane*')):
        shutil.rmtree(str(old), ignore_errors=True)


def lane(folder, number, command):
    """Outside the queue: starts the worker through it and joins its socket with this program's input and output."""
    os.chdir(str(folder))  # the name of a socket may have 107 characters, so it is a relative one
    name = 'worker{}'.format(number)
    if os.path.exists(name + '.socket'):
        os.unlink(name + '.socket')
    server, link = socket.socket(socket.AF_UNIX), []
    server.bind(name + '.socket')
    server.listen(1)
    log = open(name + '.log', 'wb')
    # A Windows program that WSL starts needs a folder that Windows knows.
    process = subprocess.Popen(command, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                               cwd='/mnt/c' if command[0].startswith('/mnt/') else None)

    def stop(*_):
        for one in link:
            one.shutdown(socket.SHUT_RDWR)  # the worker reads the end, and only it knows all that it started
            try:
                process.wait(6)
            except subprocess.TimeoutExpired:
                pass
        end(process)
        os._exit(0)

    def forward():
        for line in iter(sys.stdin.buffer.readline, b''):
            while not link:
                time.sleep(0.2)
            link[0].sendall(line)
        stop()

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=forward, daemon=True).start()
    server.settimeout(2)
    while not link and process.poll() is None:
        try:
            link.append(server.accept()[0])
        except socket.timeout:
            pass
    if link:
        link[0].settimeout(None)
        try:
            for line in link[0].makefile('rb'):
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
            process.wait(20)
        except (OSError, subprocess.TimeoutExpired):
            pass
    text = Path(name + '.log').read_text(errors='replace').strip()
    print(json.dumps({'lost': 'exit {}: {}'.format(process.poll(), text[-600:])}), flush=True)
    stop()


def worker(folder, number):
    os.chdir(str(folder))
    link = socket.socket(socket.AF_UNIX)
    link.connect('worker{}.socket'.format(number))
    orders, temporary = queue.Queue(), tempfile.mkdtemp(prefix='t3c', dir='/tmp')

    def say(message):
        link.sendall(json.dumps(message).encode() + b'\n')

    def leave(*_):
        leaving.set()
        end_all()
        shutil.rmtree(temporary, ignore_errors=True)
        os._exit(0)

    adopt()
    signal.signal(signal.SIGTERM, leave)

    def listen():
        try:
            for line in link.makefile('rb'):
                orders.put(json.loads(line))
        except OSError:
            pass
        leave()  # nobody listens any more

    threading.Thread(target=listen, daemon=True).start()
    try:
        ready, source, took = prepare(folder, number)
    except Exception as error:
        say({'lost': 'preparing failed: {}'.format(error)})
        return
    say({'ready': took})
    while True:
        say(part(folder, source, ready, temporary, orders.get()))


class Memory(threading.Thread):
    """The most memory that this worker's programs have held together, without the files that the system keeps in memory."""

    def __init__(self):
        super().__init__(daemon=True)
        self.most, self.done = 0, threading.Event()
        self.stat = Path('/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().split('::')[-1].strip()) / 'memory.stat'

    def run(self):
        while not self.done.wait(1):
            try:
                held = dict(line.split() for line in self.stat.read_text().splitlines())
            except OSError:
                return
            self.most = max(self.most, int(held['anon']) + int(held['shmem']))


def part(folder, source, ready, temporary, order):
    """One job of the checks: upstream's check:changed with the vp beside this file, which runs only this part's calls."""
    results, started = Path(tempfile.mkdtemp(dir=temporary)), time.time()
    cache = source / 'node_modules/.cache/check-changed.json'  # it would call the next part done, because this one passed
    if cache.exists():
        cache.unlink()
    user = os.environ.get('USER', 'runner')
    env = {'HOME': str(folder / 'home'), 'USER': user, 'LOGNAME': user, 'LANG': 'C.UTF-8', 'SHELL': '/bin/bash', 'CI': 'true',
           'TMPDIR': temporary, 'PATH': '{}:{}:/usr/local/bin:/usr/bin:/bin'.format(HERE, ready['path']),
           'PLAYWRIGHT_BROWSERS_PATH': ready['browsers'], 'pnpm_config_strict_peer_dependencies': 'false',
           'CHECK_PART': order['part'], 'CHECK_VP': str(source / 'node_modules/.bin/vp'), 'CHECK_RESULTS': str(results),
           'CHECK_CHANGED_TIMEOUT': str(order['seconds'])}
    if order['part'] == 'knip':
        env['NODE_OPTIONS'] = '--max-old-space-size=4096'  # Node's own limit is 2 GB on these computers, and knip needs more
    env.update(order.get('env', {}))
    cores = sorted(os.sched_getaffinity(0))
    # The type checks take more memory with every core they see: as many as on GitHub's machines, which PARTS is measured on.
    few = random.sample(cores, min(2, len(cores))) if order['part'].startswith('types') else cores
    memory = Memory()
    memory.start()
    code, output = start([ready['bin'] + '/node', 'scripts/check-changed.ts', order['base'], '--compact'], cwd=str(source), env=env,
                         preexec_fn=lambda: os.sched_setaffinity(0, few))
    memory.done.set()
    files = {file.name: file.read_text(errors='replace')[-2000000:] for file in results.iterdir() if file.suffix in ('.json', '.log')}
    shutil.rmtree(str(results), ignore_errors=True)
    return {'part': order['part'], 'code': code or int(SEEN in output), 'seconds': round(time.time() - started), 'files': files,
            'output': output[-3000:],
            'memory': round(memory.most / 2 ** 30, 1)}


if __name__ == '__main__':
    what, folder = sys.argv[1], Path(sys.argv[2])
    if what == 'lane':
        lane(folder, sys.argv[3], sys.argv[4:])
    elif what == 'clean':
        clean(folder)
    else:
        worker(folder, sys.argv[3])
