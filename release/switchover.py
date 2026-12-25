#!/usr/bin/env python3
"""Move this computer from the fork (T3 V1) to the patched upstream build (T3 V2), and back.

  t3w release switchover --job JOB --runtime DIR [--desktop-build DIR] --kit DIR
  t3w release switchover --job JOB --rollback

On a computer without T3 it installs the build; `t3w release setup` runs it there.

The fork's state.sqlite is only ever read: upstream works on a copy of it, statev2.sqlite. Going back
restarts the fork's runtime, which stays on disk, on its own database.

The kit is a private folder: `prepare-v2.sql` prepares the copy (see carry_over), and `kit.py PHASE`
does what is specific to this installation. PHASE is before-start (the server is stopped and the V2
copy does not exist yet), after-start (the new server answers) or rollback.

--rehearsal does the same on a copy of this computer's home inside JOB, with its own service or
desktop, port and browser profile. --prepare stops after starting the fork on that copy, so there is
something to switch. The live home is only read, through VACUUM INTO.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import release
from release import (GIB, WINDOWS, carry_over, clean_env, database, descriptor, fingerprint, free_bytes,
                     health, host_lock, prebuilt_runtime, read, run, save, vacuum)

LIVE = Path.home() / '.t3'
UNITS = Path.home() / '.config/systemd/user'
REHEARSAL_UNIT = 't3code-rehearsal.service'
# Small files the new server may rewrite. The fork gets these copies back.
KEPT = ['settings.json', 'client-settings.json', 'desktop-settings.json', 'connection-catalog.json', 'keybindings.json',
        'keybindings-migrations', 'environment-id', 'secrets']
# A rehearsal must not act as the live server: no T3 Connect tunnel, no links to the live computers.
NOT_REHEARSED = ('cloud-', 'peer-')
# Databases are snapshotted; the rest is history or a cache the server rebuilds.
NOT_COPIED = ['*.sqlite', '*.sqlite-*', 'logs', 'session-moves', 'browser-*', 'usage-scan-cache*',
              'server-runtime.json', 'v2-import-receipts', '.v2-import-*']


def live_bytes(db):
    with database(db) as source:
        pages, unused, size = (source.execute('PRAGMA ' + name).fetchone()[0]
                               for name in ('page_count', 'freelist_count', 'page_size'))
    return (pages - unused) * size


def kit(record, phase):
    script = Path(record['kit']) / 'kit.py'
    if script.exists():
        run([sys.executable, '-B', script, phase, '--home', record['home'], '--port', record['port'],
             '--job', record['job'], '--version', record['version'],
             *(['--rehearsal'] if record['rehearsal'] else [])], timeout=1800)


class FirstService(release.Linux):
    """No T3 service here yet: the build's own installer makes it and the t3 command."""
    unit_text = None

    def t3(self, *command):
        run([self.runtime / 't3', *command], env=clean_env())

    def inspect(self):
        self.runtime = self.home / 'runtime/versions' / read(self.home / 'runtime/service-state.json')['activeVersion']

    def start(self, runtime):
        self.runtime = runtime
        self.t3('install')
        self.t3('service', 'install', '--base-dir', self.home)

    def stop(self):
        if (UNITS / self.unit).exists():
            self.t3('service', 'uninstall', '--base-dir', self.home)


class FirstDesktop(release.Windows):
    """No T3 app here yet: the unpacked build becomes the installed folder, with shortcuts."""
    previous = None

    def prepare(self, built, desktop=None):
        self.prepared = self.home / 'runtime' / ('desktop-' + built['version'])
        if not self.prepared.exists():
            shutil.copytree(desktop, self.prepared)
        self.executable = self.executable.with_name(next(self.prepared.glob('T3 Code*.exe')).name)
        return self.prepared

    def start(self, build):
        self.executable.parent.parent.mkdir(parents=True, exist_ok=True)
        if self.executable.parent.exists():  # what an uninstaller left behind
            self.executable.parent.rename(self.home / 'runtime' / time.strftime('desktop-leftover-%Y%m%d-%H%M%S'))
        build.rename(self.executable.parent)
        self.ps('shortcuts')
        self.launch()

    def stop(self):
        super().stop()
        if self.executable.exists():
            self.ps('no-shortcuts')
            self.executable.parent.rename(self.home / 'runtime' / time.strftime('desktop-removed-%Y%m%d-%H%M%S'))


def controller(args, home, job, first=False):
    if first:
        return FirstDesktop(home, job, args.port, args.desktop, args.close_seconds) if WINDOWS else FirstService(home, job, args.port)
    if WINDOWS:
        it = release.Windows(home, job, args.port, args.desktop, args.close_seconds)
        if args.rehearsal:
            # Its own browser profile: Electron allows one app per profile.
            it.env = {'T3CODE_HOME': str(home), 'T3CODE_PORT': str(args.port), 'APPDATA': str(job / 'appdata'),
                      'T3_WORKFLOWS_CONFIG': str(job / 'workflows/config.json')}
        return it
    it = release.Linux(home, job, args.port)
    if args.rehearsal:
        it.unit, it.link, it.slices = REHEARSAL_UNIT, home / 'bin/t3', [release.agent_slice(home)]
    return it


def prepare(args, home, job):
    """The rehearsal's starting point: the fork running on a copy of this computer's home."""
    if home.exists():
        raise RuntimeError('The rehearsal home already exists: ' + str(home))
    need = live_bytes(LIVE / 'userdata/state.sqlite')
    if free_bytes(job) < 3 * need + 10 * GIB:
        raise RuntimeError(f'The rehearsal needs {(3 * need) / GIB + 10:.0f} GiB free in the job')
    # On Windows 0700 would shut the app out of files a command over ssh writes; the profile is private already.
    (home / 'userdata/logs').mkdir(parents=True, mode=0o777 if WINDOWS else 0o700)
    try:
        shutil.copytree(LIVE / 'userdata', home / 'userdata', dirs_exist_ok=True, symlinks=True,
                        ignore=shutil.ignore_patterns(*NOT_COPIED))
    except shutil.Error as error:
        # Links that lead nowhere and files the live server just removed.
        if lost := [item for item in error.args[0] if Path(item[0]).exists()]:
            raise RuntimeError(f'Could not copy {lost}') from error
    for secret in (home / 'userdata/secrets').iterdir():
        if secret.name.startswith(NOT_REHEARSED):
            secret.unlink()
    started = time.monotonic()
    vacuum(LIVE / 'userdata/state.sqlite', home / 'userdata/state.sqlite')
    print(f'Snapshot of the live database: {time.monotonic() - started:.0f}s', flush=True)
    if WINDOWS:
        shutil.copytree(Path(args.live_desktop).parent, Path(args.desktop).parent)
        roaming = Path(os.environ['APPDATA']) / 't3code'
        # The app's saved connections and their key; its browser caches stay behind.
        shutil.copytree(roaming, job / 'appdata/t3code', ignore_dangling_symlinks=True, ignore=shutil.ignore_patterns(
            '*Cache*', 'lockfile', 'Singleton*', 'Crashpad', 'logs', 'Partitions', 'Network', 'Service Worker'))
        version = release.installed_version(args, home)
    else:
        state = read(LIVE / 'runtime/service-state.json')
        version = state['activeVersion']
        save(home / 'runtime/service-state.json', {'protocol': 3, 'activeVersion': version})
        shutil.copytree(LIVE / 'runtime/versions' / version, home / 'runtime/versions' / version)
        # The live unit and its drop-ins, pointed at this home and port.
        def own(text):
            return (text.replace(str(LIVE), str(home)).replace('t3code.service', REHEARSAL_UNIT)
                    .replace('3773', str(args.port)))
        unit = own((UNITS / 't3code.service').read_text())
        if 'T3CODE_PORT=' not in unit:
            unit = unit.replace('[Service]\n', f'[Service]\nEnvironment=T3CODE_PORT={args.port}\n', 1)
        (UNITS / REHEARSAL_UNIT).write_text(unit)
        for drop_in in (UNITS / 't3code.service.d').glob('*.conf'):
            target = UNITS / (REHEARSAL_UNIT + '.d') / drop_in.name
            target.parent.mkdir(exist_ok=True)
            target.write_text(own(drop_in.read_text()))
        (home / 'bin').mkdir()
        (home / 'bin/t3').symlink_to(home / 'runtime/versions' / version / 't3')
        run(['systemctl', '--user', 'daemon-reload'])
    it = controller(args, home, job)
    it.launch()
    result = health(args.port, version, 5, args.stall_ms, {}, it.alive, args.ready_seconds)
    print(json.dumps({'status': 'prepared', 'home': str(home), 'port': args.port, 'version': version,
                      'health': result}, indent=2), flush=True)


def set_aside(home, stamp):
    """Upstream skips its import whenever statev2.sqlite exists, and would serve that old data."""
    moved = []
    for file in sorted((home / 'userdata').glob('statev2.sqlite*')):
        target = file.with_name(file.name.replace('statev2.sqlite', f'statev2.before-{stamp}.sqlite'))
        file.rename(target)
        moved.append(str(target))
    return moved


def keep_files(home, kept):
    kept.mkdir(parents=True, mode=0o700)
    for name in KEPT:
        source = home / 'userdata' / name
        if source.is_dir():
            shutil.copytree(source, kept / name)
        elif source.exists():
            shutil.copy2(source, kept / name)


def restore_files(home, kept):
    for name in KEPT:
        target = home / 'userdata' / name
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
        if (kept / name).is_dir():
            shutil.copytree(kept / name, target)
        elif (kept / name).exists():
            shutil.copy2(kept / name, target)


def unit_environment(unit):
    return run(['systemctl', '--user', 'show', unit, '-p', 'Environment'], capture=True)


def keep_local(home, unit):
    """Upstream opens a service that names no host to the local network, which also renames its login
    cookie and signs every browser out. Say what the fork did without being told: this computer only."""
    environment = unit_environment(unit)
    file = home / 'service.env'
    text = file.read_text() if file.exists() else ''
    if 'T3CODE_HOST=' not in environment and 'T3CODE_LAN=' not in text and 'T3CODE_HOST=' not in text:
        file.write_text(text + 'T3CODE_LAN=false\n')


def protect(home, version, yes):
    """Upstream deletes unused runtime folders that carry this file. Without it a folder is not its own."""
    marker = home / 'runtime/versions' / version / '.install-complete'
    hidden = marker.with_name('.install-complete.kept')
    source, target = (marker, hidden) if yes else (hidden, marker)
    if source.exists():
        os.replace(source, target)


def first_start(runtime, home, port, version, args, log):
    """The desktop gives up on its server while a first start imports, so that start runs without it."""
    with log.open('ab') as out:
        server = subprocess.Popen([str(runtime / 't3.exe'), 'serve', '--base-dir', str(home), '--host', '127.0.0.1',
                                   '--port', str(port), '--no-browser'], env=clean_env(), stdout=out, stderr=out)
    try:
        while True:
            try:
                if descriptor(port).get('serverVersion') == version:
                    return
            except release.PROBE_ERRORS:
                pass
            if server.poll() is not None:
                raise RuntimeError('The first start failed; see ' + str(log))
            time.sleep(1)
    finally:
        server.terminate()
        server.wait(timeout=60)


def imported(home):
    with database(home / 'userdata/statev2.sqlite') as db:
        return db.execute('SELECT COUNT(*), SUM(transcript_imported_at IS NULL), SUM(last_error IS NOT NULL)'
                          ' FROM orchestration_v2_legacy_imports').fetchone()


def wait_import(home, seconds, alive):
    deadline = time.monotonic() + seconds
    while True:
        threads, pending, failed = imported(home)
        if not pending or time.monotonic() > deadline or not alive():
            return {'threads': threads, 'pending': pending or 0, 'failed': failed or 0}
        time.sleep(5)


def on_v1(home, installed):
    """Whether the chats in use are the old state.sqlite. A computer on V1 can have a leftover statev2.sqlite."""
    old, new = home / 'userdata/state.sqlite', home / 'userdata/statev2.sqlite'
    if not old.exists() or not new.exists():
        return old.exists()
    if installed:
        return not re.match(r'0\.[1-9]|[1-9]', installed)  # V2 came with 0.1
    changed = lambda db: max(file.stat().st_mtime for file in db.parent.glob(db.name + '*'))
    return changed(old) > changed(new)


def answering(port):
    try:
        return descriptor(port).get('serverVersion')
    except release.PROBE_ERRORS:
        return None


def go_back(it, record, args):
    """Start the fork again on its untouched database."""
    home = Path(record['home'])
    db = home / 'userdata/state.sqlite'
    started = time.monotonic()
    try:
        kit(record, 'rollback')
    except subprocess.SubprocessError as error:
        print(f'The kit did not undo its part: {error}', flush=True)
    it.stop()
    if fingerprint(db) != record['v1']:
        raise RuntimeError('The fork\'s database changed since the switch; the server is stopped. Inspect ' + str(db))
    restore_files(home, Path(record['kept']))
    # What was written since the switch stays in this file; the next switch imports afresh.
    kept = set_aside(home, 'rollback-' + time.strftime('%Y%m%d-%H%M%S'))
    if record['previousVersion'] is None:  # it was not installed, so only its user knows how to start it
        return {'newDataKeptIn': kept}
    protect(home, record['previousVersion'], False)
    if WINDOWS:
        previous = Path(record['previousDesktop'])
        if previous.exists():
            # Named after what is installed now: a later release already set the switched version aside.
            it.prepared = home / 'runtime' / ('desktop-' + release.installed_version(args, home))
            it.start(previous)
        else:  # the switch failed before the desktop folders changed places
            it.launch()
    else:
        save(home / 'runtime/service-state.json', record['previousState'])
        it.unit_text = record['previousUnit']
        it.start(home / 'runtime/versions' / record['previousVersion'])
    result = health(args.port, record['previousVersion'], args.health_seconds, args.stall_ms, {}, it.alive,
                    args.ready_seconds)
    return {'downSeconds': round(time.monotonic() - started - args.health_seconds - release.STARTUP_SETTLE_SECONDS, 1),
            'health': result, 'newDataKeptIn': kept}


def switch(args, home, job):
    built = prebuilt_runtime(args.runtime)
    version = built['version']
    db = home / 'userdata/state.sqlite'
    root = home / 'runtime/t3w-deploy'
    record_file = root / 'switchover.json'
    if record_file.exists() and not read(record_file).get('rolledBackAt') and 'kept' in read(record_file):
        raise RuntimeError('This computer is already switched: ' + str(record_file))
    if WINDOWS and not args.desktop_build:
        raise RuntimeError('--desktop-build must name the unpacked desktop app of the same build')
    previous = release.installed_version(args, home)
    old = on_v1(home, previous)
    if previous and not old:
        raise RuntimeError(f'{previous} already uses the new database; update it with t3w release --line v2')
    need = live_bytes(db) if old else 0
    if free_bytes(home) < need + args.growth_gib * GIB:
        raise RuntimeError(f'The V2 copy needs {need / GIB + args.growth_gib:.1f} GiB beside {db}; '
                           f'{free_bytes(home) / GIB:.1f} GiB is free. No server was stopped.')
    it = controller(args, home, job, first=previous is None)
    running = answering(args.port)  # None: it may be closed
    if running not in (None, previous):
        raise RuntimeError(f'T3 {running} is running, but {previous or "no T3"} is installed; close it first')
    if previous and (running or not WINDOWS):
        it.inspect()
    previous_state = None if WINDOWS or not previous else read(home / 'runtime/service-state.json')
    # Everything that can be done while the old server still works, is.
    target = home / 'runtime/versions' / version
    if not target.exists():
        shutil.copytree(built['runtime'], target)
        (target / '.install-complete').write_text(version + '\n')
    if WINDOWS:
        target = it.prepare(built, args.desktop_build)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    kit_copy = root / ('kit-' + stamp)
    shutil.copytree(args.kit, kit_copy, ignore=shutil.ignore_patterns('__pycache__'))
    record = {'version': version, 'sourceCommit': built['commit'], 'previousVersion': previous, 'home': str(home),
              'port': args.port, 'job': str(job), 'rehearsal': args.rehearsal, 'kit': str(kit_copy),
              'kept': str(root / ('kept-' + stamp)), 'previousState': previous_state,
              'previousUnit': None if WINDOWS else it.unit_text,
              'previousDesktop': str(it.previous) if WINDOWS else None}
    steps, clock = {}, [time.monotonic()]

    def step(name):
        now = time.monotonic()
        steps[name] = round(now - clock[0], 1)
        clock[0] = now
        print(f'{name}: {steps[name]}s', flush=True)

    stopped = time.monotonic()
    try:
        it.stop()
        step('stop')
        if old:
            record['v1'] = fingerprint(db)
            record['setAside'] = set_aside(home, stamp)
            keep_files(home, Path(record['kept']))
            save(record_file, record)
        kit(record, 'before-start')
        step('before-start')
        if old:
            carry_over(home / 'userdata', (Path(args.kit) / 'prepare-v2.sql').read_text(encoding='utf-8'))
            step('copy')
        if previous:
            protect(home, previous, True)
        if WINDOWS:
            if old:
                first_start(home / 'runtime/versions' / version, home, args.port, version, args, job / 'first-start.log')
                step('first-start')
        elif previous:
            keep_local(home, it.unit)
            save(home / 'runtime/service-state.json', {'protocol': 3, 'activeVersion': version})
        it.start(target)
        result = health(args.port, version, args.health_seconds, args.stall_ms, {}, it.alive, args.ready_seconds,
                        release.ORCHESTRATION_PROTOCOL)
        steps['start'] = result['answeredSeconds']
        record['downSeconds'] = round(sum(steps.values()), 1)
        clock[0] = time.monotonic()
        kit(record, 'after-start')
        step('after-start')
        if old:
            record['import'] = wait_import(home, args.import_seconds, it.alive)
            step('import')
            if fingerprint(db) != record['v1']:
                raise RuntimeError('The fork\'s database changed during the switch')
    except Exception as error:
        if not old:
            raise  # nothing to go back to: the new version stays, and running the setup again repairs it
        print(f'Switch failed: {error}. Going back to {previous}.', flush=True)
        if 'v1' in record and Path(record['kept']).exists():
            go_back(it, record, args)
            record['rolledBackAt'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
            save(record_file, record)
        elif previous:
            it.launch()
        raise RuntimeError(f'Switch failed; {f"{previous} is running again" if previous else "the old T3 is as it was"}: {error}') from error
    record.update(steps=steps, health=result, switchedAt=time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                  totalSeconds=round(time.monotonic() - stopped, 1))
    if old:
        save(record_file, record)
    print(json.dumps({k: record.get(k) for k in ('version', 'previousVersion', 'downSeconds', 'steps', 'import', 'setAside')}
                     | {'status': 'switched'}, indent=2), flush=True)


def rollback(args, home, job):
    file = home / 'runtime/t3w-deploy/switchover.json'
    record = read(file) if file.exists() else {}
    if 'kept' not in record or record.get('rolledBackAt'):
        raise RuntimeError('This computer is not switched; nothing to go back from')
    it = controller(args, home, job, first=record['previousVersion'] is None)
    if not WINDOWS:
        it.inspect()
    result = go_back(it, record, args)
    record.update(rolledBackAt=time.strftime('%Y-%m-%dT%H:%M:%S%z'), rollback=result)
    save(file, record)
    print(json.dumps({'status': 'rolled back', 'version': record['previousVersion'], **result}, indent=2), flush=True)


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--job', required=True, help='Existing workenv job')
    p.add_argument('--runtime', help='Unpacked CLI runtime of the new build, with a package.json')
    p.add_argument('--desktop-build', help='Windows: unpacked desktop app of the same build')
    p.add_argument('--kit', help='Folder with prepare-v2.sql and kit.py')
    p.add_argument('--rollback', action='store_true', help='Go back to the version that ran before the switch')
    p.add_argument('--rehearsal', action='store_true', help='Work on a copy of this computer\'s home inside the job')
    p.add_argument('--prepare', action='store_true', help='Rehearsal only: make the copy and start the old build on it')
    p.add_argument('--port', type=int, default=None, help='Default 3773; 3783 for a rehearsal')
    p.add_argument('--growth-gib', type=float, default=3, help='Free space kept beside the V2 copy')
    p.add_argument('--import-seconds', type=float, default=1800)
    p.add_argument('--ready-seconds', type=float, default=1800)
    p.add_argument('--health-seconds', type=float, default=30)
    p.add_argument('--stall-ms', type=float, default=5000)
    p.add_argument('--close-seconds', type=float, default=600)
    p.add_argument('--runner', action='store_true', help=argparse.SUPPRESS)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    job = Path(args.job).resolve()
    if not job.is_dir():
        raise RuntimeError('--job must be an existing workenv job')
    if not args.rollback and not args.prepare and not (args.runtime and args.kit):
        raise RuntimeError('--runtime and --kit are needed')
    if args.prepare and not args.rehearsal:
        raise RuntimeError('--prepare only applies to a rehearsal')
    home = job / 'home' if args.rehearsal else LIVE
    args.port = args.port or (3783 if args.rehearsal else 3773)
    if args.rehearsal and args.port == 3773:
        raise RuntimeError('A rehearsal needs its own port')
    args.isolated = False
    args.live_desktop = release.parser().get_default('desktop')
    args.desktop = str(job / 'app' / Path(args.live_desktop).name) if args.rehearsal else args.live_desktop
    if WINDOWS:
        release.normal_priority()
        run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
             release.HERE / 'windows.ps1', '-Action', 'interactive'])
    elif not args.runner:
        # Survives stopping the agents when started from a T3 session.
        (job / 'outputs').mkdir(exist_ok=True)
        log = job / 'outputs' / ('switchover-' + time.strftime('%Y%m%d-%H%M%S') + '.log')
        print('Log: ' + str(log), flush=True)
        done = subprocess.run(['systemd-run', '--user', '--wait', '--collect', '--quiet', '--property=Type=exec',
                               f'--property=StandardOutput=append:{log}', '--property=StandardError=inherit',
                               '--setenv=PATH=' + os.environ['PATH'],
                               '--setenv=T3_PROGRAMS_DONE=' + os.environ.get('T3_PROGRAMS_DONE', ''), sys.executable, '-B', __file__,
                               *(argv or sys.argv[1:]), '--runner'])
        print(''.join(log.read_text().splitlines(True)[-40:]), flush=True)
        sys.exit(done.returncode)
    if args.prepare:
        return prepare(args, home, job)
    with host_lock(home):
        (rollback if args.rollback else switch)(args, home, job)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        print('Switchover refused/failed: ' + str(error), file=sys.stderr, flush=True)
        sys.exit(1)
