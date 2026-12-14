#!/usr/bin/env python3
"""Start a Windows T3 runtime on a copy of this computer's data, check it serves, stop it.

Run by the weekly update inside a job folder on the Windows computer. The copy gets the trial's
isolation: copied jobs, moves and schedules disabled, no provider resume or logins, providers
off. The process gets a private home and no PATH, so it cannot reach the real accounts or CLIs.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import zipfile

from release import descriptor, save, vacuum
from trial import SETTINGS, carry_over, isolate_database


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archive', required=True)
    p.add_argument('--version', required=True)
    p.add_argument('--source', default=str(Path.home() / '.t3/userdata/state.sqlite'))
    p.add_argument('--carry-over', help='SQL that prepares the V2 copy of a fork database, as the switch will')
    p.add_argument('--ready-seconds', type=float, default=900)
    args = p.parse_args()
    job = Path(__file__).resolve().parent
    runtime = job / 'runtime'
    with zipfile.ZipFile(args.archive) as archive:
        archive.extractall(runtime)
    exe = next(runtime.glob('*/t3.exe'))
    home = job / 'home'
    for folder in ('userdata', 'host-home', 'appdata', 'localappdata', 'tmp'):
        (home / folder).mkdir(parents=True)
    vacuum(args.source, home / 'userdata/state.sqlite')
    changes = isolate_database(home / 'userdata/state.sqlite')
    if args.carry_over:
        carry_over(home / 'userdata', Path(args.carry_over).read_text())
    save(home / 'userdata/settings.json', SETTINGS)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    env = {'SystemRoot': os.environ['SystemRoot'], 'PATH': '', 'HOME': str(home / 'host-home'),
           'USERPROFILE': str(home / 'host-home'), 'APPDATA': str(home / 'appdata'),
           'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(home / 'tmp'), 'TMP': str(home / 'tmp'),
           'T3CODE_AUTO_BOOTSTRAP_PROJECT_FROM_CWD': 'false', 'T3CODE_TELEMETRY_ENABLED': 'false',
           'OTEL_SDK_DISABLED': 'true'}
    log = (job / 'server.log').open('wb')
    started = time.monotonic()
    server = subprocess.Popen([str(exe), 'serve', '--base-dir', str(home), '--host', '127.0.0.1',
                               '--port', str(port), '--no-browser'], cwd=home, env=env, stdout=log,
                              stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    result = {'pid': server.pid, 'port': port, 'isolationChanges': changes, 'healthy': False}
    try:
        while time.monotonic() - started < args.ready_seconds:
            if server.poll() is not None:
                result['error'] = f'exited with {server.returncode}; see {job / "server.log"}'
                break
            try:
                seen = descriptor(port, 2)
            except (OSError, ValueError):
                time.sleep(1)
                continue
            result['descriptor'] = {k: seen.get(k) for k in ('serverVersion', 'orchestrationProtocolVersion')}
            if seen.get('serverVersion') == args.version and seen.get('orchestrationProtocolVersion') == 2:
                result['healthy'] = True
                result['seconds'] = round(time.monotonic() - started, 1)
                break
            time.sleep(1)
        else:
            result['error'] = f'not serving {args.version} within {args.ready_seconds:g}s'
    finally:
        # Only the process started above, and its children.
        subprocess.run(['taskkill', '/PID', str(server.pid), '/T', '/F'], capture_output=True)
        server.wait(30)
        log.close()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result['healthy'] else 1)


if __name__ == '__main__':
    main()
