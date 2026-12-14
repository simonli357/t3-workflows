#!/usr/bin/env python3
"""Build and release the fork on this computer. No live database rollback.

`release switchover` is the one-way V1 -> V2 cutover: it keeps the V1 database untouched next to
the V2 copy and rolls back by restarting the retained custom runtime, never by restoring a file.
"""
import argparse
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
import platform
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import zipfile
import time
import urllib.error
import urllib.request
import uuid
from repack import repack, read_file

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == 'nt'
STARTUP_SETTLE_SECONDS = 30
V2_LINE = 'origin/v2/main'
ORCHESTRATION_PROTOCOL = 2
GIB = 1024 ** 3
PROBE_ERRORS = (OSError, ValueError, http.client.HTTPException)


class Unhealthy(RuntimeError):
    """A failed health check names its cause: unresponsive, wrong version, wrong migration ledger or exited."""
    def __init__(self, cause, detail):
        super().__init__(f'{cause}: {detail}')
        self.cause = cause


def run(args, *, cwd=None, env=None, timeout=300, capture=False):
    print('+ ' + subprocess.list2cmdline([str(a) for a in args]), flush=True)
    result = subprocess.run([str(a) for a in args], cwd=cwd, env=env, timeout=timeout,
                            check=True, stdout=subprocess.PIPE if capture else None,
                            text=True)
    return result.stdout.strip() if capture else None


def read(file):
    return json.loads(Path(file).read_text(encoding='utf-8-sig'))


def save(file, value):
    file = Path(file)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(file.name + '.tmp')
    tmp.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, file)


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(('T3', 'VITE_', 'ELECTRON_'))}


def normal_priority():
    """A scheduled task runs at low CPU, memory and disk priority, and the desktop it launches inherits them:
    Windows then pages the server out and its database reads take minutes. Run this process, and so the build
    and the app, at the priority of a program started from the desktop."""
    import ctypes
    from ctypes import wintypes
    kernel, nt = ctypes.WinDLL('kernel32'), ctypes.WinDLL('ntdll')
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    nt.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
    me = kernel.GetCurrentProcess()
    memory, disk = ctypes.c_ulong(5), ctypes.c_ulong(2)  # MEMORY_PRIORITY_NORMAL, IoPriorityNormal
    kernel.SetPriorityClass(me, 0x20)  # NORMAL_PRIORITY_CLASS
    kernel.SetProcessInformation(me, 0, ctypes.byref(memory), 4)  # ProcessMemoryPriority
    nt.NtSetInformationProcess(me, 33, ctypes.byref(disk), 4)  # ProcessIoPriority


@contextmanager
def database(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        yield db
    finally:
        db.close()


def ledger(path):
    with database(path) as db:
        return [list(r) for r in db.execute('SELECT migration_id,name FROM effect_sql_migrations ORDER BY migration_id')]


def fingerprint(path):
    with database(path) as db:
        schema = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    return {'migrations': ledger(path), 'schema': hashlib.sha256(json.dumps(schema).encode()).hexdigest()}


def pending_migrations(current, wanted):
    expected = dict(wanted)
    if any(expected.get(i) != name for i, name in current):
        raise RuntimeError('Candidate migration ledger is older than or incompatible with the live database')
    current_ids = {i for i, _ in current}
    pending = [row for row in wanted if row[0] not in current_ids]
    if current and any(i <= max(current_ids) for i, _ in pending):
        raise RuntimeError('Candidate inserts a migration behind the applied ledger')
    return pending


def gib(value):
    return int(float(value) * GIB)


def file_bytes(path):
    path = Path(path)
    return path.stat().st_size if path.is_file() else 0


def switchover_disk_plan(db, growth_bytes, build_bytes, copy_factor=0.75):
    """V1 stays in place, V2 copies it, and rollback needs no extra database copy."""
    v1 = file_bytes(db)
    if v1 == 0:
        raise RuntimeError('V1 database is missing: ' + str(db))
    wal = file_bytes(str(db) + '-wal')
    # The importer compacts the copy with VACUUM INTO: 8.6 GB of V1 was 5.8 GiB compacted, so
    # 0.75 is the default bound. The page-level backup fallback can copy the whole file instead.
    copy = int(v1 * copy_factor)
    return {'v1Bytes': v1, 'walBytes': wal, 'v2TotalBytes': copy, 'growthBytes': growth_bytes,
            'buildBytes': build_bytes, 'homeRequiredBytes': v1 + wal + copy + growth_bytes}


def free_bytes(path):
    path = Path(path).resolve()
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def switchover_space(plan, home, job):
    """The database work happens beside the live home; the build happens in the job."""
    target = Path(home) / 'userdata'
    return [{'target': 'home', 'path': str(target), 'freeBytes': free_bytes(target),
             'requiredBytes': plan['homeRequiredBytes'], 'fits': free_bytes(target) >= plan['homeRequiredBytes']},
            {'target': 'job', 'path': str(job), 'freeBytes': free_bytes(job),
             'requiredBytes': plan['buildBytes'], 'fits': free_bytes(job) >= plan['buildBytes']}]


# Identity tables must match exactly. Everything else only has to keep every V1 row: a running V2
# server appends its own messages and worker-job bookkeeping, so equality there proves nothing.
V2_COUNT_QUERIES = (
    ('threads', 'SELECT COUNT(*) FROM projection_threads',
     'SELECT COUNT(*) FROM orchestration_v2_projection_threads', 'exact'),
    ('projects', 'SELECT COUNT(*) FROM projection_projects', 'SELECT COUNT(*) FROM projection_projects', 'exact'),
    ('workers', 'SELECT COUNT(*) FROM custom_workers', 'SELECT COUNT(*) FROM custom_workers', 'exact'),
    ('owners', 'SELECT COUNT(DISTINCT owner_id) FROM custom_workers',
     'SELECT COUNT(DISTINCT owner_id) FROM custom_workers', 'exact'),
    ('messages', "SELECT COUNT(*) FROM projection_thread_messages WHERE role IN ('user', 'assistant')",
     'SELECT COUNT(*) FROM orchestration_v2_projection_messages', 'atLeast'),
)

CUSTOM_TABLES_SQL = ("SELECT name FROM sqlite_master WHERE type = 'table' AND (name LIKE 'custom\\_%' ESCAPE '\\' "
                     "OR name IN ('session_workspaces','worker_recommendations') "
                     "OR name LIKE 'provider\\_allocation\\_%' ESCAPE '\\' "
                     "OR name LIKE 'model\\_selection\\_%' ESCAPE '\\' "
                     "OR name LIKE 'base\\_session\\_%' ESCAPE '\\' "
                     "OR name = 'provider_usage_cap_latches') ORDER BY name")


def scalar(db, sql):
    try:
        return db.execute(sql).fetchone()[0]
    except sqlite3.OperationalError:
        return None


def v2_count_checks(source, destination):
    """Compare V1 rows with what the V2 copy serves, using P1's importer semantics."""
    checks = []
    with database(source) as left, database(destination) as right:
        for name, source_sql, imported_sql, mode in V2_COUNT_QUERIES:
            before, after = scalar(left, source_sql), scalar(right, imported_sql)
            checks.append(count_check(name, before, after, mode))
        for table in [row[0] for row in left.execute(CUSTOM_TABLES_SQL).fetchall()]:
            if any(check['name'] == table for check in checks):
                continue
            quoted = table.replace('"', '""')
            before = scalar(left, f'SELECT COUNT(*) FROM "{quoted}"')
            after = scalar(right, f'SELECT COUNT(*) FROM "{quoted}"')
            checks.append(count_check(table, before, after, 'atLeast'))
    return checks


def count_check(name, before, after, mode='exact'):
    if before is None or after is None:
        matches = False
    elif mode == 'exact':
        matches = before == after
    else:
        matches = after >= before
    return {'name': name, 'source': before, 'imported': after, 'mode': mode,
            'delta': None if before is None or after is None else after - before, 'matches': matches}


def v2_receipt(home):
    receipts = sorted((Path(home) / 'userdata/v2-import-receipts').glob('v1-import-*.json'))
    if not receipts:
        return None, None
    return receipts[-1], read(receipts[-1])


def wait_v2_import(home, source, seconds, alive=lambda: True):
    """Lazy transcript import lags the server start; wait on counts, never on a sleep alone."""
    destination = Path(home) / 'userdata/statev2.sqlite'
    deadline = time.monotonic() + seconds
    last = 'statev2.sqlite was not created'
    while True:
        if not alive():
            raise RuntimeError('V2 server exited before the import drained')
        if destination.exists():
            try:
                checks = v2_count_checks(source, destination)
            except sqlite3.Error as error:
                last = f'{type(error).__name__}: {error}'
            else:
                if all(check['matches'] for check in checks):
                    return checks
                last = ', '.join(
                    f"{check['name']} {check['imported']}/{check['source']}"
                    for check in checks if not check['matches'])
        if time.monotonic() >= deadline:
            raise RuntimeError(f'V2 import did not converge within {seconds:g}s: {last}')
        time.sleep(min(2, max(0, deadline - time.monotonic())))


def prebuilt_runtime(path):
    """Stage a runtime that a separate build job already produced."""
    runtime = Path(path).resolve()
    manifest = runtime / 'package.json'
    if not (runtime / 't3').is_file() and not (runtime / 't3.exe').is_file():
        raise RuntimeError('Prebuilt runtime has no t3 launcher: ' + str(runtime))
    if (runtime / 'client/index.html').is_file() is False:
        raise RuntimeError('Prebuilt runtime has no web client: ' + str(runtime))
    data = read(manifest)
    if not data.get('version') or not data.get('sourceCommit'):
        raise RuntimeError('Prebuilt runtime package.json needs version and sourceCommit')
    return {'version': data['version'], 'commit': data['sourceCommit'], 'node': None,
            'source': None, 'runtime': str(runtime), 'migrations': data.get('migrations', [])}


def vacuum(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise RuntimeError('Snapshot already exists: ' + str(target))
    with database(source) as db:
        db.execute('VACUUM INTO ?', (str(target),))


def check_claim(home, marker=True):
    root = home / 'runtime/t3w-deploy'
    if (root / 'claim.json').exists():
        claim = read(root / 'claim.json')
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', claim['id']):
            raise RuntimeError('Unrecognized deployment claim')
        receipt = read(root / claim['id'] / 'receipt.json')
        cancelled = root / claim['id'] / 'cancelled.json'
        terminal = receipt.get('phase') == 'accepted'
        if cancelled.exists():
            cancellation = read(cancelled)
            terminal = (receipt.get('phase') == 'staged' and cancellation.get('phase') == 'cancelled'
                        and cancellation.get('kind') == 'before-activation'
                        and all(cancellation.get(k) == receipt.get(k) for k in ['id', 'manifestHash', 'targetHash'])
                        and cancellation.get('originalReceiptSha256') == hashlib.sha256((root / claim['id'] / 'receipt.json').read_bytes()).hexdigest())
        if not terminal or receipt.get('id') != claim['id'] or receipt.get('manifestHash') != claim['manifestHash']:
            raise RuntimeError('Another release owns an unfinished deployment: ' + claim['id'])
    if marker and (root / 'release-in-progress.json').exists():
        raise RuntimeError('An interrupted release needs inspection: ' + str(root / 'release-in-progress.json'))


@contextmanager
def host_lock(home, marker=True):
    root = home / 'runtime/t3w-deploy'
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'host.lock').open('a+b') as lock:
        try:
            if WINDOWS:
                import msvcrt
                if lock.tell() == 0:
                    lock.write(b'0'); lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError('Another release holds the host lock') from error
        check_claim(home, marker)
        yield


def node26(option, job, version='26.8.2'):
    wanted = 'v' + version
    candidates = [option] if option else [
        str(Path.home() / f'.local/opt/node-v{version}-linux-x64/bin/node'),
        shutil.which('node')]
    for candidate in candidates:
        if candidate and Path(candidate).exists() and run([candidate, '--version'], capture=True) == wanted:
            return str(Path(candidate).resolve())
    if option:
        raise RuntimeError(f'--node must select Node {version}')
    # Same pinned Node release used by build-exe; install only inside this job.
    name = f'node-v{version}-' + ('win-x64.zip' if WINDOWS else 'linux-x64.tar.xz')
    base = f'https://nodejs.org/dist/{wanted}/'
    with urllib.request.urlopen(base + 'SHASUMS256.txt', timeout=30) as response:
        checksums = response.read().decode()
    expected = next((line.split()[0] for line in checksums.splitlines() if line.split()[-1] == name), None)
    if expected is None:
        raise RuntimeError('Node release has no ' + name)
    archive = job / name
    with urllib.request.urlopen(base + name, timeout=60) as response, archive.open('wb') as out:
        shutil.copyfileobj(response, out)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('Node download checksum mismatch')
    if WINDOWS:
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(job)
        executable = job / f'node-v{version}-win-x64/node.exe'
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(job, filter='data')
        executable = job / f'node-v{version}-linux-x64/bin/node'
    return str(executable)


def required_node(source, override=None):
    """The build-exe step fails closed on the exact Node release the source pins."""
    if override:
        return override
    engine = read(Path(source) / 'package.json').get('engines', {}).get('node', '')
    match = re.fullmatch(r'\^?~?v?(\d+\.\d+\.\d+)', str(engine).strip())
    # build-exe needs Node 25.7+; the custom line still pins 24 for development.
    if not match or tuple(map(int, match.group(1).split('.'))) < (25, 7, 0):
        return '26.8.2'
    return match.group(1)


def pinned_commit(args, repo):
    remote = run(['git', '-C', repo, 'remote', 'get-url', 'origin'], capture=True)
    if not re.search(r'[:/]simonli357/t3code(?:\.git)?$', remote):
        raise RuntimeError('Source origin must be simonli357/t3code')
    branch = V2_LINE if args.line == 'v2' else 'origin/main'
    run(['git', '-C', repo, 'fetch', 'origin', branch.split('/', 1)[1]])
    commit = run(['git', '-C', repo, 'rev-parse', '--verify', args.ref + '^{commit}'], capture=True)
    try:
        run(['git', '-C', repo, 'merge-base', '--is-ancestor', commit, branch])
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'{args.ref} is not on {branch}; refusing to release an unpushed commit') from error
    return commit


def build(args, job):
    env = clean_env()
    env.update({'TMPDIR': str(job / 'tmp'), 'TMP': str(job / 'tmp'), 'TEMP': str(job / 'tmp'),
                'XDG_CACHE_HOME': str(job / 'cache'), 'npm_config_cache': str(job / 'cache/npm'),
                'ELECTRON_CACHE': str(job / 'cache/electron'), 'npm_config_engine_strict': 'false',
                # Unattended runs must not stop at Corepack's interactive pnpm download prompt.
                'COREPACK_ENABLE_DOWNLOAD_PROMPT': '0'})
    (job / 'tmp').mkdir(exist_ok=True)
    repo = Path(args.repo).resolve()
    if not repo.exists():
        repo = job / 'repository'
        run(['git', 'clone', '--no-checkout', 'https://github.com/simonli357/t3code.git', repo], timeout=600)
    commit = pinned_commit(args, repo)
    source = job / 'source'
    run(['git', '-C', repo, 'worktree', 'add', '--detach', source, commit])
    # The single-executable step fails closed on the exact Node release the source pins.
    node = node26(args.node, job, required_node(source, args.node_version))
    env['PATH'] = os.pathsep.join([str(Path(node).parent), str(source / 'node_modules/.bin'), env['PATH']])
    # A release version must identify its source even when main still says custom.52.
    base_version = read(source / 'apps/server/package.json')['version']
    version = base_version + ('.git.' if '+' in base_version else '+git.') + commit[:12]
    for relative in ['apps/server/package.json', 'apps/web/package.json', 'apps/desktop/package.json']:
        file = source / relative
        data = read(file); data['version'] = version; save(file, data)
    shutil.copyfile(source / '.env.example', source / '.env')
    env['APP_VERSION'] = version
    pnpm = shutil.which('pnpm')
    if not pnpm:
        raise RuntimeError('Install the existing pnpm toolchain first')
    # cmd shims need the Windows command processor; paths/arguments are fixed here.
    install = [pnpm, 'install', '--frozen-lockfile', '--config.engine-strict=false']
    if WINDOWS:
        install = ['cmd.exe', '/d', '/c', *install]
    run(install, cwd=source, env=env, timeout=1200)
    run([node, '--run', 'build'], cwd=source / 'apps/web', env=env, timeout=900)
    run([node, 'apps/server/scripts/cli.ts', 'build', '--verbose'], cwd=source, env=env, timeout=600)
    run([node, 'apps/server/scripts/cli.ts', 'build-exe', '--verbose'], cwd=source, env=env, timeout=600)
    # Reuse the installed native sidecars, as in the existing custom-release package.py.
    # A native dependency upgrade needs the normal native packaging path first.
    helper = source / 'scripts/t3w-release-migrate.mjs'
    shutil.copyfile(HERE / 'migrate.mjs', helper)
    manifest = json.loads(run([node, helper, '--manifest'], cwd=source, env=env, capture=True))
    native = json.loads(run([node, helper, '--native'], cwd=source, env=env, capture=True))
    runtime = job / 'runtime'; runtime.mkdir()
    if WINDOWS:
        resources = Path(args.desktop).parent / 'resources'
        for name, expected in native.items():
            installed = json.loads(read_file(resources / 'server.asar', 'node_modules/' + name + '/package.json'))
            if installed['version'] != expected:
                raise RuntimeError('Native dependency changed; prepare native sidecars first: ' + name)
        # The standalone exe is built above; desktop activation uses the repacked bundle.
        shutil.copy2(source / 'apps/server/dist-exe/t3.exe', runtime / 't3.exe')
    else:
        active = read(Path(args.home) / 'runtime/service-state.json')['activeVersion']
        previous = Path(args.home) / 'runtime/versions' / active
        for name in ['node_modules', 'resource-monitor']:
            shutil.copytree(previous / name, runtime / name)
        for name, expected in native.items():
            installed = runtime / 'node_modules' / name / 'package.json'
            if installed.is_file() and read(installed).get('version') == expected:
                continue
            if not args.native_upgrade:
                raise RuntimeError('Native dependency changed; prepare native sidecars first: ' + name)
            # The built source tree resolves the exact closure; the staging copy is disposable.
            replacement = source / 'node_modules' / name
            if not replacement.exists():
                raise RuntimeError('Built native dependency is missing: ' + str(replacement))
            target = runtime / 'node_modules' / name
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(replacement, target, symlinks=False)
        shutil.copy2(source / 'apps/server/dist-exe/t3', runtime / 't3')
    shutil.copytree(source / 'apps/server/dist/client', runtime / 'client')
    save(runtime / 'package.json', {'name': 't3', 'version': version, 'sourceCommit': commit,
                                    'line': args.line, 'protocol': ORCHESTRATION_PROTOCOL if args.line == 'v2' else 1,
                                    'migrations': manifest})
    cli = [node, source / 'apps/server/dist/bin.mjs'] if WINDOWS else [runtime / 't3']
    help_text = run([*cli, 'connect', '--help'], env=clean_env(), capture=True)
    if 'login' not in help_text or 'unavailable' in help_text:
        raise RuntimeError('Build is missing the public T3 Connect configuration')
    result = {'version': version, 'commit': commit, 'node': node, 'source': str(source),
              'runtime': str(runtime), 'migrations': manifest}
    save(job / 'build.json', result)
    return result


def rehearse(built, db, job, limit):
    wanted = built['migrations']
    pending = pending_migrations(ledger(db), wanted)
    if not pending:
        return {'pending': [], 'seconds': 0}
    copy = job / 'migration-rehearsal.sqlite'
    try:
        print('Taking VACUUM INTO snapshot for pending migrations ' + str([i for i, _ in pending]), flush=True)
        vacuum(db, copy)
        started = time.monotonic()
        run([built['node'], Path(built['source']) / 'scripts/t3w-release-migrate.mjs', copy],
            cwd=built['source'], env=clean_env(), timeout=limit)
        elapsed = time.monotonic() - started
        if elapsed > limit or ledger(copy) != wanted:
            raise RuntimeError('Migration rehearsal exceeded the threshold or did not apply the expected ledger')
        return {'pending': pending, 'seconds': round(elapsed, 3)}
    finally:
        for suffix in ['', '-wal', '-shm', '-journal']:
            Path(str(copy) + suffix).unlink(missing_ok=True)


def descriptor(port, timeout=5):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/.well-known/t3/environment', timeout=timeout) as response:
        return json.load(response)


def running_version(args, previous_state):
    if args.isolated:
        return previous_state['activeVersion']
    try:
        return descriptor(args.port)['serverVersion']
    except urllib.error.URLError:
        # A crashed Linux service is when a fix is needed most: trust the launcher's
        # selection, but only while systemd confirms the service is not running.
        if WINDOWS or previous_state is None:
            raise
        state = run(['systemctl', '--user', 'show', 't3code.service', '-p', 'ActiveState', '--value'], capture=True)
        if state not in ('failed', 'inactive'):
            raise
        return previous_state['activeVersion']


def health(port, version, seconds, stall_ms, logs, alive=lambda: True, ready_seconds=900, protocol=None,
           unresponsive_seconds=60):
    """Fail only for a named cause; one slow or timed-out probe is counted, not fatal."""
    def probe():
        started = time.monotonic()
        if not alive():
            raise Unhealthy('exited', 'the server process is not running')
        observed = descriptor(port, stall_ms / 1000)
        if observed.get('serverVersion') != version:
            raise Unhealthy('wrong version', f"server reports {observed.get('serverVersion')}, expected {version}")
        if protocol is not None and (observed.get('orchestrationProtocolVersion') or 1) != protocol:
            raise Unhealthy('wrong version', f"server speaks protocol {observed.get('orchestrationProtocolVersion')}, expected {protocol}")
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=stall_ms / 1000) as response:
            if response.status != 200:
                raise OSError('Web client did not answer')
            response.read(1024)
        elapsed = (time.monotonic() - started) * 1000
        if elapsed >= stall_ms:
            raise TimeoutError('HTTP health probe stalled for ' + str(round(elapsed)) + ' ms')
        return elapsed

    # Command readiness releases the first background sweeps too. Require stable HTTP
    # for one event-loop sampling interval before measuring steady-state health.
    started = time.monotonic()
    reported = started
    stable_since = None
    last = None
    while True:
        try:
            probe()
        except PROBE_ERRORS as error:
            stable_since = None
            last = f'{type(error).__name__}: {error}'
        else:
            now = time.monotonic()
            if stable_since is None:
                stable_since = now
            if now - stable_since >= STARTUP_SETTLE_SECONDS:
                break
            last = f'HTTP responsive for {now - stable_since:g}s; settling startup'
        now = time.monotonic()
        if now - started >= ready_seconds:
            raise Unhealthy('unresponsive', f'server did not become ready within {ready_seconds:g} seconds; last probe: {last}')
        if now - reported >= 30:
            reported = now
            print(f'Waiting for server readiness: {round(now - started)}s; last probe: {last}', flush=True)
        time.sleep(min(1, max(0, ready_seconds - (now - started))))
    ready = round(time.monotonic() - started, 1)
    print(f'Server ready after {ready:g}s; checking health for {seconds:g}s', flush=True)
    for directory in {file.parent for file in logs}:
        for file in directory.glob('*.log'):
            logs[file] = file.stat().st_size
    deadline = time.monotonic() + seconds
    maximum = 0
    failed = 0
    stalls = []
    answered = time.monotonic()
    while True:
        try:
            maximum = max(maximum, probe())
            answered = time.monotonic()
        except PROBE_ERRORS as error:
            # A busy machine misses single probes; only sustained silence is a failure.
            failed += 1
            silent = time.monotonic() - answered
            last = f'{type(error).__name__}: {error}'
            print(f'Health probe failed ({last}); no answer for {silent:.0f}s of {unresponsive_seconds:g}s allowed', flush=True)
            if silent >= unresponsive_seconds:
                raise Unhealthy('unresponsive', f'no successful probe for {unresponsive_seconds:g} seconds; last probe: {last}') from error
            time.sleep(1)
            continue
        for directory in {file.parent for file in logs}:
            for file in directory.glob('*.log'):
                logs.setdefault(file, 0)
        for file, offset in logs.items():
            if not file.exists():
                continue
            with file.open('rb') as stream:
                offset = offset if file.stat().st_size >= offset else 0
                stream.seek(offset)
                data = stream.read()
            # Reported, not fatal: a stall long enough to matter also fails the probes above.
            data = data[:data.rfind(b'\n') + 1]
            logs[file] = offset + len(data)
            for delay in re.findall(r'event loop stalled for ([\d.]+) ms', data.decode(errors='replace')):
                if float(delay) >= stall_ms:
                    stalls.append(float(delay))
                    print('Event loop stalled for ' + delay + ' ms', flush=True)
        if time.monotonic() >= deadline:
            return {'readySeconds': ready, 'seconds': seconds, 'maxProbeMs': round(maximum, 1), 'failedProbes': failed,
                    'eventLoopStalls': len(stalls), 'maxEventLoopStallMs': max(stalls, default=0), 'version': version}
        time.sleep(min(1, max(0, deadline - time.monotonic())))


class Isolated:
    hint = 'rerun the isolated rehearsal'

    def __init__(self, home, job, port):
        self.home, self.job, self.port, self.process = home, job, port, None
        self.log = job / 'server.log'

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill(); self.process.wait(timeout=10)
        self.process = None

    def start(self, runtime):
        with self.log.open('ab') as out:
            self.process = subprocess.Popen([str(runtime / 't3'), 'serve', '--base-dir', str(self.home),
                '--host', '127.0.0.1', '--port', str(self.port), '--no-browser'],
                cwd=self.home, env=clean_env(), stdout=out, stderr=subprocess.STDOUT)

    def launch(self):
        self.start(self.home / 'runtime/versions' / read(self.home / 'runtime/service-state.json')['activeVersion'])

    def alive(self):
        return self.process is not None and self.process.poll() is None

    running = alive


def release_unit(text, runtime):
    """The service unit for `runtime`: the given unit with its launcher moved and, when its
    [Service] section sets no OOM score, the standard one. Its other settings stay."""
    program = str(runtime / 't3')
    launcher = re.search(r'^ExecStart=(.+) __service-launcher$', text, flags=re.M)
    # Going back to the runtime the saved unit names restores that unit as it was.
    if launcher.group(1) in (program, json.dumps(program)):
        return text
    unit = text[:launcher.start()] + 'ExecStart=' + json.dumps(program) + ' __service-launcher' + text[launcher.end():]
    # Agents run at 800 and systemd leaves a user service at 200. 100 is the lowest a user unit
    # can get, so the kernel kills the server last. A unit that sets its own score keeps it.
    start = re.search(r'^\[Service\]\s*$', unit, flags=re.M).end()
    following = re.search(r'^\[', unit[start:], flags=re.M)
    end = start + following.start() if following else len(unit)
    service = unit[start:end]
    if re.search(r'^OOMScoreAdjust=', service, flags=re.M):
        return unit
    # Where the installer writes it, so the result is the standard unit.
    after = re.search(r'^ManagedOOMPreference=.*$', service, flags=re.M) or re.search(r'^ExecStart=.*$', service, flags=re.M)
    at = start + after.end()
    return unit[:at] + '\nOOMScoreAdjust=100' + unit[at:]


class Linux:
    hint = 'systemctl --user start t3code.service'

    def __init__(self, home, job, port):
        self.home, self.port, self.job = home, port, job
        self.link = Path.home() / '.local/bin/t3'
        self.log = home / 'userdata/logs/boot-service.log'

    def inspect(self):
        unit = run(['systemctl', '--user', 'show', 't3code.service', '-p', 'Environment', '-p', 'ExecStart'], capture=True)
        if str(self.home) not in unit:
            raise RuntimeError('t3code.service does not select this T3 home')
        if not self.link.is_symlink():
            raise RuntimeError('Existing t3 launcher must be a symlink')
        self.unit_file = Path(run(['systemctl', '--user', 'show', 't3code.service', '-p', 'FragmentPath', '--value'], capture=True))
        if self.unit_file != Path.home() / '.config/systemd/user/t3code.service':
            raise RuntimeError('Unexpected service unit location')
        self.unit_text = self.unit_file.read_text()
        entries = re.findall(r'^ExecStart=(.+) __service-launcher$', self.unit_text, flags=re.M)
        if len(entries) != 1 or str(self.home / 'runtime/versions') not in entries[0]:
            raise RuntimeError('Unexpected service launcher entrypoint')
        (self.job / 'previous-service-unit.conf').write_text(self.unit_text)
        # Use only the known service and slice. No discovered-process or pattern kill.

    def stop(self):
        run(['systemctl', '--user', 'stop', 't3code.service'], timeout=150)
        if run(['systemctl', '--user', 'show', 't3code.service', '-p', 'MainPID', '--value'], capture=True) != '0':
            raise RuntimeError('Service did not stop')
        run(['systemctl', '--user', 'stop', 'app-t3code-agents.slice'], timeout=150)
        if run(['ss', '-H', '-ltnp', f'sport = :{self.port}'], capture=True):
            raise RuntimeError('Port is still occupied; no processes killed')

    def start(self, runtime):
        unit = release_unit(self.unit_text, runtime)
        temporary_unit = self.unit_file.with_name(self.unit_file.name + '.release-' + uuid.uuid4().hex)
        temporary_unit.write_text(unit)
        temporary_unit.replace(self.unit_file)
        run(['systemctl', '--user', 'daemon-reload'])
        temporary = self.link.with_name('t3.release-' + uuid.uuid4().hex)
        temporary.symlink_to(runtime / 't3')
        temporary.replace(self.link)
        self.launch()

    def launch(self):
        # Starts whatever the unit and service-state.json currently select.
        run(['systemctl', '--user', 'start', 't3code.service'])

    def alive(self):
        return subprocess.run(['systemctl', '--user', 'is-active', '--quiet', 't3code.service']).returncode == 0

    running = alive


class Windows:
    def __init__(self, home, job, port, executable, close_seconds=600):
        self.home, self.job, self.port, self.executable = home, job, port, Path(executable)
        self.resources = self.executable.parent / 'resources'
        self.log = home / 'userdata/logs/server.log'
        self.previous = job / 'previous-desktop'
        self.close_seconds = close_seconds
        self.child = None
        self.closing = False
        self.hint = f'Start-Process "{self.executable}" in the signed-in desktop session'

    def ps(self, action, check=True):
        command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', HERE / 'windows.ps1',
                   '-Action', action, '-Executable', self.executable, '-Port', self.port,
                   '-MainPid', self.child.pid if self.child else 0, '-CloseSeconds', int(self.close_seconds)]
        timeout = self.close_seconds + 60 if action == 'stop' else 150
        if check:
            return run(command, timeout=timeout)
        return subprocess.run([str(a) for a in command], timeout=timeout).returncode

    def inspect(self):
        self.ps('interactive'); self.ps('inspect')

    def prepare(self, built):
        prepared = self.job / 'desktop'; prepared.mkdir()
        self.previous.mkdir()
        for name in ['server.asar', 'app.asar']:
            shutil.copy2(self.resources / name, self.previous / name)
            repack(self.resources / name, prepared / name, built['version'],
                   Path(built['source']) / 'apps/server/dist' if name == 'server.asar' else None)
        return prepared

    def stop(self):
        try:
            self.ps('stop')
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # Closed late is closed. Anything still running is reported, never forced.
            if self.running():
                self.closing = True
                raise
        self.child = None

    def start(self, runtime):
        # Only two existing ASARs change; original native sidecars stay in place.
        for name in ['server.asar', 'app.asar']:
            temporary = self.resources / (name + '.t3w-release-next')
            shutil.copy2(runtime / name, temporary)
            os.replace(temporary, self.resources / name)
        self.launch()

    def launch(self):
        # Starts whichever ASARs are installed.
        self.closing = False
        self.child = subprocess.Popen([str(self.executable)], cwd=self.executable.parent, env=clean_env())

    def alive(self):
        return self.child is None or self.child.poll() is None

    def running(self):
        code = self.ps('running', check=False)
        if code not in (0, 3):
            raise RuntimeError('Could not tell whether the desktop is running')
        return code == 0


def controller_for(args, home, job):
    if args.isolated:
        return Isolated(home, job, args.port)
    if WINDOWS:
        return Windows(home, job, args.port, args.desktop, args.close_seconds)
    return Linux(home, job, args.port)


def installed_version(args, home):
    if WINDOWS and not args.isolated:
        return json.loads(read_file(Path(args.desktop).parent / 'resources/server.asar', 'package.json'))['version']
    return read(home / 'runtime/service-state.json')['activeVersion']


def schema_moved(db, before):
    # Unknown state is forward-only too. Never restore a database snapshot.
    try:
        return fingerprint(db) != before
    except sqlite3.Error:
        return True


def ensure_running(controller, port, seconds):
    """Never leave the server down: launch the installed version once if nothing runs.

    Returns the answering version, '' for a live process that has not answered yet, or None."""
    deadline = time.monotonic() + seconds
    launched = False
    while True:
        # A desktop that was asked to close can still answer for a moment: watch it until the deadline.
        closing = getattr(controller, 'closing', False) and time.monotonic() < deadline
        try:
            if not closing:
                return str(descriptor(port).get('serverVersion'))
        except PROBE_ERRORS:
            pass
        running = False
        try:
            running = controller.running()
            if not running and not launched:
                launched = True
                print('No server is running; starting the installed version', flush=True)
                controller.launch()
                continue
        except Exception as error:
            print(f'Could not start the server: {type(error).__name__}: {error}', flush=True)
        if time.monotonic() >= deadline:
            if closing:
                continue
            return '' if running else None
        time.sleep(1)


def activate(args, built, job, rehearsal):
    home = Path(args.home).resolve()
    db = home / 'userdata/state.sqlite'
    state = home / 'runtime/service-state.json'
    previous_state = read(state) if state.exists() else None
    if previous_state is not None and (previous_state.get('protocol') != 3 or previous_state.get('update')):
        raise RuntimeError('Launcher protocol differs or a launcher update is pending')
    previous_version = running_version(args, previous_state)
    if previous_state is not None and previous_state['activeVersion'] != previous_version:
        raise RuntimeError('Running version differs from launcher selection; finish the existing release first')
    previous = home / 'runtime/versions' / previous_version
    controller = controller_for(args, home, job)
    if not args.isolated:
        controller.inspect()
    staged = target = home / 'runtime/versions' / built['version']
    if target.exists():
        raise RuntimeError('Version already installed; refusing to overwrite: ' + str(target))
    shutil.copytree(built['runtime'], target)
    (target / '.install-complete').write_text(built['version'] + '\n')
    if WINDOWS and not args.isolated:
        target = controller.prepare(built)
        previous = controller.previous
    marker = home / 'runtime/t3w-deploy/release-in-progress.json'
    save(marker, {'job': str(job), 'version': built['version'], 'previousVersion': previous_version})
    logs = {p: p.stat().st_size for p in (home / 'userdata/logs').glob('**/*.log')}
    logs[controller.log] = controller.log.stat().st_size if controller.log.exists() else 0
    before = None
    try:
        if args.isolated:
            controller.start(previous)
            health(args.port, previous_version, 1, args.stall_ms, {}, controller.alive, args.ready_seconds)
        controller.stop()
        # Recheck after shutdown, before any new code has touched the live database.
        closed = fingerprint(db)
        if closed['migrations'] != rehearsal['before']:
            raise RuntimeError('Live migration ledger changed during build/rehearsal')
        before = closed
        if not WINDOWS or args.isolated:
            save(state, {'protocol': 3, 'activeVersion': built['version']})
        controller.start(target)
        result = health(args.port, built['version'], args.health_seconds, args.stall_ms, logs, controller.alive,
                        args.ready_seconds, unresponsive_seconds=args.unresponsive_seconds)
        if ledger(db) != built['migrations']:
            raise Unhealthy('wrong migration ledger', 'the live ledger differs from the release after startup')
        marker.unlink()
        return {'status': 'healthy', 'health': result, 'migration': rehearsal}
    except Exception as error:
        # Whatever happens next, a server is left running. The marker stays unless the old version is confirmed.
        running, down = f"{built['version']} is running but failed the health check", f"{built['version']} is installed"
        cause, settled = str(error), False
        try:
            if before is None:
                # Nothing was switched: drop the staged copy so the same commit can be released again.
                shutil.rmtree(staged, ignore_errors=True)
                running = f'Release aborted before the switch; {previous_version} is running'
                down, settled = f'Release aborted before the switch; {previous_version} is still installed', True
            elif not schema_moved(db, before):
                controller.stop()
                if not schema_moved(db, before):
                    if previous_state is not None:
                        save(state, previous_state)
                    controller.start(previous)
                    running = down = 'Health check failed; rolled back to ' + previous_version
                    health(args.port, previous_version, min(args.health_seconds, 10), args.stall_ms, {}, controller.alive,
                           args.ready_seconds, unresponsive_seconds=args.unresponsive_seconds)
                    # The old version is confirmed: drop the staged copy so the same commit can be released again.
                    shutil.rmtree(staged, ignore_errors=True)
                    settled = True
            if not settled:
                print('Schema only moves forward: no rollback; the installed version stays up.', flush=True)
        except Exception as second:
            cause, settled = f'{cause} (recovery did not finish: {second})', False
        answering = ensure_running(controller, args.port, min(args.ready_seconds, 120))
        if answering is None:
            raise RuntimeError(f'{down}, but the server is NOT running and could not be started. '
                               f'Start it with: {controller.hint}. {cause}') from error
        print('Server left running' + (f', answering as {answering}' if answering else ', not answering yet')
              + f'. If it stops, start it with: {controller.hint}', flush=True)
        if settled:
            marker.unlink()
        raise RuntimeError(f'{running}: {cause}') from error
    finally:
        if args.isolated:
            controller.stop()


def finish_interrupted(args, home, job, marker):
    """A marker left behind a release that is already installed is cleared by a health check, not a rebuild."""
    version = str(read(marker).get('version'))
    package = home / 'runtime/versions' / version / 'package.json'
    db = home / 'userdata/state.sqlite'
    wanted = read(package) if package.is_file() else {}
    installed = installed_version(args, home)
    if (installed != version or ledger(db) != wanted.get('migrations')
            or wanted.get('sourceCommit') != pinned_commit(args, Path(args.repo).resolve())):
        raise RuntimeError(f'An interrupted release of {version} needs inspection ({installed} is installed): {marker}')
    print(f'{version} is already installed with its ledger; checking health instead of rebuilding', flush=True)
    controller = controller_for(args, home, job)
    if not args.isolated and not WINDOWS:
        controller.inspect()
    try:
        if ensure_running(controller, args.port, min(args.ready_seconds, 120)) is None:
            raise RuntimeError(f'{version} is installed, but the server is NOT running and could not be started. '
                               f'Start it with: {controller.hint}')
        try:
            result = health(args.port, version, args.health_seconds, args.stall_ms, {}, controller.alive,
                            args.ready_seconds, unresponsive_seconds=args.unresponsive_seconds)
            if ledger(db) != wanted['migrations']:
                raise Unhealthy('wrong migration ledger', 'the live ledger differs from the release')
        except Unhealthy as error:
            raise RuntimeError(f'{version} is running but failed the health check: {error}') from error
    finally:
        if args.isolated:
            controller.stop()
    marker.unlink()
    print(f'Released {version}: already installed, healthy {args.health_seconds:g}s; cleared {marker.name}', flush=True)
    return {'status': 'healthy', 'health': result}


def switchover_activate(args, built, job, plan):
    """V1 stays; V2 copies it; rollback restarts the retained runtime and never restores a file."""
    home = Path(args.home).resolve()
    db = home / 'userdata/state.sqlite'
    destination = home / 'userdata/statev2.sqlite'
    if destination.exists():
        raise RuntimeError('V2 state already exists at ' + str(destination) +
                           '; it may hold newer data. Inspect it instead of importing over it.')
    state = home / 'runtime/service-state.json'
    previous_state = read(state) if state.exists() else None
    if previous_state is not None and (previous_state.get('protocol') != 3 or previous_state.get('update')):
        raise RuntimeError('Launcher protocol differs or a launcher update is pending')
    if args.isolated and previous_state is None:
        raise RuntimeError('Isolated switchover needs runtime/service-state.json naming the retained version')
    previous_version = running_version(args, previous_state)
    if previous_state is not None and previous_state['activeVersion'] != previous_version:
        raise RuntimeError('Running version differs from launcher selection; finish the existing release first')
    previous = home / 'runtime/versions' / previous_version
    if not previous.is_dir():
        raise RuntimeError('Retained custom runtime is missing: ' + str(previous))
    controller = controller_for(args, home, job)
    if not args.isolated:
        controller.inspect()
    target = home / 'runtime/versions' / built['version']
    if target.exists():
        raise RuntimeError('Version already installed; refusing to overwrite: ' + str(target))
    if WINDOWS and not args.isolated:
        target = controller.prepare(built)
        previous = controller.previous
    else:
        shutil.copytree(built['runtime'], target)
    (target / '.install-complete').write_text(built['version'] + '\n')
    marker = home / 'runtime/t3w-deploy/switchover-in-progress.json'
    save(marker, {'job': str(job), 'version': built['version'], 'previousVersion': previous_version,
                  'statev2': str(destination)})
    logs = {p: p.stat().st_size for p in (home / 'userdata/logs').glob('**/*.log')}
    logs[controller.log] = controller.log.stat().st_size if controller.log.exists() else 0
    before = fingerprint(db)
    try:
        controller.stop()
        # Nothing may touch the V1 file between the stop and the V2 import.
        if fingerprint(db) != before:
            raise RuntimeError('V1 ledger or schema changed while stopping the server')
        if previous_state is not None:
            # The service launcher starts the version named here; rollback restores the previous selection.
            save(state, {'protocol': 3, 'activeVersion': built['version']})
        controller.start(target)
        result = health(args.port, built['version'], args.health_seconds, args.stall_ms, logs,
                        controller.alive, args.ready_seconds, ORCHESTRATION_PROTOCOL)
        receipt_path, receipt = v2_receipt(home)
        if receipt is None:
            raise RuntimeError('V2 started without writing an import receipt')
        expected_ledger = [f'{i}:{name}' for i, name in before['migrations']]
        if receipt['snapshot']['ledger'] != expected_ledger:
            raise RuntimeError('Import receipt ledger differs from the V1 ledger that was stopped')
        if receipt['source']['path'] != str(db):
            raise RuntimeError('Import receipt names a different V1 database: ' + receipt['source']['path'])
        counts = wait_v2_import(home, db, args.import_seconds, controller.alive)
        if fingerprint(db) != before:
            raise RuntimeError('V2 modified the V1 database; refusing to record a healthy switchover')
        # Durable cutover record: rollback needs the retained version and the V1 fingerprint.
        save(home / 'runtime/t3w-deploy/switchover.json',
             {'version': built['version'], 'previousVersion': previous_version, 'v1': before,
              'v1Path': str(db), 'statev2': str(destination), 'receipt': str(receipt_path),
              'switchedAt': time.strftime('%Y-%m-%dT%H:%M:%S%z')})
        marker.unlink()
        return {'status': 'healthy', 'line': 'v2', 'health': result, 'counts': counts,
                'receipt': str(receipt_path), 'statev2': str(destination),
                'rollback': {'version': previous_version, 'runtime': str(previous),
                             'restore': 'restart the retained runtime; V1 is never rewritten',
                             'note': 'V2-only writes stay in statev2.sqlite and do not return to V1'}}
    except Exception as error:
        try:
            controller.stop()
            # V1 is the rollback point and must still be byte-for-byte the file V2 imported from.
            if fingerprint(db) != before:
                raise RuntimeError('V1 ledger or schema changed; do not restore over it. Server is stopped. '
                                   'Inspect statev2.sqlite and the V1 database. ' + str(error)) from error
            if previous_state is not None:
                save(state, previous_state)
            controller.start(previous)
            health(args.port, previous_version, min(args.health_seconds, 10), args.stall_ms, {},
                   controller.alive, args.ready_seconds)
            kept = destination.exists()
            marker.unlink()
            raise RuntimeError('Switchover failed; rolled back to ' + previous_version + ' with an untouched V1 '
                               'database. ' + ('statev2.sqlite is retained for inspection; V2-only writes stay '
                                              'in it and are not restored to V1. ' if kept else '') + str(error)) from error
        finally:
            if args.isolated:
                controller.stop()
    finally:
        if args.isolated:
            controller.stop()


def switchover(args, root):
    home = Path(args.home).resolve()
    db = home / 'userdata/state.sqlite'
    plan = switchover_disk_plan(db, gib(args.disk_growth_gib), gib(args.build_disk_gib), args.disk_copy_factor)
    space = switchover_space(plan, home, root)
    print(json.dumps({'diskPlan': plan, 'space': space}, indent=2), flush=True)
    if not args.skip_disk_check and not all(check['fits'] for check in space):
        short = [f"{check['target']} needs {check['requiredBytes'] / GIB:.1f} GiB, "
                 f"has {check['freeBytes'] / GIB:.1f} GiB" for check in space if not check['fits']]
        raise RuntimeError('Switchover preflight failed; no service was stopped: ' + '; '.join(short))
    job = root / ('switchover-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
    job.mkdir(mode=0o700)
    save(job / 'preflight.json', {'diskPlan': plan, 'space': space})
    print('Switchover work and result: ' + str(job), flush=True)
    with host_lock(home):
        built = prebuilt_runtime(args.prebuilt_runtime) if args.prebuilt_runtime else build(args, job)
        if built.get('line') not in (None, 'v2'):
            raise RuntimeError('Switchover base must be the V2 line, not ' + str(built.get('line')))
        if args.prebuilt_runtime is None:
            built['line'] = 'v2'
        save(job / 'build.json', built)
        try:
            result = switchover_activate(args, built, job, plan)
        except Exception as error:
            save(job / 'result.json', {'status': 'failed', 'error': str(error), 'build': built})
            raise
        save(job / 'result.json', {**result, 'build': built})
        print(f"Switched to {built['version']}; {len(result['counts'])} count checks match. "
              f"Result: {job / 'result.json'}", flush=True)


def switchover_rollback(args, root):
    """Restart the retained custom runtime. V2 writes stay in statev2; no file is restored."""
    home = Path(args.home).resolve()
    record_path = home / 'runtime/t3w-deploy/switchover.json'
    if not record_path.exists():
        raise RuntimeError('No switchover record at ' + str(record_path) + '; refusing to guess a rollback target')
    record = read(record_path)
    db = home / 'userdata/state.sqlite'
    if str(db) != record.get('v1Path'):
        raise RuntimeError('Switchover record names a different V1 database')
    state = home / 'runtime/service-state.json'
    previous_state = read(state) if state.exists() else None
    if previous_state is None or previous_state.get('activeVersion') != record['version']:
        raise RuntimeError('Launcher is not running the switched V2 version; finish or inspect that release first')
    previous = home / 'runtime/versions' / record['previousVersion']
    if not previous.is_dir():
        raise RuntimeError('Retained custom runtime is missing: ' + str(previous))
    controller = controller_for(args, home, root)
    if not args.isolated:
        controller.inspect()
    current = fingerprint(db)
    if current != record['v1']:
        raise RuntimeError('V1 database changed since the switchover; do not restart over it. '
                           'Inspect statev2.sqlite and the V1 file before rolling back.')
    job = root / ('rollback-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
    job.mkdir(mode=0o700)
    controller.stop()
    if fingerprint(db) != record['v1']:
        raise RuntimeError('V1 database changed while stopping V2; server is stopped')
    save(state, {'protocol': 3, 'activeVersion': record['previousVersion']})
    controller.start(previous)
    try:
        result = health(args.port, record['previousVersion'], args.health_seconds, args.stall_ms, {},
                        controller.alive, args.ready_seconds, 1)
    except Exception as error:
        save(job / 'result.json', {'status': 'failed', 'error': str(error), 'record': record})
        raise RuntimeError('Retained runtime did not become healthy: ' + str(error)) from error
    finally:
        if args.isolated:
            controller.stop()
    statev2 = Path(record['statev2'])
    result = {'status': 'rolled-back', 'activeVersion': record['previousVersion'], 'health': result,
              'statev2': str(statev2), 'statev2Present': statev2.exists(),
              'statev2Bytes': file_bytes(statev2),
              'v2WritesRetained': 'V2-only threads, messages and workers remain in statev2.sqlite '
                                  'and are not written back to V1'}
    save(job / 'result.json', result)
    record['rolledBackAt'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    save(record_path, record)
    print(json.dumps(result, indent=2), flush=True)
    return result


def default_repo():
    conventional = Path.home() / 't3code-custom'
    config = Path.home() / '.config/workenv/windows-jobs.json'
    if WINDOWS and config.exists():
        sources = [p['source'] for p in read(config).get('projects', {}).values()
                   if Path(p.get('source', '')).name.lower() == 't3code-custom']
        if len(sources) == 1:
            return sources[0]
    return str(conventional)


def parser():
    p = argparse.ArgumentParser(description='Build fork main, rehearse migrations, activate locally and check health.')
    p.add_argument('mode', nargs='?', choices=['release', 'switchover'], default='release',
                   help='release: custom line; switchover: one-way V1 -> V2 cutover for this host')
    p.add_argument('--ref', default=None, help='Commit to release; defaults to origin/main or origin/v2/main')
    p.add_argument('--line', choices=['custom', 'v2'], default='custom')
    p.add_argument('--repo', default=default_repo())
    p.add_argument('--home', default=str(Path.home() / '.t3'))
    p.add_argument('--job', default=os.environ.get('T3_WORKSPACE_JOB_ROOT'))
    p.add_argument('--node', help='Node 26.8.2 executable')
    p.add_argument('--node-version', help='Override the Node release the source pins')
    p.add_argument('--port', type=int, default=3773)
    p.add_argument('--migration-seconds', type=float, default=60)
    p.add_argument('--import-seconds', type=float, default=1800,
                   help='Budget for the lazy V1 transcript import to reach matching counts')
    p.add_argument('--ready-seconds', type=float, default=900, help='Startup budget including 30 seconds of responsive descriptor and web probes')
    p.add_argument('--health-seconds', type=float, default=120)
    p.add_argument('--stall-ms', type=float, default=2000, help='Per-probe HTTP timeout; slower probes and event-loop stalls are counted')
    p.add_argument('--unresponsive-seconds', type=float, default=60,
                   help='Health fails only after this long without one successful probe')
    p.add_argument('--close-seconds', type=float, default=600,
                   help='Windows: longest wait for the desktop to close by itself; never forced')
    p.add_argument('--disk-growth-gib', type=float, default=2.0,
                   help='WAL and V2 growth kept free beside the live home')
    p.add_argument('--build-disk-gib', type=float, default=3.0,
                   help='Free space the build job needs on its own filesystem')
    p.add_argument('--disk-copy-factor', type=float, default=0.75,
                   help='Share of the V1 file the compacted V2 copy is allowed (VACUUM INTO measured at 0.67)')
    p.add_argument('--skip-disk-check', action='store_true',
                   help='Rehearsal only: proceed in a copied home whose sizes are not live-shaped')
    p.add_argument('--native-upgrade', action='store_true',
                   help='Allow the V2 build to replace changed native sidecars in the staging copy')
    p.add_argument('--prebuilt-runtime',
                   help='Stage an already-built runtime directory instead of building (switchover or --line v2)')
    p.add_argument('--rollback', action='store_true',
                   help='Switchover only: restart the retained custom runtime; V2 writes stay in statev2')
    p.add_argument('--desktop', default=str(Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'Programs/t3code/T3 Code (Alpha).exe'))
    p.add_argument('--dry-run', action='store_true', help='Print real-host steps; no build/install/restart')
    p.add_argument('--isolated', action='store_true', help='Use only an existing copied home under --job; stop owned test process on exit')
    p.add_argument('--runner', action='store_true', help=argparse.SUPPRESS)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if WINDOWS:
        normal_priority()
    args.ref = args.ref or (V2_LINE if args.line == 'v2' else 'origin/main')
    if args.mode == 'switchover' and args.line != 'v2':
        args.line = 'v2'
        args.ref = args.ref if args.ref != 'origin/main' else V2_LINE
    if args.prebuilt_runtime and args.mode != 'switchover' and args.line != 'v2':
        raise RuntimeError('--prebuilt-runtime only applies to switchover and V2 releases')
    if args.rollback and args.mode != 'switchover':
        raise RuntimeError('--rollback only applies to switchover')
    thresholds = [args.migration_seconds, args.ready_seconds, args.health_seconds, args.stall_ms,
                  args.unresponsive_seconds, args.close_seconds]
    if args.mode == 'switchover':
        thresholds.append(args.import_seconds)
    if min(thresholds) <= 0 or not 1024 <= args.port <= 65535:
        raise RuntimeError('Thresholds must be positive; port must be 1024..65535')
    if sys.platform not in ['linux', 'win32'] or platform.machine().lower() not in ['x86_64', 'amd64']:
        raise RuntimeError('This release command supports the existing Linux x64 and Windows x64 installs')
    home = Path(args.home).resolve()
    if args.dry_run:
        if args.mode == 'switchover':
            if args.rollback:
                print(json.dumps({'command': 't3w release switchover --rollback', 'home': str(home),
                    'steps': ['read runtime/t3w-deploy/switchover.json for the retained version and V1 fingerprint',
                              'refuse when the V1 ledger or schema moved or the launcher is not on V2',
                              'stop only the known service/processes; never restore or delete a database',
                              'select the retained custom runtime, start it and require protocol 1 plus HTTP health',
                              'record that V2-only writes stay in statev2.sqlite and are not returned to V1']}, indent=2))
                check_claim(home)
                return
            print(json.dumps({'command': 't3w release switchover', 'ref': args.ref, 'home': str(home),
                'steps': ['measure V1 file + WAL + the V2 copy + growth, and the build job on its own filesystem',
                          'refuse when either filesystem is short; stop nothing until the build exists',
                          'build v2/main (or stage --prebuilt-runtime) and pin its commit',
                          'lock runtime/t3w-deploy/host.lock; refuse unfinished deployment claims',
                          'record V1 ledger and schema; stop t3code.service then app-t3code-agents.slice',
                          'refuse if the V1 ledger or schema moved while stopping',
                          'start V2; V2 writes statev2.sqlite and an import receipt beside the untouched V1 file',
                          f'check protocol {ORCHESTRATION_PROTOCOL}, exact version, HTTP and web client; wait up to {args.import_seconds:g}s for counts',
                          'compare threads, messages, projects, workers, owners and custom tables with V1',
                          'on failure: stop V2, prove V1 is unchanged, restart the retained custom runtime',
                          'never restore over V1 or delete statev2: post-cutover V2 writes stay there'],
                'windows': 'In signed-in desktop PowerShell: node "$HOME\\t3-workflows\\bin\\t3w.mjs" release switchover'}, indent=2))
            check_claim(home)
            return
        staged = prebuilt_runtime(args.prebuilt_runtime) if args.prebuilt_runtime else None
        print(json.dumps({'command': 't3w release', 'ref': args.ref, 'home': str(home),
            'steps': [f"stage the checked runtime {staged['runtime']} ({staged['version']}, {staged['commit'][:12]})"
                      if staged else 'fetch fork main; pin commit; build web/server/build-exe with Node 26.8.2',
                      f'VACUUM INTO job copy if migrations pending; refuse failure or >{args.migration_seconds}s; delete copy',
                      'lock runtime/t3w-deploy/host.lock; refuse unfinished deployment claims',
                      'stage a new version; stop t3code.service then app-t3code-agents.slice; switch; start' if not WINDOWS else 'interactive desktop: captured PID close; swap repacked server.asar/app.asar; start',
                      f'wait up to {args.ready_seconds:g}s for readiness; then check HTTP and exact version for {args.health_seconds}s; '
                      f'fail only on {args.unresponsive_seconds:g}s without an answer, a wrong version or a wrong ledger',
                      'on failure: roll back only if ledger AND schema unchanged; otherwise keep the new version running and exit non-zero',
                      'an already installed release with a leftover marker: check health and clear the marker, no rebuild'],
            'windows': 'In signed-in desktop PowerShell: node "$HOME\\t3-workflows\\bin\\t3w.mjs" release --ref origin/main'}, indent=2))
        check_claim(home)
        return
    if not args.job:
        command = ['workenv.cmd' if WINDOWS else 'workenv', 'job', '--session', str(uuid.uuid4()), '--cwd', args.repo, '--format', 'json',
                   '--name', 'T3 release build', '--summary', 'Temporary job that builds, stages and checks one T3 release.',
                   '--description', 'Created by t3-workflows release.py to build the custom T3 fork, stage the new version and verify its health; '
                   'nothing in it is needed once the release is deployed or has been rolled back.', '--issue', 'none']
        if WINDOWS:
            command = ['cmd.exe', '/d', '/c', *command]
        provisioned = json.loads(run(command, capture=True, timeout=120))
        args.job = provisioned['root']
        os.environ.update(provisioned['environment'])
    root = Path(args.job).resolve()
    if not root.is_dir():
        raise RuntimeError('--job must be an existing workenv job')
    if args.isolated:
        if home == Path.home() / '.t3' or root not in home.parents:
            raise RuntimeError('--isolated requires a copied T3 home inside --job')
        if any(home not in (home / name).resolve().parents for name in ['userdata/state.sqlite', 'runtime/versions']):
            raise RuntimeError('Isolated state/runtime paths must not link outside the copied home')
        if args.port == 3773:
            raise RuntimeError('Use a separate port for --isolated')
    elif not WINDOWS and not args.runner:
        # Survives stopping the agent slice when invoked from a T3 session.
        unit = 't3w-release-' + uuid.uuid4().hex[:12]
        log = root / 'outputs' / (unit + '.log')
        log.parent.mkdir(exist_ok=True)
        print('Release log: ' + str(log), flush=True)
        run(['systemd-run', '--user', '--wait', '--collect', '--unit=' + unit,
             '--property=Type=exec', '--property=StandardOutput=append:' + str(log),
             '--property=StandardError=append:' + str(log), '--setenv=PATH=' + os.environ['PATH'],
             sys.executable, HERE / 'release.py', *sys.argv[1:], '--job', str(root), '--runner'], timeout=7200)
        return
    if WINDOWS and not args.isolated:
        run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', HERE / 'windows.ps1', '-Action', 'interactive'])
    if args.mode == 'switchover':
        if args.rollback:
            if args.isolated and args.port == 3773:
                raise RuntimeError('Use a separate port for --isolated')
            os.makedirs(home / 'runtime/t3w-deploy', exist_ok=True)
            return switchover_rollback(args, root)
        return switchover(args, root)
    marker = home / 'runtime/t3w-deploy/release-in-progress.json'
    with host_lock(home, marker=False):
        if marker.exists():
            return finish_interrupted(args, home, root, marker)
        job = root / ('release-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
        job.mkdir(mode=0o700)
        print('Release work and result: ' + str(job), flush=True)
        before = ledger(home / 'userdata/state.sqlite')
        built = prebuilt_runtime(args.prebuilt_runtime) if args.prebuilt_runtime else build(args, job)
        rehearsal = rehearse(built, home / 'userdata/state.sqlite', job, args.migration_seconds)
        rehearsal['before'] = before
        save(job / 'rehearsal.json', rehearsal)
        try:
            result = activate(args, built, job, rehearsal)
        except Exception as error:
            save(job / 'result.json', {'status': 'failed', 'error': str(error), 'build': built})
            raise
        save(job / 'result.json', {**result, 'build': built})
        observed = result['health']
        print(f"Released {built['version']}; migrations {rehearsal['seconds']}s; healthy {args.health_seconds}s "
              f"(failed probes: {observed['failedProbes']}, event-loop stalls: {observed['eventLoopStalls']}). Result: {job / 'result.json'}", flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Release refused/failed: ' + str(error), file=sys.stderr, flush=True)
        sys.exit(1)
