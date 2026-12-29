#!/usr/bin/env python3
"""Install, update or repair T3 on this computer from the newest published build, or go back to the old T3.

  t3w release setup --repo OWNER/NAME     what install.sh and install.ps1 of that repository run
  t3w release setup --back

It only chooses the command that fits this computer: release.py where this T3 or the official one is installed,
switchover.py where there is no T3 or an older one. Both keep the old version until the new one works. Their output
goes to the log; what the person at the computer reads is one plain sentence.
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import zipfile

import release
import switchover
from release import GIB, WINDOWS, read

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]  # the checkout that holds install.sh, companion, kit and workflows
HOME = Path.home() / '.t3'
LOG = HOME / 'runtime/setup.log'
FILES = (['t3-windows-x64.zip', 't3-windows-x64-desktop.zip'] if WINDOWS else ['t3-linux-x64.tar.gz'])
AGAIN = 'then run the same command again.'


class Plain(Exception):
    """One sentence that says what to do."""


def say(text):
    print(text, flush=True)


def logged(*command, failure=None):
    """Run a command with its output in the log. `failure` makes the sentence from its last line."""
    with LOG.open('a', encoding='utf-8') as out:
        out.write(time.strftime('\n%Y-%m-%d %H:%M:%S ') + subprocess.list2cmdline(map(str, command)) + '\n')
        out.flush()
        code = subprocess.run([str(c) for c in command], stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
    if code and failure:
        lines = LOG.read_text(encoding='utf-8', errors='replace').strip().splitlines()
        reason = next((l for l in reversed(lines) if 'refused/failed: ' in l), lines[-1])
        raise Plain(failure + ' Reason: ' + reason.split('refused/failed: ')[-1] + f' The full log is {LOG}')
    return code


def download(repo, names, folder):
    command = ['gh', 'release', 'download', '-R', repo, '-D', str(folder), '--clobber']
    if subprocess.run(command + [a for name in names for a in ('-p', name)]).returncode:
        raise Plain(f'The download from github.com/{repo} failed. Check the internet connection, {AGAIN}')


def unpack(archive, folder, manifest):
    """The checked archive as a folder that t3w release takes: with the build's package.json."""
    folder.mkdir()
    if archive.suffix == '.zip':
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(folder)
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(folder)
    archive.unlink()
    if 'desktop' in archive.name:
        return folder
    runtime = next(folder.iterdir())
    shutil.copyfile(manifest, runtime / 'package.json')
    return runtime


def listening(port):
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex(('127.0.0.1', port)) == 0


def check_computer():
    if release.platform.machine().lower() not in ('x86_64', 'amd64'):
        raise Plain('This T3 only runs on 64-bit Intel and AMD computers.')
    if os.environ.get('T3CODE_THREAD_ID'):
        raise Plain('This is a terminal inside T3, which has to restart. Open a normal terminal window, ' + AGAIN)
    if Path(os.environ.get('T3CODE_HOME') or HOME) != HOME:
        raise Plain(f'T3CODE_HOME points to another T3 folder than {HOME}. Remove that variable, {AGAIN}')
    if WINDOWS:
        if logged('powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', HERE / 'windows.ps1', '-Action', 'interactive'):
            raise Plain('T3 is an app with a window. Open PowerShell on the computer itself, not over SSH, ' + AGAIN)
    elif logged('systemctl', '--user', 'show-environment'):
        raise Plain('Ubuntu cannot start background services in this session. Log in as this user directly '
                    f'(not through su or sudo; in WSL, turn on systemd), {AGAIN}')


def find_port():
    """The port of the T3 that runs now, else the default."""
    runtime = HOME / 'userdata/server-runtime.json'
    known = read(runtime).get('port') if runtime.exists() else None
    wanted = int(os.environ.get('T3CODE_PORT') or 3773)
    return known if known and switchover.answering(known) else wanted


def companion(port, version):
    """An update brings the companion, the skills and t3w along; the switchover runs this phase of the kit itself."""
    job = HOME / 'runtime/setup'
    logged(sys.executable, '-B', job / 'kit/kit.py', 'after-start', '--home', HOME, '--port', port, '--job', job,
           '--version', version, failure='T3 runs, but its companion could not be set up. Run the same command again.')


def prune(keep):
    """Every version takes about a gigabyte: keep the current one, the one before and the old T3."""
    record = HOME / 'runtime/t3w-deploy/switchover.json'
    keep = {*keep, read(record).get('previousVersion') if record.exists() else None}
    for folder in [*(HOME / 'runtime/versions').glob('*+custom.*'), *(HOME / 'runtime').glob('desktop-*+custom.*')]:
        if folder.name.removeprefix('desktop-') not in keep:
            shutil.rmtree(folder, ignore_errors=True)


def install(args):
    desktop = argparse.Namespace(desktop=release.default_desktop(), isolated=False)
    installed, port, job = release.installed_version(desktop, HOME), find_port(), HOME / 'runtime/setup'
    old = switchover.on_v1(HOME, installed)
    running = switchover.answering(port)
    if running and not installed:
        raise Plain(f'T3 is running, but it is not an installed app that this can restart. Close it (its window, the terminal '
                    f'it runs in, or `t3 service uninstall`), {AGAIN}')
    if not running and listening(port):
        raise Plain(f'Another program uses port {port}, which T3 needs. Close that program, {AGAIN}')
    shutil.rmtree(job, ignore_errors=True)
    job.mkdir(parents=True)
    shutil.copytree(ROOT / 'kit', job / 'kit', ignore=shutil.ignore_patterns('__pycache__'))
    (job / 'kit/checkout').write_text(str(ROOT), encoding='utf-8')
    download(args.repo, ['package.json', 'SHA256SUMS'], job)
    build = read(job / 'package.json')
    version = build['version']
    database = HOME / 'userdata/statev2.sqlite'
    if installed != version:
        if installed and not old:
            try:
                release.pending_migrations(release.ledger(database), build['migrations'])
            except RuntimeError as error:
                raise Plain(f'T3 {installed} on this computer is newer than this build, {version}. Nothing was changed. '
                            'Run the same command again when a newer build is out.') from error
        need = 4 * GIB + (2 * switchover.live_bytes(HOME / 'userdata/state.sqlite') if old else 0)
        if release.free_bytes(HOME) < need:
            raise Plain(f'T3 needs {need / GIB:.0f} GB of free space on the disk that holds {Path.home()}. Free some space, {AGAIN}')
        say(f'Downloading T3 {version}. This can take several minutes.')
        download(args.repo, FILES, job)
        sums = dict(reversed(line.split()) for line in (job / 'SHA256SUMS').read_text().splitlines())
        for name in FILES:
            digest = hashlib.sha256()
            with (job / name).open('rb') as file:
                for block in iter(lambda: file.read(1 << 20), b''):
                    digest.update(block)
            if digest.hexdigest() != sums[name]:
                raise Plain(f'The download of {name} is damaged. Run the same command again.')
        runtime = unpack(job / FILES[0], job / 'runtime', job / 'package.json')
        build_options = ['--desktop-build', unpack(job / FILES[1], job / 'desktop', None)] if WINDOWS else []
        # A run that was cut off can leave a copy that was never switched to.
        marker = HOME / 'runtime/t3w-deploy/release-in-progress.json'
        if not marker.exists() or read(marker).get('version') != version:
            shutil.rmtree(HOME / 'runtime/versions' / version, ignore_errors=True)
            marker.unlink(missing_ok=True)
        if installed and not old:
            say(f'Updating T3 {installed}. It restarts in a moment; T3 windows close by themselves.')
            if '+custom.' not in installed:
                copy = database.with_name(time.strftime('statev2.official-%Y%m%d-%H%M%S.sqlite'))
                release.vacuum(database, copy)
                say(f'Your data is unchanged; a copy from before is in {copy}')
            logged(sys.executable, '-B', HERE / 'release.py', '--line', 'v2', '--prebuilt-runtime', runtime, *build_options,
                   '--job', job, '--port', port, '--health-seconds', 10,
                   failure=f'The update did not work. If T3 {installed} does not open by itself, start it again.')
            companion(port, version)
        else:
            say('Installing T3.' if not old else 'Installing T3 and bringing your chats along. The old T3 closes by itself; '
                'its data stays as it is. With many chats this can take half an hour.')
            logged(sys.executable, '-B', HERE / 'switchover.py', '--job', job, '--runtime', runtime, *build_options,
                   '--kit', job / 'kit', '--port', port, '--health-seconds', 10,
                   failure='T3 could not be installed.' + (' Your old T3 and its chats are as they were.' if old else ''))
        prune({version, installed})
    else:
        if not running:
            say('T3 is installed but does not answer; starting it.')
            it = switchover.controller(argparse.Namespace(port=port, desktop=desktop.desktop, close_seconds=600, rehearsal=False), HOME, job)
            it.launch() if WINDOWS else logged(HOME / 'runtime/versions' / version / 't3', 'service', 'install')
            try:
                with LOG.open('a', encoding='utf-8') as out, contextlib.redirect_stdout(out):
                    release.health(port, version, 5, 5000, {}, it.alive)
            except release.Unhealthy as error:
                raise Plain(f'T3 is installed but does not start ({error}). Restart the computer, {AGAIN}') from error
        companion(port, version)
    shutil.rmtree(job, ignore_errors=True)
    done(port, version, first=installed is None)


def done(port, version, first):
    if WINDOWS:
        say(f'\nT3 {version} is open. You find it in the Start menu as "T3 Code".\n\n'
            'Phone: install "T3 Code" from the App Store or Google Play. In T3 on this computer open Settings, then\n'
            'Sharing & access, sign in and turn on T3 Connect. Sign in with the same account on the phone.')
        return
    t3 = HOME / 'runtime/versions' / version / 't3'
    if first:
        app = Path.home() / '.local/share/applications/t3code.desktop'
        app.parent.mkdir(parents=True, exist_ok=True)
        app.write_text(f'[Desktop Entry]\nType=Application\nName=T3 Code\nExec=xdg-open http://127.0.0.1:{port}/\n'
                       f'Icon={HOME}/runtime/versions/{version}/client/apple-touch-icon.png\nCategories=Development;\n')
        if sys.stdin.isatty():
            say("T3's built-in browser needs Ubuntu's permission once. You can be asked for your password.")
            if subprocess.run(['sudo', '-v']).returncode or logged('sudo', '-n', t3, 'browser', 'setup', '--base-dir', HOME):
                say(f'Skipped. Everything else works; to do it later: sudo {t3} browser setup')
    link = json.loads(subprocess.run([t3, 'auth', 'pairing', 'create', '--base-dir', HOME, '--base-url', f'http://127.0.0.1:{port}',
                                      '--json'], capture_output=True, text=True, check=True).stdout)
    url = next(v for v in link.values() if isinstance(v, str) and v.startswith('http'))
    if os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
        subprocess.run(['xdg-open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    say(f'\nT3 {version} is running and starts with the computer.\n\n'
        f'Open it in a browser on this computer (this link works once, for a few minutes):\n  {url}\n'
        f'After that: http://127.0.0.1:{port} or "T3 Code" in the app menu.\n\n'
        'Phone: install "T3 Code" from the App Store or Google Play, then run  ~/.local/bin/t3 up  here and follow it.')


def beside():
    """Storage and the queue: programs of their own, with their own versions. They come after T3, whether that worked or not,
    and what goes wrong with them is said and stops nothing."""
    programs = ROOT / 'companion/programs/programs.py'
    if programs.exists():
        say('Installing or updating storage (`workenv`) and the queue (`heavy`).')
        try:
            subprocess.run([sys.executable, '-B', str(programs), 'update', str(ROOT), '--limit', '600'], stdin=subprocess.DEVNULL, timeout=700)
        except (OSError, subprocess.SubprocessError) as error:
            say(f'Storage and the queue were not finished ({error}). T3 works without them; run the same command again later.')


def back():
    record = HOME / 'runtime/t3w-deploy/switchover.json'
    if not record.exists() or 'kept' not in read(record) or read(record).get('rolledBackAt'):
        raise Plain('There is no older T3 to go back to: this one was installed on a computer without it.')
    say('Going back to the old T3. Its chats are as you left them; T3 windows close by themselves.')
    job = HOME / 'runtime/setup'
    job.mkdir(parents=True, exist_ok=True)
    logged(sys.executable, '-B', HERE / 'switchover.py', '--job', job, '--rollback', '--port', find_port(), '--health-seconds', 10,
           failure='Going back did not finish.')
    shutil.rmtree(job, ignore_errors=True)
    say('The old T3 is back.' if read(record)['previousVersion'] else 'The old T3 is back. Start it the way you did before.')
    say(f"What you did in the new T3 is kept in {', '.join(read(record)['rollback']['newDataKeptIn'])}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--repo', help='GitHub repository whose latest release holds the build')
    p.add_argument('--back', action='store_true', help='Go back to the old T3')
    args = p.parse_args()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    check_computer()
    if args.back:
        back()
    else:
        os.environ['T3_PROGRAMS_DONE'] = '1'  # the companion's installer, which runs in a limited time, leaves them to this one
        try:
            install(args)
        finally:
            beside()


if __name__ == '__main__':
    try:
        main()
    except Plain as error:
        sys.exit('\n' + str(error))
    except Exception as error:
        import traceback
        with LOG.open('a', encoding='utf-8') as out:
            traceback.print_exc(file=out)
        sys.exit(f'\nSomething unexpected stopped the setup: {error}. Run the same command again; if it stops again, send {LOG} to '
                 'the person who gave you T3.')
