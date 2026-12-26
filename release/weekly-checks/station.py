#!/usr/bin/env python3
"""What own_checks.py runs on each of our computers, in a folder that holds source.bundle and this folder as `checks`.

  lane FOLDER N QUEUE...   asks the queue for heavy work for one worker and passes lines between it and own_checks.py
  worker FOLDER N          what the queue starts: the first one here unpacks the commit and installs its packages, then each
                           does one part of the checks after the other, in one place in the queue
  clean FOLDER             removes the checkouts

The checks run like on GitHub's machines: with an empty home, a short temporary folder and none of this computer's settings,
so that they neither see nor touch the accounts and data here. When own_checks.py goes away, the lane reads the end of its
input and everything it started ends. Python 3.8 or newer, nothing else."""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import resource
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
running = []  # the program that the worker has started, for the end


def start(args, **kwargs):
    """Runs a program with everything it starts in a group of its own; its exit code and output."""
    child = subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True, **kwargs)
    running.append(child)
    output = child.communicate()[0].decode(errors='replace')
    end(child)  # what it left running
    running.remove(child)
    return child.returncode, re.sub(r'\x1b\[[0-9;]*m', '', output)


def run(args, **kwargs):
    code, output = start(args, **kwargs)
    if code:
        raise RuntimeError('{} failed (exit {}):\n{}'.format(' '.join(shlex.quote(str(a)) for a in args[:4]), code, output[-2500:]))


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


def link(one, other):
    """A second name for a file. One in the package store can already have as many names as the disk allows; that is copied."""
    try:
        os.link(one, other)
    except OSError as error:
        if error.errno != errno.EMLINK:
            raise
        shutil.copy2(one, other)


def prepare(folder, number):
    """A checkout with packages for this worker. The first worker makes `base`; each then has the same files under names of its
    own, because vitest's cache and the generated files of two workers must not meet."""
    commit, base, mine, took = (HERE / 'commit').read_text(), folder / 'base', folder / 'lane{}'.format(number), {}
    ready, last = folder / 'ready.json', [time.time()]

    def step(name):
        took[name], last[0] = round(time.time() - last[0]), time.time()

    with (folder / 'prepare.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        step('waiting')
        if not ready.exists() or json.loads(ready.read_text())['commit'] != commit:
            clean(folder)
            free = shutil.disk_usage(str(folder)).free / 2 ** 30
            if free < ROOM:
                raise RuntimeError('only {:.1f} GB free on the disk, and the checks need {}'.format(free, ROOM))
            run(['git', 'init', '--quiet', base])
            run(['git', '-C', base, 'fetch', '--quiet', folder / 'source.bundle', 'refs/own-checks'])
            run(['git', '-C', base, 'checkout', '--quiet', 'FETCH_HEAD'])
            step('source')
            package = json.loads((base / 'package.json').read_text())
            bin = node(folder, package['engines']['node'])
            env = dict(os.environ, PATH='{}:{}'.format(bin, os.environ['PATH']), CI='true')
            # The packages come from this computer's own store, which the empty home of the checks would hide.
            run([bin / 'npx', '--yes', package['packageManager'].split('+')[0], 'install', '--frozen-lockfile', '--prefer-offline'],
                cwd=str(base), env=env)
            step('packages')
            run([bin / 'node', 'apps/web/node_modules/playwright/cli.js', 'install', '--only-shell', 'chromium'], cwd=str(base), env=env)
            step('browser')
            (folder / 'home').mkdir(exist_ok=True)
            ready.write_text(json.dumps({'commit': commit, 'bin': str(bin), 'browsers': str(Path.home() / '.cache/ms-playwright')}))
    if not (mine / 'copied').exists():
        shutil.rmtree(str(mine), ignore_errors=True)
        mine.mkdir()
        shutil.copytree(str(base), str(mine / 'source'), symlinks=True, copy_function=link)
        run(['git', '-C', mine / 'source', 'checkout-index', '--all', '--force', '--quiet'])
        (mine / 'copied').touch()
    step('copy')
    return json.loads(ready.read_text()), mine / 'source', took


def clean(folder):
    (folder / 'ready.json').unlink() if (folder / 'ready.json').exists() else None
    for old in (folder / 'base', folder / 'home', *folder.glob('lane*')):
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
            one.shutdown(socket.SHUT_RDWR)  # the worker reads the end; a step in WSL is not in the queue's own group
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

    def listen():
        try:
            for line in link.makefile('rb'):
                orders.put(json.loads(line))
        except OSError:
            pass
        for child in list(running):  # nobody listens any more
            end(child)
        shutil.rmtree(temporary, ignore_errors=True)
        os._exit(0)

    threading.Thread(target=listen, daemon=True).start()
    try:
        ready, source, took = prepare(folder, number)
    except Exception as error:
        say({'lost': 'preparing failed: {}'.format(error)})
        return
    say({'ready': took})
    while True:
        say(part(folder, source, ready, temporary, orders.get()))


def part(folder, source, ready, temporary, order):
    """One job of the checks: upstream's check:changed with the vp beside this file, which runs only this part's calls."""
    results, started = Path(tempfile.mkdtemp(dir=temporary)), time.time()
    cache = source / 'node_modules/.cache/check-changed.json'  # it would call the next part done, because this one passed
    if cache.exists():
        cache.unlink()
    user = os.environ.get('USER', 'runner')
    env = {'HOME': str(folder / 'home'), 'USER': user, 'LOGNAME': user, 'LANG': 'C.UTF-8', 'SHELL': '/bin/bash', 'CI': 'true',
           'TMPDIR': temporary, 'PATH': '{}:{}:/usr/local/bin:/usr/bin:/bin'.format(HERE, ready['bin']),
           'PLAYWRIGHT_BROWSERS_PATH': ready['browsers'], 'pnpm_config_strict_peer_dependencies': 'false',
           'CHECK_PART': order['part'], 'CHECK_VP': str(source / 'node_modules/.bin/vp'), 'CHECK_RESULTS': str(results),
           'CHECK_CHANGED_TIMEOUT': str(order['seconds'])}
    env.update(order.get('env', {}))
    code, output = start([ready['bin'] + '/node', 'scripts/check-changed.ts', order['base'], '--compact'], cwd=str(source), env=env)
    files = {file.name: file.read_text(errors='replace')[-2000000:] for file in results.iterdir() if file.suffix in ('.json', '.log')}
    shutil.rmtree(str(results), ignore_errors=True)
    return {'part': order['part'], 'code': code or int(SEEN in output), 'seconds': round(time.time() - started), 'files': files,
            'output': output[-3000:],
            # The most that one program has held so far, in GB: a guide for the memory a part needs.
            'largest': round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 2 ** 20, 1)}


if __name__ == '__main__':
    what, folder = sys.argv[1], Path(sys.argv[2])
    if what == 'lane':
        lane(folder, sys.argv[3], sys.argv[4:])
    elif what == 'clean':
        clean(folder)
    else:
        worker(folder, sys.argv[3])
