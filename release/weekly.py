#!/usr/bin/env python3
"""Weekly upstream update: newest upstream stable release plus our patch series.

The series are branches on upstream.patchRemote, listed in upstream.series and applied in that
order; each is based on an upstream stable tag. "patches/v*" means the newest patches/vX.Y.Z,
which is based on tag vX.Y.Z. Each run rebases them onto the newest stable tag one patch at a
time, so a conflict names its patch (every conflicting patch is listed); runs upstream's checks
for the changed areas, which include our patches' tests; builds the Linux and Windows runtimes
with the patched web client the way upstream's release does; starts the Linux runtime in the
trial sandbox on a copy of this computer's data and the Windows runtime on the Windows computer
on a copy of its data. A passing problem (a Git lock, a dropped connection, a port in use) is tried again
after a wait. Any other failure stops the run, changes nothing on any computer and notifies once; started
again for the same commits, the run goes on in the same job after the last finished step.
When everything passes it pushes the rebased first series as patches/v<new> and publishes the build:
a release on the same repository and its `main`, from which install.sh and install.ps1 there set up
other people's computers (`--publish JOB` does only that, for a --quick build). Installing is a second
step: `--install JOB --computer NAME` releases the checked build in that run's job on one computer.
The t3-weekly-update skill runs both.
"""
import argparse
import fcntl
import functools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import uuid

import own_checks
from release import GIB, READY_SECONDS, carry_over as carry, clean_env, ledger, node26, read, required_node, save, vacuum

HERE = Path(__file__).resolve().parent
TRIAL = [sys.executable, '-B', str(HERE / 'trial.py')]
CONFIG = Path(os.environ.get('T3_WORKFLOWS_CONFIG', Path.home() / '.config/t3-workflows/config.json'))
SLOW = 4 * 3600  # for one build: minutes on an idle computer, over an hour on a busy one
CHECKS = 15 * 60  # for all of upstream's checks together, from their start to their result
START = 180  # for GitHub to give the first of them a machine; it takes seconds
# The steps that a build must have behind it to count as passed; --quick leaves them out.
CHECKED, TRIED_LINUX, TRIED_WINDOWS = PASSED = ("Running upstream's checks", 'Trying the Linux runtime on a copy of the data',
                                                'Trying the Windows runtime on a copy of the data')
WAITS = (60, 300, 900)  # seconds before each new try of a step that a passing problem stopped
PASSING = re.compile(
    r"\.lock': File exists|cannot lock ref|moved during the run|EADDRINUSE|address already in use|"
    r'Connection (?:reset|refused|closed|timed out)|closed by remote host|Broken pipe|Operation timed out|i/o timeout|'
    r'TLS handshake timeout|Could not resolve host|name resolution|No route to host|Network is unreachable|early EOF|'
    r'unexpected disconnect|ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|socket hang up|HTTP (?:429|5\d\d)|'
    r'timed out after \d+ seconds|'  # the short limits of workenv and the trial
    r'\(exit (?:-9|137)\)', re.I)  # killed, which here means short of memory


class Stop(Exception):
    """A failed step; the message is the notification."""


class Fault(Stop):
    """A failure that a new try cannot change, whatever its message says."""


class Lost(Stop):
    """A job on GitHub's machines that ended without the result of its check."""


class Refused(Stop):
    """GitHub started no job, as when the month's free minutes are used up."""


def log(message):
    print(time.strftime('%H:%M:%S ') + message, flush=True)


def run(args, *, cwd=None, env=None, timeout=1800, check=True):
    """Run a step; output goes to the journal, and a failure stops with its last lines."""
    args = [str(a) for a in args]
    log('+ ' + shlex.join(args))
    with subprocess.Popen(args, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except BaseException as error:
            # Take along everything the step started: it would go on beside the next try.
            output = end(process)
            print(output, flush=True)
            if not isinstance(error, subprocess.TimeoutExpired):
                raise
            raise Stop(f'{shlex.join(args[:4])} was stopped: not finished after {timeout / 60:.0f} minutes '
                       f'(load {os.getloadavg()[0]:.0f} on {os.cpu_count()} cores):\n' + tail(output)) from None
    print(output, end='', flush=True)
    if check and process.returncode:
        raise Stop(f'{shlex.join(args[:4])} failed (exit {process.returncode}):\n{tail(output)}')
    return output.strip()


def tail(output):
    return re.sub(r'\x1b\[[0-9;]*m', '', '\n'.join(output.strip().splitlines()[-25:]))  # without colours


def end(process):
    for sign, seconds in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, sign)
            return process.communicate(timeout=seconds)[0]
        except ProcessLookupError:
            break
        except subprocess.TimeoutExpired:
            continue
    return ''


def memory_kills():
    """How often the kernel killed a program because this run's cgroup had used up its memory limit."""
    events = Path('/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().strip().rpartition(':')[2], 'memory.events')
    return int(re.search(r'^oom_kill (\d+)', events.read_text(), re.M)[1]) if events.exists() else 0


def stop_with_cause(before):
    """systemd ends the whole run (SIGTERM) when one of its programs is killed for memory."""
    sys.exit('Stopped' + (': a step needed more memory than this run may use. Start it again with a higher limit; it goes '
                          'on after the last finished step' if memory_kills() > before else ''))


def retry(report, name, action, src=None):
    """Try a step again after a wait when a passing problem stopped it. The report lists every such try."""
    for tries, wait in enumerate((*WAITS, None), 1):
        try:
            return action()
        except (Stop, OSError) as error:
            found = PASSING.search(str(error))
            if isinstance(error, Fault) or not found:
                raise
            if wait is None:
                raise Stop(f'{name} failed {tries} times over {sum(WAITS) // 60} minutes. {error}') from error
            log(f'{name}: {error}\nTrying again in {wait} s, because "{found[0]}" can pass by itself')
            report.setdefault('retries', []).append({'step': name, 'cause': str(error)[:1000]})
            time.sleep(wait)
            if src:
                remove_dead_lock(src, str(error))


def remove_dead_lock(src, message):
    """A git that was killed leaves its lock behind for good. Remove it from the run's own worktree only, and
    only when no process has it open."""
    for name in re.findall(r"Unable to create '(.+?\.lock)': File exists", message):
        lock = Path(name)
        if (lock.exists() and str(lock.parent) == run(['git', '-C', src, 'rev-parse', '--absolute-git-dir'])
                and subprocess.run(['fuser', '-s', lock]).returncode == 1):
            log(f'Removing {lock}: no process has it open')
            lock.unlink(missing_ok=True)


class Steps:
    """What this job finished for these commits: a run started again in it goes on after the last finished step."""

    def __init__(self, job, commits, report):
        self.file, self.src, self.report, self.commits = job / 'outputs/steps.json', job / 'repo', report, commits
        saved = read(self.file) if self.file.exists() else {}
        self.before = saved['done'] if saved.get('commits') == commits else {}
        self.done = {}
        for key, value in (saved['report'] if self.before else {}).items():
            report.setdefault(key, value)

    def __call__(self, name, action, *files):
        """Later steps read `files` from the disk; when one is gone, the step runs again."""
        if name in self.before and all(Path(f).exists() for f in files):
            log(f'{name}: finished earlier in this job')
            self.done[name] = self.before[name]
            return self.done[name]
        self.before = {}  # what followed this step was made from what it now makes again
        self.done[name] = retry(self.report, name, action, self.src)
        save(self.file, {'commits': self.commits, 'done': self.done, 'report': self.report})
        return self.done[name]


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
    except Stop as error:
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
            except Stop as error:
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
            files = git('diff', '--name-only', '--diff-filter=U').splitlines()
            patch = git('log', '-1', '--format=%h %s', 'REBASE_HEAD')
            if not files or conflicts and conflicts[-1]['patch'] == patch:
                break  # not a conflict: git stopped for another reason, such as a lock of another process
            conflicts.append({'branch': part['branch'], 'patch': patch, 'files': files,
                              'diff': '\n'.join(git('diff', check=False).splitlines()[:300])})
            step = subprocess.run(['git', '-C', src, 'rebase', '--skip'], capture_output=True, text=True)
        if step.returncode:
            raise Stop(f"Rebasing {part['branch']} failed:\n{(step.stdout + step.stderr)[-1500:]}")
        if i == 0:
            report['firstTip'] = git('rev-parse', 'HEAD')  # the first series alone, which a pass pushes
    if conflicts:
        report['conflicts'] = conflicts
        raise Fault('\n'.join(f"Patch {c['patch']} ({c['branch']}) no longer applies to {target_name}. "
                              f"Conflicts in: {', '.join(c['files'])}" for c in conflicts))
    report['rebased'] = git('log', '--reverse', '--format=%h %s', f'{target}..HEAD').splitlines()
    run(['node', HERE.parent / 'bin/check-private.mjs', src, f'{target}..HEAD'])


def state_of(cfg):
    return Path(os.path.expanduser(cfg.get('stateDirectory', '~/.local/state/t3-workflows/upstream')))


def check(cfg, src, job, target, report):
    """Upstream's checks of what our patches change, on GitHub's machines (weekly-checks/checks.yml), so that they
    take as long on a busy computer as on an idle one. Their result is there within CHECKS seconds, always: a passing
    problem is tried again only within that time, and a job that GitHub lost once. When GitHub starts no jobs, the same
    parts run on our own computers (own_checks.py), with CHECKS seconds of their own."""
    limit, lost = time.time() + CHECKS, False
    while True:
        try:
            return check_once(cfg, src, job, target, report, limit)
        except Refused as error:
            if not cfg.get('ownChecks'):
                raise Fault(str(error)) from error
            log(f'{error}\nThe checks run on our own computers instead')
            report.setdefault('retries', []).append({'step': CHECKED, 'cause': str(error)[:1000]})
            try:
                return check_here(cfg, src, job, target, report)
            except Exception as problem:  # a part that failed had its second try
                raise Fault(str(problem)) from problem
        except Stop as error:
            repeat = isinstance(error, Lost) and not lost and time.time() + 360 < limit  # a job takes up to 6 minutes
            lost = lost or isinstance(error, Lost)
            passing = PASSING.search(str(error)) or 'was stopped: not finished' in str(error)
            if isinstance(error, Fault) or not (repeat or passing and time.time() + 60 < limit):
                raise Fault(str(error)) from error
            log(f'{error}\nTrying again in 30 s')
            report.setdefault('retries', []).append({'step': CHECKED, 'cause': str(error)[:1000]})
            time.sleep(30)


def check_once(cfg, src, job, target, report, limit):
    """Start the checks of this commit, or go on with those that GitHub already has: wait while they run, and repeat
    only the jobs that did not pass."""
    repository, owner, address = owner_of(cfg)
    env = as_owner(owner)
    left = lambda most=300: max(20, min(most, limit - time.time()))
    api = lambda path, *more: run(['gh', 'api', *more, f'repos/{repository}/{path}'], env=env, timeout=left(60))
    state = '{id, status, conclusion, run_attempt, html_url}'
    folder = job / 'outputs/checks' / report['commit'][:12]
    pushed, results, branch = folder / 'pushed.json', folder / 'results', folder / 'branch'
    shutil.rmtree(branch, ignore_errors=True)
    (branch / '.github/workflows').mkdir(parents=True)
    for name in ('vp', 'times.json'):
        shutil.copy(HERE / 'weekly-checks' / name, branch)
    workflow = (HERE / 'weekly-checks/checks.yml').read_text()
    depth = 1 + int(run(['git', '-C', src, 'rev-list', '--count', f'{target}..{report["commit"]}']))
    for name, value in (('commit', report['commit']), ('base', target), ('depth', depth)):
        workflow = workflow.replace(f'@{name}@', str(value))
    (branch / '.github/workflows/checks.yml').write_text(workflow)
    git = lambda *a: run(['git', '-C', branch, '-c', f'user.name={owner}', '-c', f'user.email={address}', *a], timeout=left())
    git('init', '--quiet')
    git('add', '-A')
    git('commit', '--quiet', '-m', f'ci: check {report["commit"][:12]}')
    tree = git('rev-parse', 'HEAD^{tree}')

    def newest(attempt=1):
        """The run of the pushed commit; it appears some seconds after the push or the new try."""
        asked = time.time()
        while True:
            found = json.loads(api(f'actions/runs?head_sha={read(pushed)["commit"]}', '--jq', f'[.workflow_runs[] | {state}]'))
            if found and found[0]['run_attempt'] >= attempt:
                return found[0]
            if time.time() > asked + START:
                raise Refused('GitHub did not start the checks. Is Actions still on, and are free minutes left?')
            time.sleep(5)

    if not pushed.exists() or read(pushed)['tree'] != tree:
        # Not a branch: upstream's own workflows start for branches and tags.
        run(['git', '-C', src, 'push', '--quiet', '--force', cfg['patchRemote'], f'{report["commit"]}:refs/checks/source'], timeout=left())
        git('push', '--quiet', '--force', cfg['patchRemote'], 'HEAD:refs/heads/ci/checks')
        save(pushed, {'tree': tree, 'commit': git('rev-parse', 'HEAD')})
        found = newest()
    else:
        found = newest()
        if found['status'] == 'completed' and found['conclusion'] != 'success':
            api(f'actions/runs/{found["id"]}/rerun-failed-jobs', '-X', 'POST')
            found = newest(found['run_attempt'] + 1)
    begun = time.time()
    log(f'The checks run at {found["html_url"]}')
    while found['status'] != 'completed' and time.time() < limit - 45:  # the rest is for the cancellation
        time.sleep(15)
        try:
            found = json.loads(api(f'actions/runs/{found["id"]}', '--jq', state))
        except Stop as error:  # it goes on without us
            log(str(error))
        if found['status'] == 'queued' and time.time() > begun + START:
            break
    jobs = json.loads(api(f'actions/runs/{found["id"]}/jobs?per_page=100', '--jq',
                          '[.jobs[] | {id, name, status, conclusion, runner_id}]'))
    notes = lambda j: api(f'check-runs/{j["id"]}/annotations', '--jq', '.[] | select(.annotation_level == "failure") | .message')
    without = [j for j in jobs if not j['runner_id'] and j['conclusion'] != 'success']  # these got no machine
    if len(without) == len(jobs) or any(j['conclusion'] == 'failure' for j in without):
        if found['status'] != 'completed':
            api(f'actions/runs/{found["id"]}/cancel', '-X', 'POST')
        raise Refused(f'GitHub did not start the checks, {found["html_url"]}\n' + (notes(without[0]) if jobs else ''))
    if found['status'] != 'completed':
        api(f'actions/runs/{found["id"]}/cancel', '-X', 'POST')
        raise Fault(f'The checks were not finished after {CHECKS // 60} minutes: '
                    + ', '.join(j['name'] for j in jobs if j['status'] != 'completed') + f'\n{found["html_url"]}')
    shutil.rmtree(results, ignore_errors=True)
    if int(api(f'actions/runs/{found["id"]}/artifacts', '--jq', '.total_count')):
        run(['gh', 'run', 'download', found['id'], '-R', repository, '-D', results], env=env, timeout=left())
    judge(report, results, found['html_url'], {j['name']: lambda j=j: f"{j['conclusion']}: {notes(j)}" for j in jobs if j['conclusion'] != 'success'})


def check_here(cfg, src, job, target, report):
    """The same parts on our own computers. A part that passed for the same files is not run again."""
    own = {c['name']: c for c in cfg['computers']}
    entries = [{**{k: v for k, v in own[c['name']].items() if k in ('ssh', 'repo')}, **c} for c in cfg['ownChecks']]
    out = job / 'outputs/checks' / report['commit'][:12] / 'own'
    parts = re.search(r'^ +part: \[(.+)\]$', (HERE / 'weekly-checks/checks.yml').read_text(), re.M)[1].split(', ')
    parts = [p for p in parts if not p.startswith('tests')] + [f'tests {n + 1}/{own_checks.SHARES}' for n in range(own_checks.SHARES)]

    def folder(name):
        return remote_job(own[name], 'T3 weekly update checks') if own[name].get('ssh') else job

    where, missing = own_checks.check(entries, folder, src, report['commit'], target, parts, out,
                                       state_of(cfg) / 'checks', time.time() + CHECKS, log)
    log(f'The checks ran on {where}')
    judge(report, out / 'results', where, {part: lambda cause=cause: cause for part, cause in missing.items()})


def judge(report, results, where, unfinished):
    """Puts the records of all parts into the report; stops when one did not pass. `unfinished` holds each part that failed,
    and what tells why: it counts when the part left no record of a failed check."""
    records = {file: read(file) for file in sorted(results.rglob('*.json'))}
    report['checks'] = {'run': where, 'slowest': max(records.values(), key=lambda r: r['seconds'], default={}).get('part')}
    report['secondTry'] = sorted({name for r in records.values() if r['passed'] for name in r['secondTry']})
    if report['secondTry']:
        log('Failed once and passed when run again alone: ' + ', '.join(report['secondTry']))
    report['notRun'] = sorted({name for r in records.values() for name in r['notRun']})
    if report['notRun']:
        log('Changed test files that vitest does not know: ' + ', '.join(report['notRun']))
    causes, kind = [], Stop
    for file, r in records.items():
        if not r['passed']:
            # Tests had their second try already; another check can still have met a passing problem.
            if r['part'].startswith('tests') or not PASSING.search(r['cause']):
                kind = Fault
            causes.append(f"{r['part']}: vp {r['check']}: {r['cause']}\nAll its output: {file.with_suffix('.log')}")
    named = {r['part'] for r in records.values() if not r['passed']}
    for part, cause in unfinished.items():
        if part not in named:  # over its limit, or its machine was lost
            kind = Fault if kind is Fault else Lost
            causes.append(f'{part}: {cause()}')
    if causes:
        raise kind(f"Upstream's checks failed, {where}\n" + '\n'.join(causes))


def packages(job, ver):
    out = job / 'outputs/runtimes'
    return {'linux': out / f't3-{ver}-linux-x64.tar.gz', 'win': out / f't3-{ver}-win32-x64.zip',
            'desktop': out / f't3-{ver}-win32-x64-desktop.zip'}


def tools(job, src):
    """What the build runs with: the Node that the source pins, its own packages, and caches in the job."""
    node = node26(None, job, required_node(src))
    env = clean_env()
    env.update(PATH=os.pathsep.join([str(Path(node).parent), str(src / 'node_modules/.bin'),
                                     str(Path.home() / '.local/bin'), '/usr/local/bin', '/usr/bin', '/bin']),
               TMPDIR=str(job / 'tmp'), XDG_CACHE_HOME=str(job / 'cache'), npm_config_cache=str(job / 'cache/npm'),
               COREPACK_ENABLE_DOWNLOAD_PROMPT='0', CI='1')
    (job / 'tmp').mkdir(parents=True, exist_ok=True)
    return env


def install_packages(steps, src, env):
    steps('Installing packages', lambda: run(['pnpm', 'install', '--frozen-lockfile'], cwd=src, env=env, timeout=SLOW),
          src / 'node_modules')


def elsewhere(where, src, job, commit, ver, release_tag):
    """The packages and the build on another computer, through its queue, for a day when this one has no room
    (upstream.buildOn: name, ssh, folder, queue with {gb}, and gb, 8 without). It needs only Git, Python and rsync
    there: the commit and these scripts go to `folder`, and the three packages come back. The folder keeps its
    packages and what it finished, so a start after a dropped connection goes on there."""
    host, folder = where['ssh'], where['folder']
    there = shlex.quote(folder)  # this checkout may be shallow, which a new repository refuses unless told
    ssh(host, f'mkdir -p {there}/outputs && git init --quiet {there}/repo && git -C {there}/repo config receive.shallowUpdate true')
    run(['git', '-C', src, 'push', '--quiet', '--force', f'{host}:{folder}/repo', f'{commit}:refs/heads/weekly'], timeout=SLOW)
    run(['rsync', '-a', '--delete', '--exclude=__pycache__', f'{HERE}/', f'{host}:{folder}/release/'])
    queue = [word.format(gb=where.get('gb', 8)) for word in where['queue']]
    build = shlex.join([*queue, 'python3', '-B', f'{folder}/release/weekly.py', '--build-here', folder, commit, ver, release_tag])
    ssh(host, 'bash -o pipefail -c ' + shlex.quote(f'{build} 2>&1 | tee -a {there}/outputs/build.log'),
        timeout=2 * SLOW)  # its queue starts it when that computer has room
    files = packages(job, ver)
    files['linux'].parent.mkdir(parents=True, exist_ok=True)
    run(['rsync', '-a', '--partial', *[f'{host}:{folder}/outputs/runtimes/{file.name}' for file in files.values()],
         f"{files['linux'].parent}/"], timeout=SLOW)


def build_here(job, commit, ver, release_tag):
    """What `elsewhere` starts on the other computer: the packages and the build of this commit, in this folder."""
    src = job / 'repo'
    (job / 'outputs').mkdir(parents=True, exist_ok=True)
    with (job / 'build.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a start after a dropped connection waits for the first and takes what it made
        steps = Steps(job, {'commit': commit, 'version': ver}, {})
        run(['git', '-C', src, 'checkout', '--quiet', '--force', '--detach', commit])
        run(['git', '-C', src, 'clean', '-qfd' if steps.before else '-qfdx', '-e', 'node_modules'])
        env = tools(job, src)
        install_packages(steps, src, env)
        build(steps, src, job, env, ver, release_tag)


def build(steps, src, job, env, ver, release_tag):
    """Upstream's own release steps (release.yml, release-desktop.yml) for linux-x64 and win32-x64."""
    out, official = job / 'outputs/runtimes', job / 'downloads/official'
    # Every start resets the tree to the commit, so these two are never kept from an earlier one.
    shutil.copyfile(src / '.env.example', src / '.env')  # the public T3 Connect values official builds bake in
    run(['node', 'scripts/update-release-package-versions.ts', ver], cwd=src, env=env)

    def server():
        run(['vp', 'run', '--filter', 't3', 'build'], cwd=src, env=env, timeout=SLOW)
        run(['node', 'scripts/apply-web-brand-assets.ts', 'production', 'apps/server/dist/client'], cwd=src, env=env)

    # Our patches do not touch the native resource monitor: take it from upstream's checked release archives.
    monitors = {key: official / f't3-{release_tag[1:]}-{key}/resource-monitor' for key in ('linux-x64', 'win32-x64')}

    def download():
        shutil.rmtree(official, ignore_errors=True)
        official.mkdir(parents=True)
        names = [f't3-{release_tag[1:]}-linux-x64.tar.gz', f't3-{release_tag[1:]}-win32-x64.zip']
        # Public files, so that a computer without a GitHub sign-in can build too; the sums are checked below.
        run(['curl', '-fsSL', '--retry', '3', '--remote-name-all',
             *[f'https://github.com/pingdotgg/t3code/releases/download/{release_tag}/{n}' for n in ('SHA256SUMS', *names)]],
            cwd=official, env=env, timeout=SLOW)
        sums = {line.split()[-1]: line.split()[0] for line in (official / 'SHA256SUMS').read_text().splitlines() if line.strip()}
        run(['sh', '-c', ' && '.join(f'echo "{sums[n]}  {n}" | sha256sum -c -' for n in names)], cwd=official)
        run(['tar', '-xzf', names[0], '-C', official], cwd=official)
        run(['unzip', '-q', names[1], '-d', official], cwd=official)
        for key, monitor in monitors.items():  # since v0.1.18 the Linux archive's folder has no version in its name
            if not monitor.parent.exists():
                (official / f't3-{key}').rename(monitor.parent)

    def pack(platform, monitor):
        # Each build-exe empties dist-exe, so pack each platform right after building it.
        run(['node', 'apps/server/scripts/cli.ts', 'build-exe', '--verbose',
             *(['--target', 'win-x64'] if platform == 'win' else [])], cwd=src, env=env, timeout=SLOW)
        for program in (src / 'apps/server/dist-exe').glob('t3*'):
            unname(program, job)
        run(['node', 'scripts/build-cli-archive.ts', '--platform', platform, '--arch', 'x64', '--version', ver,
             '--resource-monitor-dir', monitor, '--output-dir', out], cwd=src, env=env, timeout=SLOW)
        nameless(archives[platform], job)

    steps('Building the server', server, src / 'apps/server/dist/client')
    steps("Downloading upstream's archives", download, *monitors.values())
    archives = packages(job, ver)
    steps('Building the Linux runtime', lambda: pack('linux', monitors['linux-x64']), archives['linux'])
    steps('Building the Windows runtime', lambda: pack('win', monitors['win32-x64']), archives['win'])
    steps('Starting the Linux archive', lambda: smoke(src, env, archives['linux'], ver))
    steps('Building the Windows desktop app',
          lambda: desktop(src, job, env, ver, monitors['win32-x64'], archives['linux'], archives['desktop']), archives['desktop'])
    return archives


def nameless(file, job):
    """The patches were checked before the build. What a build can add to them is the folder it ran in."""
    show = {'.gz': 'tar -xzOf', '.zip': 'unzip -p'}.get(file.suffix, 'cat')
    if found := run(['sh', '-c', show + ' "$1" | grep -aoF -m 9 -e "$2" -e "$3"', '-', file, Path.home(), job], check=False):
        raise Fault(f'{file.name} names folders of this computer, so it cannot be published:\n' + found)


def unname(program, job):
    """Node writes where its main script was into the program, and shows it only in error texts. Before
    the program is packed and tested, a name of the same length takes the place of the job's folder."""
    folder = os.fsencode(job)
    program.write_bytes(program.read_bytes().replace(folder, b'/t3'.ljust(len(folder), b'_')))


def adapted(src, name, changes):
    """A copy of upstream's script with our changes, beside the original."""
    text = (src / f'scripts/{name}.ts').read_text()
    for theirs, ours in changes:
        if theirs not in text:
            log(f"Upstream's {name} no longer has {theirs}; it runs with what it has now")
        text = text.replace(theirs, ours)
    script = src / f'scripts/{name}.weekly.ts'
    script.write_text(text)
    return script


def smoke(src, env, archive, ver):
    """Upstream's check of the packed archive, on a port of its own and with the time a busy computer needs:
    upstream takes port 47700 when it looks free, so two builds can take it, and waits 30 seconds."""
    script = adapted(src, 'smoke-cli-archive', (('net.findAvailablePort(47700)', 'net.reserveLoopbackPort()'),
                                                ('Duration.seconds(30)', 'Duration.minutes(5)')))
    run(['node', script, '--archive', archive, '--expect-version', ver], cwd=src, env=env, timeout=SLOW)


def desktop(src, job, env, ver, monitor, wsl_runtime, archive):
    """The Windows desktop app of the same commit, as an unpacked folder: `t3w release` swaps it in whole.
    Upstream cross-builds it on Linux too; its installer would add only registry entries we keep."""
    reuse = src / 'native/resource-monitor/target/x86_64-pc-windows-msvc/release'
    reuse.mkdir(parents=True, exist_ok=True)
    shutil.copy2(next(monitor.rglob('*.exe')), reuse)
    run(['vp', 'run', '--filter', '@t3tools/desktop', 'build'], cwd=src, env=env, timeout=SLOW)
    # pnpm's notes about its last install name the job's folder and the folder of its store; upstream leaves them out of
    # its other archives.
    globs = 'ignore: resolveWindowsServerAsarIgnoreGlobs(input.arch)'
    notes = '"**/node_modules/.pnpm-workspace-state-v1.json", "**/node_modules/.modules.yaml"'
    script = adapted(src, 'build-desktop-artifact', ((globs, globs.replace('resolve', f'[{notes}, ...resolve') + ']'),))
    run(['node', script, '--platform', 'win', '--target', 'dir', '--arch', 'x64',
         '--build-version', ver, '--skip-build', '--wsl-runtime', wsl_runtime, '--output-dir', job / 'outputs/desktop'],
        cwd=src, env={**env, 'T3CODE_DESKTOP_REUSE_RESOURCE_MONITOR': 'true'}, timeout=SLOW)
    archive.unlink(missing_ok=True)  # zip would add to one that an earlier try left
    run(['zip', '-qr1', archive, '.'], cwd=job / 'outputs/desktop/win-unpacked')
    shutil.rmtree(job / 'outputs/desktop')
    nameless(archive, job)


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
    # The snapshot becomes the trial's database: an input copy is only for `trial verify`, which this check
    # does not run, and three copies of a database of 7 GB did not fit beside the other work on the disk.
    run([*TRIAL, 'prepare', '--job', job, '--source-home', source, '--take-source', '--runtime', runtime,
         '--port', port], timeout=3600)
    config = read(job / 'trial/trial.json')
    if carry_over:
        room(job, size, 'the V2 copy')
        # Until the computers switch, the copy is the fork's database, which stock upstream refuses.
        # Prepare its V2 copy as the switch will: upstream's own snapshot, then the carry-over SQL.
        log('Preparing the trial copy with ' + carry_over.name)
        carry(Path(config['home']) / 'userdata', carry_over.read_text())
    try:
        started = run([*TRIAL, 'start', '--job', job], timeout=READY_SECONDS + 300)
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
              + (f' --carry-over {carry_over.name}' if carry_over else ''), timeout=READY_SECONDS + 1500, check=False)
    report['windows'] = {'host': host, 'job': root, 'output': out[-3000:]}
    if '"healthy": true' not in out:
        raise Stop(f'The Windows runtime did not start on {host} (job {root}):\n' + out[-1500:])


def install(cfg, job, names, dry_run, switch_at=None, settings=None):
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
            archives, runtimes, dry_run, {'job': str(job)}, switch_at, settings)
    log(f'Installed {ver} on {", ".join(names)}' if not dry_run else 'Dry run passed')


def release(cfg, archives, runtimes, dry_run, report, switch_at=None, settings=None):
    """`t3w release` with the checked runtime on each computer, in order; stop at the first failure.
    `settings` is a file with the settings every computer gets while its T3 is stopped."""
    extra = ['--ready-seconds', str(READY_SECONDS), *(['--dry-run'] if dry_run else []),
             *(['--switch-at', switch_at] if switch_at else [])]
    merged = [settings.resolve()] if settings else []  # on the other computers it lies in the release's job, under this name
    report['release'] = []
    for computer in cfg['computers']:
        name = computer['name']
        if not computer.get('ssh'):
            run([sys.executable, HERE / 'release.py', '--line', 'v2', '--prebuilt-runtime', runtimes['linux'],
                 '--job', report['job'], *extra, *(['--merge-settings', merged[0]] if merged else [])],
                timeout=7200)
        elif not computer.get('windows'):
            root = remote_job(computer, 'T3 weekly update release')
            copy([archives['linux'], runtimes['linux'] / 'package.json', *merged], f'{computer["ssh"]}:{root}/')
            folder = runtimes['linux'].name
            ssh(computer['ssh'], f'cd {root} && tar -xzf {archives["linux"].name} && mv package.json {folder}/ && '
                f'node ~/t3-workflows/bin/t3w.mjs release --line v2 --prebuilt-runtime {root}/{folder} --job {root} '
                + ' '.join(extra + [f'--merge-settings {root}/{f.name}' for f in merged]), timeout=7200)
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
                              f' "%~dp0{runtimes["win"].name}" --desktop-build "%~dp0desktop" --job "{root}" {" ".join(extra)}'
                              + ''.join(f' --merge-settings "%~dp0{f.name}"' for f in merged) +
                              ' > release.log 2>&1\r\n'
                              # A digit right before >> would name a handle; the space keeps it text.
                              'echo exit=%ERRORLEVEL% >> release.log\r\n')
            copy([script, HERE / 'weekly-release.ps1', runtimes['win'] / 'package.json', *merged], f'{host}:{remote}/')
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


def as_owner(owner):
    """The environment in which gh works with that account, whichever one is active."""
    token = subprocess.run(['gh', 'auth', 'token', '--user', owner], capture_output=True, text=True, check=True).stdout.strip()
    return {**os.environ, 'GH_TOKEN': token}


BRANCH_FOLDERS = ('companion', 'storage', 'queue')  # what `main` takes from the branch companion, without tests and notes


def publish(cfg, job):
    """The build in this job becomes the newest release; `main` gets today's companion, storage, queue and this package."""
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
    git('rm', '-rq', '--ignore-unmatch', *BRANCH_FOLDERS, 'workflows')
    there = [name for name in BRANCH_FOLDERS if git('ls-tree', 'FETCH_HEAD', name)]
    run(['sh', '-c', 'main=$1; package=$2; shift 2; git -C "$main" archive FETCH_HEAD "$@" ":!*.test.mjs" ":!*.md" ":!*/tests/*" | '
         'tar -xC "$main" && git -C "$package" archive --prefix=workflows/ HEAD | tar -xC "$main"', '-', main, HERE.parent, *there])
    git('add', '-A')
    for file in sorted(files.iterdir()):
        nameless(file, job)
    if git('status', '--porcelain'):
        git('commit', '--quiet', '-m', f'chore: companion and t3w for T3 {ver}')
        run(['node', HERE.parent / 'bin/check-private.mjs', main, 'origin/main..HEAD'])
        git('push', '--quiet', 'origin', 'HEAD:main')
    env = as_owner(owner)
    tag = 't3-' + ver.replace('+', '-')
    if tag not in run(['gh', 'release', 'list', '-R', repository], env=env).split():
        run(['gh', 'release', 'create', tag, *sorted(files.iterdir()), '-R', repository, '--target', 'main', '--latest',
             '--title', f'T3 {ver}', '--notes', 'Install or update with the command in the README.'],
            env=env, timeout=7200)
    log(f'Published {ver} on {repository}')


def record(state, job):
    """A build published by hand counts as passed when its job finished every check: the next run must not build it again."""
    file = job / 'outputs/steps.json'
    steps = read(file) if file.exists() else {'done': {}}
    if set(PASSED) <= set(steps['done']):
        save(state / 'weekly.json', {**steps['report'], 'job': str(job), 'passed': [steps['commits']],
                                     'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'published': True})


def notify(title, message):
    sent = subprocess.run(['notify-send', '--urgency=critical', '--app-name=T3 weekly update', title, message[:900]])
    log(f'notify-send exit {sent.returncode}: {title}')


def update(args, cfg, state, report):
    _, os.environ['GIT_COMMITTER_NAME'], os.environ['GIT_COMMITTER_EMAIL'] = owner_of(cfg)  # of the rebased patches
    checkout = Path(os.path.expanduser(cfg['checkout']))
    git = lambda *a: run(['git', '-C', checkout, *a])
    remote, patch_remote = cfg.get('remote', 'upstream'), cfg['patchRemote']
    again = functools.partial(retry, report)
    again("Fetching upstream's releases", lambda: git('fetch', '--quiet', '--tags', remote))
    release_tag = again("Reading upstream's newest release", lambda: run(
        ['gh', 'api', f'repos/{cfg.get("repository", "pingdotgg/t3code")}/releases/latest', '--jq', '.tag_name']))
    target_name = args.onto or release_tag
    report['target'] = target_name
    target = git('rev-parse', f'{target_name}^{{commit}}')
    parts = again('Reading our patches', lambda: branches(git, patch_remote, cfg.get('series', ['patches/v*'])))
    names = ', '.join(f"{p['branch']} ({p['head'][:10]} on {p['base']})" for p in parts)
    report.update(targetCommit=target, series=[{k: p[k] for k in ('branch', 'base', 'head')} for p in parts])
    key = {'target': target, 'series': [p['head'] for p in parts]}
    passed_file, job_file = state / 'weekly.json', state / 'weekly-job.json'
    last = read(passed_file) if passed_file.exists() else {}
    if args.quick and last.get('target') != target_name:
        raise Stop(f'--quick is for our own changes on {last.get("target")}, which passed in full; {target_name} needs a full run')
    if not args.force and key in last.get('passed', []):
        log(f'Already passed: {names} on {target_name}.')
        if last.get('published') is False:
            report['job'] = last['job']
            again('Publishing', lambda: publish(cfg, Path(last['job'])))
            save(passed_file, {**last, 'published': True})
        return False
    for p in parts:
        if not args.onto and version(p['base']) > version(target_name):
            raise Stop(f"{p['branch']} is based on {p['base']}, newer than the newest stable release {target_name}")
    # The job of a run that did not pass is taken again: it has the finished steps, or at least the packages.
    job = Path(args.job or (read(job_file)['job'] if job_file.exists() else state / 'none'))
    if not args.job and not (job / 'repo').exists():
        create = ['workenv', 'job', '--session', str(uuid.uuid4()), '--cwd', checkout, '--format', 'json',
                  '--name', 'T3 weekly upstream update', '--summary', 'One run of the weekly T3 upstream update.',
                  '--description', 'Created by the t3-workflows weekly upstream update: the rebased patch series, its '
                  'build, the Linux and Windows runtimes and the trial on a copy of real data. Nothing in it is '
                  'needed after the run.', '--issue', 'none']
        out = again('Creating the job', lambda: run(create))
        job = Path(json.loads(out[out.index('{'):])['root'])
    report['job'] = str(job)
    save(job_file, {'job': str(job)})
    log(f'Job {job}: {names} onto {target_name} ({target[:10]})')
    # workenv gives each job a worktree of the checkout; a job without one gets its own.
    src = job / 'repo'
    steps = Steps(job, key, report)

    def patches():
        if src.exists():
            run(['git', '-C', src, 'rebase', '--quit'], check=False)  # one that an earlier try left unfinished
            run(['git', '-C', src, 'checkout', '--quiet', '--force', '--detach', target])
            run(['git', '-C', src, 'clean', '-qfdx', '-e', 'node_modules'])
        else:
            git('worktree', 'add', '--detach', src, target)
        rebase(src, parts, target, target_name, report)
        report['commit'] = run(['git', '-C', src, 'rev-parse', 'HEAD'])

    def finish():
        steps.file.unlink()
        job_file.unlink()

    try:
        steps('Applying our patches', patches, src)
        # The commit alone decides what is built: undo whatever an earlier start or a person changed in the tree.
        again('Resetting the tree', lambda: run(
            ['git', '-C', src, 'checkout', '--quiet', '--force', '--detach', report['commit']]), src)
        run(['git', '-C', src, 'clean', '-qfd'])
        # Peak need: the build (~6 GiB) and three copies of the compacted database for the trial. When the disk
        # is short, workenv moves older idle jobs to another computer, which can take an hour or more.
        there = cfg.get('buildOn')  # the computer that builds when this one has no room: see `elsewhere`
        steps('Making room on the disk', lambda: run(
            ['workenv', 'capacity', '--disk', str(cfg.get('diskGiB', 45)), '--ram', '2' if there else '8'],
            cwd=job, timeout=3 * 3600))
        # Named after upstream's version and our commit: the runtime folder must differ from a stock
        # install of the same version and from last week's patches on it.
        # The upstream release this build is of: --onto a stable tag builds that release, with its own resource monitor.
        base_release = target_name if re.fullmatch(r'v\d+\.\d+\.\d+', target_name) else release_tag
        ver = base_release[1:] + '+custom.' + report['commit'][:12]
        if not there:
            env = tools(job, src)
            install_packages(steps, src, env)
        carry_over = None
        if cfg.get('carryOver'):  # "BRANCH:PATH" of the switch's preparation SQL on the patch remote
            branch, file = cfg['carryOver'].split(':', 1)
            git('fetch', '--quiet', patch_remote, f'refs/heads/{branch}')
            carry_over = job / 'outputs/carry-over.sql'
            carry_over.write_text(git('show', f'FETCH_HEAD:{file}') + '\n')
        if not args.quick:
            steps(CHECKED, lambda: check(cfg, src, job, target, report))
        if there:
            report['builtOn'], archives = there['name'], packages(job, ver)
            steps(f"Building on {there['name']}",
                  lambda: elsewhere(there, src, job, report['commit'], ver, base_release), *archives.values())
        else:
            archives = build(steps, src, job, env, ver, base_release)
        manifest = {'name': 't3', 'version': ver, 'sourceCommit': report['commit'], 'line': 'v2', 'protocol': 2,
                    'upstream': target_name, 'series': report.get('rebased', report['patches'])}
        runtimes = {'linux': runtime_dir(archives['linux'], job / 'outputs/linux', manifest)}
        # A quick build must leave the database as it is; `t3w release` goes back when the ledger differs.
        manifest['migrations'] = (ledger(Path.home() / '.t3/userdata/statev2.sqlite') if args.quick else steps(
            TRIED_LINUX, lambda: trial(job, runtimes['linux'], report, carry_over)))
        save(runtimes['linux'] / 'package.json', manifest)
        if not args.quick:
            steps(TRIED_WINDOWS,
                  lambda: windows(cfg['windows'], archives['win'], ver, report, carry_over))
        runtimes['win'] = job / 'outputs/win' / archives['win'].stem
        shutil.rmtree(job / 'outputs/win', ignore_errors=True)
        (runtimes['win']).mkdir(parents=True)
        save(runtimes['win'] / 'package.json', manifest)
        if args.quick:  # not recorded as passed: the next weekly run checks it in full
            finish()
            log(f"Built without the full checks: {names} on {target_name} as {report['commit'][:12]}")
            return True
        first = parts[0]
        if not args.onto and first['versioned'] and first['base'] != target_name:
            pushed = first['branch'][:-len(first['base'])] + target_name
            again('Pushing the rebased patches', lambda: run(
                ['git', '-C', src, 'push', patch_remote, f"{report['firstTip']}:refs/heads/{pushed}"]))
            report['pushed'] = pushed
        passed = [key]
        if report.get('pushed'):  # the pushed branch is next week's series; it holds exactly what passed
            passed.append({'target': target, 'series': [report['firstTip'], *[p['head'] for p in parts[1:]]]})
        report.update(passed=passed, at=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
        if not args.onto:
            report['published'] = False
        save(passed_file, report)
        finish()
        (state / 'weekly-failed.json').unlink(missing_ok=True)
        log(f"Passed: {names} on {target_name} as {report['commit'][:12]}")
        if not args.onto:
            again('Publishing', lambda: publish(cfg, job))
            save(passed_file, {**report, 'published': True})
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
    p.add_argument('--switch-at', metavar='HH:MM', help='With --install: copy and prepare now, restart T3 at this time today')
    p.add_argument('--settings', type=Path, metavar='FILE',
                   help='With --install: JSON object written into settings.json of each computer while its T3 is stopped')
    p.add_argument('--publish', type=Path, metavar='JOB', help='Only publish the build in this job for other people')
    p.add_argument('--check', nargs=2, metavar=('COMMIT', 'BASE'),
                   help="Only run the checks of this commit on our own computers, in the job --job names; the checkout has both")
    p.add_argument('--dry-run', action='store_true', help='With --install: only print the release steps')
    p.add_argument('--build-here', nargs=4, metavar=('FOLDER', 'COMMIT', 'VERSION', 'RELEASE'),
                   help='Only the packages and the build of this commit in FOLDER/repo: what upstream.buildOn starts there')
    args = p.parse_args()
    if args.build_here:  # on a computer that has no configuration of ours
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            return build_here(Path(args.build_here[0]), *args.build_here[1:])
        except Stop as error:
            sys.exit(str(error))
    cfg = read(CONFIG)['upstream']
    state = state_of(cfg)
    state.mkdir(parents=True, exist_ok=True)
    if args.check:
        if not args.job:
            p.error('--check needs --job JOB')
        src = Path(os.path.expanduser(cfg['checkout']))
        commit, base = (run(['git', '-C', src, 'rev-parse', name + '^{commit}']) for name in args.check)
        report = {'commit': commit}
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            check_here(cfg, src, Path(args.job).resolve(), base, report)
        except Stop as error:
            sys.exit(str(error))
        return print(json.dumps(report, indent=2))
    if args.install or args.publish:
        if args.install and not args.computer:
            p.error('--install needs --computer NAME')
        try:
            if args.install:
                return install(cfg, args.install, args.computer, args.dry_run, args.switch_at, args.settings)
            publish(cfg, args.publish)
            return record(state, args.publish)
        except Stop as error:
            sys.exit(str(error))
    report = {'startedAt': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    with (state / 'weekly.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit('Another weekly update is running')
        # So that a stopped run ends the step it is in, with everything that step started.
        signal.signal(signal.SIGTERM, lambda *_, before=memory_kills(): stop_with_cause(before))
        try:
            update(args, cfg, state, report)
        except Exception as error:
            message = str(error) if isinstance(error, Stop) else traceback.format_exc()
            failed = state / 'weekly-failed.json'
            last = read(failed) if failed.exists() else {}
            # Whoever works on it starts the run again and again: tell once a day about the same release, not every time.
            told = last.get('toldAt', 0) if last.get('target') == report.get('target') else 0
            tell = time.time() - told > 86400
            save(failed, {**report, 'failure': message, 'toldAt': time.time() if tell else told})
            print(f'{message}\nDetails: {failed}. Started again for the same commits, the run goes on after the last '
                  'finished step.', file=sys.stderr, flush=True)
            if tell:
                notify(f'T3 weekly update stopped ({report.get("target", "upstream")})',
                       message + f'\nNothing was changed on any computer. Details: {failed}')
            sys.exit(1)


if __name__ == '__main__':
    main()
