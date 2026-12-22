#!/usr/bin/env python3
"""Weekly upstream update: newest upstream stable release plus our patch series.

The series are branches on upstream.patchRemote, listed in upstream.series and applied in that
order; each is based on an upstream stable tag. "patches/v*" means the newest patches/vX.Y.Z,
which is based on tag vX.Y.Z. Each run rebases them onto the newest stable tag one patch at a
time, so a conflict names its patch (every conflicting patch is listed); runs upstream's checks
for the changed areas, which include our patches' tests; builds the Linux and Windows runtimes
with the patched web client the way upstream's release does; starts the Linux runtime in the
trial sandbox on a copy of this computer's data and the Windows runtime on the Windows computer
on a copy of its data. A failure stops the run, changes nothing on any computer and notifies.
When everything passes it pushes the rebased first series as patches/v<new> and publishes the build:
a release on the same repository and its `main`, from which install.sh and install.ps1 there set up
other people's computers (`--publish JOB` does only that, for a --quick build). Installing is a second
step: `--install JOB --computer NAME` releases the checked build in that run's job on one computer.
The t3-weekly-update skill runs both.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import uuid

from release import GIB, carry_over as carry, clean_env, ledger, node26, read, required_node, save, vacuum

HERE = Path(__file__).resolve().parent
TRIAL = [sys.executable, '-B', str(HERE / 'trial.py')]
CONFIG = Path(os.environ.get('T3_WORKFLOWS_CONFIG', Path.home() / '.config/t3-workflows/config.json'))


class Stop(Exception):
    """A failed step; the message is the notification."""


def log(message):
    print(time.strftime('%H:%M:%S ') + message, flush=True)


def run(args, *, cwd=None, env=None, timeout=1800, check=True):
    """Run a step; output goes to the journal, and a failure stops with its last lines."""
    args = [str(a) for a in args]
    log('+ ' + shlex.join(args))
    result = subprocess.run(args, cwd=cwd, env=env, timeout=timeout, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    print(result.stdout, end='', flush=True)
    if check and result.returncode:
        tail = '\n'.join(result.stdout.strip().splitlines()[-25:])
        raise Stop(f'{shlex.join(args[:4])} failed (exit {result.returncode}):\n{tail}')
    return result.stdout.strip()


def version(name):
    return tuple(int(n) for n in re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', name).groups())


def ssh(host, command, **kwargs):
    return run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', host, command], **kwargs)


def copy(files, target):
    """scp to HOST:PATH. When the connection drops (Wi-Fi does), a dead link fails within a minute and
    sftp goes on from where each file stopped, so a weak link still finishes a large build."""
    options = ['-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=15',
               '-o', 'ServerAliveCountMax=4']
    try:
        return run(['scp', *options, *files, target])
    except (Stop, subprocess.TimeoutExpired) as error:
        failure = error
    host, path = target.split(':', 1)
    for file in files:
        size, stalled, last = Path(file).stat().st_size, 0, -1
        remote = path + Path(file).name if path.endswith('/') else path
        if re.match('[A-Za-z]:', remote):  # sftp reads C:/ as a relative path
            remote = '/' + remote
        while (there := remote_size(host, options, remote)) != size:
            stalled = 0 if there is not None and there > last else stalled + 1
            if stalled > 10:
                raise failure
            last = max(last, there or 0)
            log(f'Copy stopped at {last} of {size} bytes, going on in 30 s: {str(failure)[-300:]}')
            time.sleep(30)
            if there is None:
                continue
            # reput goes on only with a file that is there and shorter; put starts over.
            resume = 'reput' if 0 < there < size else 'put'
            try:
                sftp(host, options, f'{resume} "{file}" "{remote}"')
            except (Stop, subprocess.TimeoutExpired) as error:
                failure = error


def sftp(host, options, command):
    with tempfile.NamedTemporaryFile('w', suffix='.sftp') as batch:
        batch.write(command + '\n')
        batch.flush()
        return run(['sftp', *options, '-b', batch.name, host], timeout=7200)


def remote_size(host, options, remote):
    """0 when the file is not there, None when the computer does not answer."""
    try:
        return int(sftp(host, options, f'ls -ln "{remote}"').splitlines()[-1].split()[4])
    except subprocess.TimeoutExpired:
        return None
    except Stop as error:
        return 0 if 'not found' in str(error) else None


def remote_job(computer, name):
    workenv = 'cmd /d /c workenv.cmd' if computer.get('windows') else 'workenv'
    out = ssh(computer['ssh'], f'{workenv} job --session {uuid.uuid4()} --cwd "{computer["repo"]}" --format json'
              f' --name "{name}" --summary "Holds one weekly T3 update step on this computer."'
              ' --description "Created by the t3-workflows weekly upstream update to copy, start or release one'
              ' patched upstream runtime; nothing in it is needed once that step has finished." --issue none')
    return json.loads(out[out.index('{'):])['root']


def branches(git, patch_remote, names):
    """Each series is a branch on the patch remote, based on an upstream stable tag. A name ending in /v*
    means the newest such versioned branch, named after its base tag: patches/v* is patches/v0.1.16."""
    heads = {ref[len('refs/heads/'):]: sha for sha, ref in
             (line.split('\t') for line in run(['git', 'ls-remote', '--heads', patch_remote]).splitlines())}
    found = []
    for name in names:
        prefix = name[:-2] if name.endswith('/v*') else None  # 'patches/v*' -> 'patches/'
        if prefix:
            tagged = [(version(b[len(prefix):]), b) for b in heads
                      if b.startswith(prefix) and re.fullmatch(r'v\d+\.\d+\.\d+', b[len(prefix):])]
            if not tagged:
                raise Stop(f'No {prefix}vX.Y.Z branch on {patch_remote}')
            branch = max(tagged)[1]
        elif name in heads:
            branch = name
        else:
            raise Stop(f'No branch {name} on {patch_remote}')
        git('fetch', '--quiet', patch_remote, f'refs/heads/{branch}')
        head = git('rev-parse', 'FETCH_HEAD')
        if head != heads[branch]:
            raise Stop(f'{branch} moved during the run; the next run takes it')
        base = git('describe', '--tags', '--abbrev=0', '--match', 'v[0-9]*', '--exclude', '*-*', head)
        if prefix and base != branch[len(prefix):]:
            raise Stop(f'{branch} is not based on upstream tag {branch[len(prefix):]}')
        found.append({'branch': branch, 'base': base, 'head': head, 'versioned': bool(prefix)})
    return found


def rebase(src, parts, target, target_name, report):
    """Replay each series onto the target in order, one patch at a time. A conflict names its patch; the run
    skips it to find every other conflicting patch too, then stops."""
    git = lambda *a, check=True: run(['git', '-C', src, *a], check=check)
    report['patches'] = [f"{p['branch']}: {line}" for p in parts
                         for line in git('log', '--reverse', '--format=%h %s', f"{p['base']}..{p['head']}").splitlines()]
    conflicts = []
    for i, part in enumerate(parts):
        step = subprocess.run(['git', '-C', src, 'rebase', '--onto', git('rev-parse', 'HEAD'), part['base'], part['head']],
                              capture_output=True, text=True)
        while step.returncode and git('rev-parse', '-q', '--verify', 'REBASE_HEAD', check=False):
            conflicts.append({'branch': part['branch'], 'patch': git('log', '-1', '--format=%h %s', 'REBASE_HEAD'),
                              'files': git('diff', '--name-only', '--diff-filter=U').splitlines(),
                              'diff': '\n'.join(git('diff', check=False).splitlines()[:300])})
            step = subprocess.run(['git', '-C', src, 'rebase', '--skip'], capture_output=True, text=True)
        if step.returncode:
            raise Stop(f"Rebasing {part['branch']} failed:\n{(step.stdout + step.stderr)[-1500:]}")
        if i == 0:
            report['firstTip'] = git('rev-parse', 'HEAD')  # the first series alone, which a pass pushes
    if conflicts:
        report['conflicts'] = conflicts
        raise Stop('\n'.join(f"Patch {c['patch']} ({c['branch']}) no longer applies to {target_name}. "
                             f"Conflicts in: {', '.join(c['files'])}" for c in conflicts))
    report['rebased'] = git('log', '--reverse', '--format=%h %s', f'{target}..HEAD').splitlines()
    run(['node', HERE.parent / 'bin/check-private.mjs', src, f'{target}..HEAD'])


def build(src, job, env, ver, release_tag):
    """Upstream's own release steps (release.yml, release-desktop.yml) for linux-x64 and win32-x64."""
    out, official = job / 'outputs/runtimes', job / 'downloads/official'
    shutil.copyfile(src / '.env.example', src / '.env')  # the public T3 Connect values official builds bake in
    run(['node', 'scripts/update-release-package-versions.ts', ver], cwd=src, env=env)
    run(['vp', 'run', '--filter', 't3', 'build'], cwd=src, env=env)
    run(['node', 'scripts/apply-web-brand-assets.ts', 'production', 'apps/server/dist/client'], cwd=src, env=env)
    # Our patches do not touch the native resource monitor: take it from upstream's checked release archives.
    # A rerun in the same job (--job) replaces what the earlier run left there.
    shutil.rmtree(official, ignore_errors=True)
    official.mkdir(parents=True)
    names = [f't3-{release_tag[1:]}-linux-x64.tar.gz', f't3-{release_tag[1:]}-win32-x64.zip']
    run(['gh', 'release', 'download', release_tag, '-R', 'pingdotgg/t3code', '-D', official,
         '-p', 'SHA256SUMS', *[a for n in names for a in ('-p', n)]], env=env)
    sums = {line.split()[-1]: line.split()[0] for line in (official / 'SHA256SUMS').read_text().splitlines() if line.strip()}
    run(['sh', '-c', ' && '.join(f'echo "{sums[n]}  {n}" | sha256sum -c -' for n in names)], cwd=official)
    run(['tar', '-xzf', names[0], '-C', official], cwd=official)
    run(['unzip', '-q', names[1], '-d', official], cwd=official)
    archives = {}
    for platform, key, ext in (('linux', 'linux-x64', 'tar.gz'), ('win', 'win32-x64', 'zip')):
        monitor = official / f't3-{release_tag[1:]}-{key}/resource-monitor'
        # Each build-exe empties dist-exe, so pack each platform right after building it.
        run(['node', 'apps/server/scripts/cli.ts', 'build-exe', '--verbose',
             *(['--target', 'win-x64'] if platform == 'win' else [])], cwd=src, env=env)
        run(['node', 'scripts/build-cli-archive.ts', '--platform', platform, '--arch', 'x64', '--version', ver,
             '--resource-monitor-dir', monitor, '--output-dir', out], cwd=src, env=env)
        archives[platform] = out / f't3-{ver}-{key}.{ext}'
    run(['node', 'scripts/smoke-cli-archive.ts', '--archive', archives['linux'], '--expect-version', ver], cwd=src, env=env)
    archives['desktop'] = desktop(src, job, env, ver, official / f't3-{release_tag[1:]}-win32-x64/resource-monitor', archives['linux'])
    return archives


def desktop(src, job, env, ver, monitor, wsl_runtime):
    """The Windows desktop app of the same commit, as an unpacked folder: `t3w release` swaps it in whole.
    Upstream cross-builds it on Linux too; its installer would add only registry entries we keep."""
    reuse = src / 'native/resource-monitor/target/x86_64-pc-windows-msvc/release'
    reuse.mkdir(parents=True, exist_ok=True)
    shutil.copy2(next(monitor.rglob('*.exe')), reuse)
    run(['vp', 'run', '--filter', '@t3tools/desktop', 'build'], cwd=src, env=env)
    run(['node', 'scripts/build-desktop-artifact.ts', '--platform', 'win', '--target', 'dir', '--arch', 'x64',
         '--build-version', ver, '--skip-build', '--wsl-runtime', wsl_runtime, '--output-dir', job / 'outputs/desktop'],
        cwd=src, env={**env, 'T3CODE_DESKTOP_REUSE_RESOURCE_MONITOR': 'true'}, timeout=3600)
    archive = job / f'outputs/runtimes/t3-{ver}-win32-x64-desktop.zip'
    run(['zip', '-qr1', archive, '.'], cwd=job / 'outputs/desktop/win-unpacked')
    shutil.rmtree(job / 'outputs/desktop')
    return archive


def runtime_dir(archive, root, manifest):
    """The trial and `t3w release --prebuilt-runtime` take an unpacked runtime with a package.json."""
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    with tarfile.open(archive) as bundle:
        bundle.extractall(root, filter='tar')
    runtime = next(root.iterdir())
    save(runtime / 'package.json', manifest)
    return runtime


def room(job, need, what):
    """Other work shares this disk: check right before each large copy instead of filling it for everyone."""
    free = shutil.disk_usage(job).free
    if free < need + 10 * GIB:
        raise Stop(f'Not enough disk for {what}: {free / GIB:.0f} GiB free, {need / GIB + 10:.0f} GiB needed')


def trial(job, runtime, report, carry_over):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    # The trial starts from the database alone, so its source is one consistent snapshot of that file,
    # not the whole live home (logs, session moves, old copies), which would double the disk it needs.
    live = Path.home() / '.t3/userdata' / ('state.sqlite' if carry_over else 'statev2.sqlite')
    room(job, live.stat().st_size, 'a snapshot of ' + str(live))
    source = job / 'trial-source'
    if (job / 'trial').exists():  # a failed trial kept its copies for inspection; a rerun replaces them
        run([*TRIAL, 'stop', '--job', job], check=False)
        shutil.rmtree(job / 'trial')
    shutil.rmtree(source, ignore_errors=True)
    log(f'Snapshot of {live}')
    vacuum(live, source / 'userdata' / live.name)
    size = (source / 'userdata' / live.name).stat().st_size
    room(job, 2 * size, 'the trial copies')
    run([*TRIAL, 'prepare', '--job', job, '--source-home', source, '--runtime', runtime,
         '--port', port], timeout=3600)
    config = read(job / 'trial/trial.json')
    # The trial keeps an input copy only for `trial verify`, which this check does not run.
    (Path(config['generation']) / 'input/userdata' / live.name).unlink()
    if carry_over:
        room(job, size, 'the V2 copy')
        # Until the computers switch, the copy is the fork's database, which stock upstream refuses.
        # Prepare its V2 copy as the switch will: upstream's own snapshot, then the carry-over SQL.
        log('Preparing the trial copy with ' + carry_over.name)
        carry(Path(config['home']) / 'userdata', carry_over.read_text())
    try:
        started = run([*TRIAL, 'start', '--job', job], timeout=1200)
        report['trial'] = json.loads(started[started.index('{'):])
        if not report['trial'].get('healthy'):
            raise Stop('The Linux runtime did not become healthy in the trial sandbox')
        # What this build leaves in the database's ledger: `t3w release` checks each computer against it.
        migrations = ledger(Path(config['home']) / 'userdata/statev2.sqlite')
    finally:
        run([*TRIAL, 'stop', '--job', job], check=False)
    # Passed: the copies of this computer's data are no longer needed. A failed trial keeps them for inspection.
    shutil.rmtree(job / 'trial')
    shutil.rmtree(source)
    return migrations


def windows(computer, archive, ver, report, carry_over):
    root = remote_job(computer, 'T3 weekly update Windows check')
    host = computer['ssh']
    files = [HERE / n for n in ('release.py', 'repack.py', 'trial.py', 'windows_check.py')] + [archive]
    copy([*files, *([carry_over] if carry_over else [])], f'{host}:{root.replace(chr(92), "/")}/')
    out = ssh(host, f'cd /d "{root}" && py -3 -B windows_check.py --archive "{archive.name}" --version {ver}'
              + (f' --carry-over {carry_over.name}' if carry_over else ''), timeout=2400, check=False)
    report['windows'] = {'host': host, 'job': root, 'output': out[-3000:]}
    if '"healthy": true' not in out:
        raise Stop(f'The Windows runtime did not start on {host} (job {root}):\n' + out[-1500:])


def install(cfg, job, names, dry_run):
    """Release the build a passed run left in its job on the named computers."""
    if unknown := set(names) - {c['name'] for c in cfg['computers']}:
        raise Stop(f'Not in upstream.computers: {", ".join(sorted(unknown))}')
    out = job / 'outputs'
    linux = next((out / 'linux').iterdir())
    ver = read(linux / 'package.json')['version']
    archives = {k: out / f'runtimes/t3-{ver}-{end}' for k, end in
                (('linux', 'linux-x64.tar.gz'), ('win', 'win32-x64.zip'), ('desktop', 'win32-x64-desktop.zip'))}
    runtimes = {'linux': linux, 'win': out / f'win/t3-{ver}-win32-x64'}
    if missing := [str(f) for f in (*archives.values(), *runtimes.values()) if not f.exists()]:
        raise Stop('The job has no complete checked build; missing ' + ', '.join(missing))
    release({**cfg, 'computers': [c for c in cfg['computers'] if c['name'] in names]},
            archives, runtimes, dry_run, {'job': str(job)})
    log(f'Installed {ver} on {", ".join(names)}' if not dry_run else 'Dry run passed')


def release(cfg, archives, runtimes, dry_run, report):
    """`t3w release` with the checked runtime on each computer, in order; stop at the first failure."""
    extra = ['--dry-run'] if dry_run else []
    report['release'] = []
    for computer in cfg['computers']:
        name = computer['name']
        if not computer.get('ssh'):
            run([sys.executable, HERE / 'release.py', '--line', 'v2', '--prebuilt-runtime', runtimes['linux'], *extra],
                timeout=7200)
        elif not computer.get('windows'):
            root = remote_job(computer, 'T3 weekly update release')
            copy([archives['linux'], runtimes['linux'] / 'package.json'], f'{computer["ssh"]}:{root}/')
            folder = runtimes['linux'].name
            ssh(computer['ssh'], f'cd {root} && tar -xzf {archives["linux"].name} && mv package.json {folder}/ && '
                f'node ~/t3-workflows/bin/t3w.mjs release --line v2 --prebuilt-runtime {root}/{folder} '
                + ' '.join(extra), timeout=7200)
        else:
            # A Windows release needs the signed-in desktop session: weekly-release.ps1 runs it as an interactive task.
            root = remote_job(computer, 'T3 weekly update release')
            host, task, remote = computer['ssh'], 't3-weekly-release-' + uuid.uuid4().hex[:8], root.replace('\\', '/')
            script = Path(report['job']) / 'outputs/release.cmd'
            script.write_text('@echo off\r\ncd /d "%~dp0"\r\n'
                              'mkdir desktop & tar -xf runtime.zip & tar -xf desktop.zip -C desktop\r\n'
                              # `copy` would read the + in our version as joining files.
                              f'move /y package.json "{runtimes["win"].name}\\package.json" >nul\r\n'
                              f'node "%USERPROFILE%\\t3-workflows\\bin\\t3w.mjs" release --line v2 --prebuilt-runtime'
                              f' "%~dp0{runtimes["win"].name}" --desktop-build "%~dp0desktop" {" ".join(extra)}'
                              ' > release.log 2>&1\r\n'
                              # A digit right before >> would name a handle; the space keeps it text.
                              'echo exit=%ERRORLEVEL% >> release.log\r\n')
            copy([script, HERE / 'weekly-release.ps1', runtimes['win'] / 'package.json'], f'{host}:{remote}/')
            for archive, file in (('win', 'runtime.zip'), ('desktop', 'desktop.zip')):
                copy([archives[archive]], f'{host}:{remote}/{file}')
            ssh(host, f'powershell -NoProfile -ExecutionPolicy Bypass -File "{root}\\weekly-release.ps1" -Task {task}')
            deadline = time.monotonic() + 7200
            while 'exit=' not in (done := subprocess.run(['ssh', '-o', 'BatchMode=yes', host, f'type "{root}\\release.log"'],
                                                         capture_output=True, text=True).stdout):
                if time.monotonic() > deadline:
                    raise Stop(f'{name}: release did not finish within 2 hours; see {root}\\release.log')
                time.sleep(30)
            print(done, flush=True)
            ssh(host, f'powershell -NoProfile -Command "Unregister-ScheduledTask -TaskName {task} -Confirm:$false"', check=False)
            if not done.rstrip().endswith('exit=0'):
                raise Stop(f'{name}: t3w release failed:\n' + done[-1500:])
        report['release'].append(name)


def owner_of(cfg):
    """The patch repository, its GitHub account, and the address that account commits with."""
    repository = re.search(r'([^/:]+/[^/]+?)(?:\.git)?$', cfg['patchRemote']).group(1)
    owner = repository.split('/')[0]
    return repository, owner, f'{owner}@users.noreply.github.com'


def publish(cfg, job):
    """The build in this job becomes the newest release; `main` gets today's companion and this package."""
    repository, owner, address = owner_of(cfg)
    out, main, files = job / 'outputs', job / 'main', job / 'outputs/publish'
    linux = next((out / 'linux').iterdir())
    ver = read(linux / 'package.json')['version']
    for folder in (main, files):
        shutil.rmtree(folder, ignore_errors=True)
    files.mkdir()
    for name, end in (('t3-linux-x64.tar.gz', 'linux-x64.tar.gz'), ('t3-windows-x64.zip', 'win32-x64.zip'),
                      ('t3-windows-x64-desktop.zip', 'win32-x64-desktop.zip')):
        os.link(out / f'runtimes/t3-{ver}-{end}', files / name)
    shutil.copyfile(linux / 'package.json', files / 'package.json')
    run(['sh', '-c', 'sha256sum * > ../sums && mv ../sums SHA256SUMS'], cwd=files)
    git = lambda *a, **k: run(['git', '-C', main, '-c', f'user.name={owner}', '-c', f'user.email={address}', *a], **k)
    run(['git', 'clone', '--quiet', '--depth=1', '--branch=main', cfg['patchRemote'], main])
    git('fetch', '--quiet', '--depth=1', 'origin', 'companion')
    git('rm', '-rq', '--ignore-unmatch', 'companion', 'workflows')
    run(['sh', '-c', 'git -C "$1" archive FETCH_HEAD companion ":!*.test.mjs" ":!*.md" | tar -xC "$1" && '
         'git -C "$2" archive --prefix=workflows/ HEAD | tar -xC "$1"', '-', main, HERE.parent])
    git('add', '-A')
    # upstream.private in this computer's config: what must never leave it, such as names of computers and people.
    if words := '|'.join(cfg.get('private', [])):
        if found := git('grep', '--cached', '-inE', words, check=False):
            raise Stop('Not published: `main` would name private things:\n' + found[:1500])
        if found := run(['sh', '-c', '{ tar -xzOf t3-linux-x64.tar.gz; unzip -p t3-windows-x64.zip; unzip -p t3-windows-x64-desktop.zip;'
                         ' cat package.json; } | grep -aoiE ".{0,40}($1)" | head -20', '-', words], cwd=files):
            raise Stop('Not published: the build names private things:\n' + found[:1500])
    if git('status', '--porcelain'):
        git('commit', '--quiet', '-m', f'chore: companion and t3w for T3 {ver}')
        git('push', '--quiet', 'origin', 'HEAD:main')
    token = subprocess.run(['gh', 'auth', 'token', '--user', owner], capture_output=True, text=True, check=True).stdout.strip()
    tag = 't3-' + ver.replace('+', '-')
    if tag not in run(['gh', 'release', 'list', '-R', repository], env={**os.environ, 'GH_TOKEN': token}).split():
        run(['gh', 'release', 'create', tag, *sorted(files.iterdir()), '-R', repository, '--target', 'main', '--latest',
             '--title', f'T3 {ver}', '--notes', 'Install or update with the command in the README.'],
            env={**os.environ, 'GH_TOKEN': token}, timeout=7200)
    log(f'Published {ver} on {repository}')


def notify(title, message):
    sent = subprocess.run(['notify-send', '--urgency=critical', '--app-name=T3 weekly update', title, message[:900]])
    log(f'notify-send exit {sent.returncode}: {title}')


def update(args, cfg, state, report):
    _, os.environ['GIT_COMMITTER_NAME'], os.environ['GIT_COMMITTER_EMAIL'] = owner_of(cfg)  # of the rebased patches
    checkout = Path(os.path.expanduser(cfg['checkout']))
    git = lambda *a: run(['git', '-C', checkout, *a])
    remote, patch_remote = cfg.get('remote', 'upstream'), cfg['patchRemote']
    git('fetch', '--quiet', '--tags', remote)
    release_tag = run(['gh', 'api', f'repos/{cfg.get("repository", "pingdotgg/t3code")}/releases/latest', '--jq', '.tag_name'])
    target_name = args.onto or release_tag
    target = git('rev-parse', f'{target_name}^{{commit}}')
    parts = branches(git, patch_remote, cfg.get('series', ['patches/v*']))
    names = ', '.join(f"{p['branch']} ({p['head'][:10]} on {p['base']})" for p in parts)
    report.update(target=target_name, targetCommit=target, series=[{k: p[k] for k in ('branch', 'base', 'head')} for p in parts])
    key = {'target': target, 'series': [p['head'] for p in parts]}
    last = read(state / 'weekly.json') if (state / 'weekly.json').exists() else {}
    if args.quick and last.get('target') != target_name:
        raise Stop(f'--quick is for our own changes on {last.get("target")}, which passed in full; {target_name} needs a full run')
    if not args.force and key in last.get('passed', []):
        log(f'Already passed: {names} on {target_name}. Nothing to do.')
        return False
    for p in parts:
        if not args.onto and version(p['base']) > version(target_name):
            raise Stop(f"{p['branch']} is based on {p['base']}, newer than the newest stable release {target_name}")
    if args.job:
        job = Path(args.job)
    else:
        out = run(['workenv', 'job', '--session', str(uuid.uuid4()), '--cwd', checkout, '--format', 'json',
                   '--name', 'T3 weekly upstream update', '--summary', 'One run of the weekly T3 upstream update.',
                   '--description', 'Created by the t3-workflows weekly upstream update: the rebased patch series, its '
                   'build, the Linux and Windows runtimes and the trial on a copy of real data. Nothing in it is '
                   'needed after the run.', '--issue', 'none'])
        job = Path(json.loads(out[out.index('{'):])['root'])
    report['job'] = str(job)
    log(f'Job {job}: {names} onto {target_name} ({target[:10]})')
    # workenv gives each job a worktree of the checkout; a job without one gets its own.
    src = job / 'repo'
    if src.exists():
        run(['git', '-C', src, 'checkout', '--quiet', '--force', '--detach', target])
        run(['git', '-C', src, 'clean', '-qfdx', '-e', 'node_modules'])
    else:
        git('worktree', 'add', '--detach', src, target)
    try:
        rebase(src, parts, target, target_name, report)
        # Peak need: the build (~6 GiB) and three copies of the compacted database for the trial. When the disk
        # is short, workenv moves older idle jobs to another computer, which can take an hour or more.
        run(['workenv', 'capacity', '--disk', str(cfg.get('diskGiB', 45)), '--ram', '8'], cwd=job, timeout=3 * 3600)
        # Named after upstream's version and our commit: the runtime folder must differ from a stock
        # install of the same version and from last week's patches on it.
        # The upstream release this build is of: --onto a stable tag builds that release, with its own resource monitor.
        base_release = target_name if re.fullmatch(r'v\d+\.\d+\.\d+', target_name) else release_tag
        ver = base_release[1:] + '+custom.' + run(['git', '-C', src, 'rev-parse', 'HEAD'])[:12]
        node = node26(None, job, required_node(src))
        env = clean_env()
        env.update(PATH=os.pathsep.join([str(Path(node).parent), str(src / 'node_modules/.bin'),
                                         str(Path.home() / '.local/bin'), '/usr/local/bin', '/usr/bin', '/bin']),
                   TMPDIR=str(job / 'tmp'), XDG_CACHE_HOME=str(job / 'cache'), npm_config_cache=str(job / 'cache/npm'),
                   COREPACK_ENABLE_DOWNLOAD_PROMPT='0', CI='1',
                   # check:changed re-resolves without the lockfile to find unused dependency patches; with no
                   # cached registry metadata, newer releases' peer ranges fail it for reasons unrelated to us.
                   pnpm_config_strict_peer_dependencies='false')
        (job / 'tmp').mkdir(exist_ok=True)
        run(['pnpm', 'install', '--frozen-lockfile'], cwd=src, env=env)
        commit = run(['git', '-C', src, 'rev-parse', 'HEAD'])
        report['commit'] = commit
        carry_over = None
        if cfg.get('carryOver'):  # "BRANCH:PATH" of the switch's preparation SQL on the patch remote
            branch, file = cfg['carryOver'].split(':', 1)
            git('fetch', '--quiet', patch_remote, f'refs/heads/{branch}')
            carry_over = job / 'outputs/carry-over.sql'
            carry_over.write_text(git('show', f'FETCH_HEAD:{file}') + '\n')
        if not args.quick:
            # The web tests run in a browser; upstream's CI installs it the same way.
            run(['node', 'apps/web/node_modules/playwright/cli.js', 'install', '--only-shell', 'chromium'], cwd=src, env=env)
            check = ['vp', 'run', 'check:changed', target, '--compact']
            try:
                run(check, cwd=src, env=env, timeout=3600)
            except Exception as error:  # on a busy computer browser tests can fail to load; a real fault fails twice
                log(f'Checking once more: {str(error)[:200]}')
                run(check, cwd=src, env=env, timeout=3600)
        archives = build(src, job, env, ver, base_release)
        manifest = {'name': 't3', 'version': ver, 'sourceCommit': commit, 'line': 'v2', 'protocol': 2,
                    'upstream': target_name, 'series': report.get('rebased', report['patches'])}
        runtimes = {'linux': runtime_dir(archives['linux'], job / 'outputs/linux', manifest)}
        # A quick build must leave the database as it is; `t3w release` goes back when the ledger differs.
        manifest['migrations'] = (ledger(Path.home() / '.t3/userdata/statev2.sqlite') if args.quick
                                  else trial(job, runtimes['linux'], report, carry_over))
        save(runtimes['linux'] / 'package.json', manifest)
        if not args.quick:
            windows(cfg['windows'], archives['win'], ver, report, carry_over)
        runtimes['win'] = job / 'outputs/win' / archives['win'].stem
        shutil.rmtree(job / 'outputs/win', ignore_errors=True)
        (runtimes['win']).mkdir(parents=True)
        save(runtimes['win'] / 'package.json', manifest)
        if args.quick:  # not recorded as passed: the next weekly run checks it in full
            log(f"Built without the full checks: {names} on {target_name} as {report['commit'][:12]}")
            return True
        first = parts[0]
        if not args.onto and first['versioned'] and first['base'] != target_name:
            pushed = first['branch'][:-len(first['base'])] + target_name
            run(['git', '-C', src, 'push', patch_remote, f"{report['firstTip']}:refs/heads/{pushed}"])
            report['pushed'] = pushed
        passed = [key]
        if report.get('pushed'):  # the pushed branch is next week's series; it holds exactly what passed
            passed.append({'target': target, 'series': [report['firstTip'], *[p['head'] for p in parts[1:]]]})
        save(state / 'weekly.json', {**report, 'passed': passed, 'at': time.strftime('%Y-%m-%dT%H:%M:%S%z')})
        log(f"Passed: {names} on {target_name} as {report['commit'][:12]}")
        if not args.onto:
            publish(cfg, job)
        return True
    finally:
        # Leave no rebase in progress; the job's own cleanup removes the worktree and builds.
        subprocess.run(['git', '-C', src, 'rebase', '--abort'], capture_output=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--onto', help='Rebase onto this ref instead of the newest stable release (nothing is pushed)')
    p.add_argument('--job', help='Existing workenv job to work in')
    p.add_argument('--force', action='store_true', help='Run even if this series already passed on this release')
    p.add_argument('--quick', action='store_true',
                   help='Only build: for our own small, already tested change on the release that last passed in full')
    p.add_argument('--install', type=Path, metavar='JOB', help='Release the checked build in this job instead of building')
    p.add_argument('--computer', action='append', help='With --install: a name in upstream.computers (repeatable)')
    p.add_argument('--publish', type=Path, metavar='JOB', help='Only publish the build in this job for other people')
    p.add_argument('--dry-run', action='store_true', help='With --install: only print the release steps')
    args = p.parse_args()
    cfg = read(CONFIG)['upstream']
    if args.install or args.publish:
        if args.install and not args.computer:
            p.error('--install needs --computer NAME')
        try:
            return publish(cfg, args.publish) if args.publish else install(cfg, args.install, args.computer, args.dry_run)
        except Stop as error:
            sys.exit(str(error))
    state = Path(os.path.expanduser(cfg.get('stateDirectory', '~/.local/state/t3-workflows/upstream')))
    state.mkdir(parents=True, exist_ok=True)
    report = {'startedAt': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    with (state / 'weekly.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit('Another weekly update is running')
        try:
            update(args, cfg, state, report)
        except Exception as error:
            message = str(error) if isinstance(error, Stop) else traceback.format_exc()
            report['failure'] = message
            save(state / 'weekly-failed.json', report)
            print(message, file=sys.stderr, flush=True)
            notify(f'T3 weekly update stopped ({report.get("target", "upstream")})',
                   message + f'\nNothing was changed on any computer. Details: {state / "weekly-failed.json"}')
            sys.exit(1)


if __name__ == '__main__':
    main()
