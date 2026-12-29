from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import weekly


class CopyTests(unittest.TestCase):
    """The far computer holds `there` bytes of a 100-byte file; each sftp transfer adds 40 before the link drops."""

    def copy(self, target, there=0, silent=()):
        self.there, self.checks, self.transfers = there, 0, []

        def run(args, **_):
            if args[0] == 'scp':
                raise weekly.Stop('scp: Connection reset')
            command = Path(args[args.index('-b') + 1]).read_text().strip()
            if command.startswith('ls'):
                self.checks += 1
                if self.checks in silent:
                    raise weekly.Stop('Connection timed out')
                if not self.there:
                    raise weekly.Stop("Can't ls: not found")
                return f'-rw------- ? 0 0 {self.there} Dec 21 18:48 file'
            self.transfers.append(command.replace(str(self.file), 'FILE'))
            self.there = min(100, (self.there if command.startswith('reput') else 0) + 40)
            if self.there < 100:
                raise weekly.Stop('Connection reset')
            return ''

        with tempfile.TemporaryDirectory() as folder, patch.object(weekly, 'run', run), \
                patch.object(weekly.time, 'sleep'):
            self.file = Path(folder) / 'runtime.zip'
            self.file.write_bytes(b'x' * 100)
            weekly.copy([self.file], target)

    def test_a_dropped_copy_goes_on_where_it_stopped(self):
        self.copy('minibox:C:/job/runtime.zip', there=30)
        self.assertEqual(self.transfers, ['reput "FILE" "/C:/job/runtime.zip"'] * 2)

    def test_a_copy_that_never_began_starts_from_nothing(self):
        self.copy('laptop:/job/')
        self.assertEqual([t.split()[0] for t in self.transfers], ['put', 'reput', 'reput'])
        self.assertIn('"/job/runtime.zip"', self.transfers[0])

    def test_a_computer_that_does_not_answer_keeps_what_was_copied(self):
        self.copy('laptop:/job/', there=30, silent=(1, 3))
        self.assertEqual([t.split()[0] for t in self.transfers], ['reput', 'reput'])

    def test_a_copy_that_gets_nowhere_stops_the_install(self):
        with self.assertRaises(weekly.Stop):
            self.copy('laptop:/job/', silent=range(1, 100))
        self.assertEqual(self.transfers, [])


# Stands in for every program a run starts, except git and the archivers: writes down each call and does the
# little that later steps need. "faults" holds [part of a call, output, times left] and "tests" the coming
# results of each test file; both are used up as the calls come.
TOOL = '''#!/usr/bin/env python3
import fcntl, json, os, subprocess, sys, tarfile, zipfile
from pathlib import Path
lab, me, args = Path(LAB), Path(sys.argv[0]).name, sys.argv[1:]
call = ' '.join([me, *args])
with (lab / 'calls').open('a') as calls:
    calls.write(call + chr(10))
if me == 'notify-send':
    sys.exit()
def pop(name, change):
    file = lab / name
    with (lab / 'pop.lock').open('w') as lock:  # our own computers run several parts at the same time
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(file.read_text())
        result = change(state)
        file.write_text(json.dumps(state))
    return result
def fault(faults):
    for f in faults:
        if f[0] in call and f[2]:
            f[2] -= 1
            return f[1]
if text := pop('faults', fault):
    sys.exit(print(text) or 1)
option = lambda name: args[args.index(name) + 1]
def bundle(path, folder):
    path.parent.mkdir(parents=True, exist_ok=True)
    program = Path('apps/server/dist-exe/t3')
    (lab / 'monitor.exe').write_text(program.read_text() if program.exists() else 'x')
    add = (lambda b: b.add(lab / 'monitor.exe', folder + '/resource-monitor/monitor.exe')) if path.suffix == '.gz' else (
        lambda b: b.write(lab / 'monitor.exe', folder + '/resource-monitor/monitor.exe'))
    with (tarfile.open(path, 'w:gz') if path.suffix == '.gz' else zipfile.ZipFile(path, 'w')) as b:
        add(b)
def check_changed(src, env):
    return any([subprocess.call(['vp', *c], cwd=src, env=env, stdout=subprocess.DEVNULL) for c in (
        ['exec', 'effect-tsgo', 'vp', 'check', '--no-fmt'], ['run', 'new:check'],
        ['test', 'run', *sorted(p.name for p in Path(src).glob('*.test.ts'))])])
def github(again):
    """Runs the pushed jobs one after the other, each with the real vp of the pushed branch."""
    hub, ours = lab / 'github', lab / 'ours'
    if (lab / 'refused').exists():
        hub.mkdir(exist_ok=True)
        return (hub / 'jobs').write_text(json.dumps({'types': 'failure', 'knip': 'failure'}))
    jobs = json.loads((hub / 'jobs').read_text()) if again else {}
    for name, ref in (('branch', 'ci/checks'), ('src', 'refs/checks/source')):
        subprocess.run(['rm', '-rf', hub / name])
        (hub / name).mkdir(parents=True)
        subprocess.run(f'git -C {ours} archive {ref} | tar -x -C {hub / name}', shell=True, check=True)
    workflow = (hub / 'branch/.github/workflows/checks.yml').read_text()
    (hub / 'workflow').write_text(workflow)
    for i, part in enumerate(workflow.split('part: [')[1].split(']')[0].split(', ')):
        if jobs.get(part) == 'success':
            continue
        global call
        call, results = 'job ' + part, hub / f'results/results-{i}'
        subprocess.run(['rm', '-rf', results])
        if pop('faults', fault):
            jobs[part] = 'failure'
            continue
        results.mkdir(parents=True)
        env = {**os.environ, 'CHECK_PART': part, 'CHECK_RESULTS': str(results), 'CHECK_VP': str(lab / 'tools/vp'),
               'PATH': f"{hub / 'branch'}:{os.environ['PATH']}"}
        jobs[part] = 'failure' if check_changed(hub / 'src', env) else 'success'
    (hub / 'jobs').write_text(json.dumps(jobs))
if me == 'ssh' and 'laptop' in args:  # the other computer is this one, with a home of its own
    far = ' '.join(args[args.index('laptop') + 1:])
    sys.exit(subprocess.call(far, shell=True, env={**os.environ, 'HOME': str(lab / 'home')}))
elif me == 'node' and args == ['--version']:
    print('v26.8.2')
elif me == 'gh' and '/actions/runs' in call or 'check-runs' in call:
    said, hub = sys.stdout, lab / 'github'
    sys.stdout = sys.stderr
    if 'head_sha=' in call or 'rerun-failed-jobs' in call:
        sha = call.split('head_sha=')[1].split()[0] if 'head_sha=' in call else (hub / 'sha').read_text()
        new = not (hub / 'sha').exists() or (hub / 'sha').read_text() != sha
        if new or 'rerun' in call:
            asked = call
            github(not new)
            call = asked
            (hub / 'sha').write_text(sha)
            (hub / 'attempt').write_text(str(1 if new else int((hub / 'attempt').read_text()) + 1))
    jobs = json.loads((hub / 'jobs').read_text())
    run = {'id': 7, 'status': 'in_progress' if (lab / 'slow').exists() else 'completed', 'html_url': 'https://github.example/7',
           'conclusion': 'success' if set(jobs.values()) == {'success'} else 'failure', 'run_attempt': int((hub / 'attempt').read_text())}
    sys.stdout = said
    refused = (lab / 'refused').exists()
    print(('The job was not started because' if refused else 'The runner has received a shutdown signal') if 'check-runs' in call else
          json.dumps([{'id': 1, 'name': n, 'status': run['status'], 'conclusion': c, 'runner_id': int(not refused)} for n, c in jobs.items()]) if '/jobs' in call else
          len(list((hub / 'results').iterdir())) if '/artifacts' in call else json.dumps([run] if 'head_sha=' in call else run))
elif call.startswith('gh run download'):
    subprocess.run(['cp', '-r', lab / 'github/results', option('-D')], check=True)
elif call.startswith('gh auth'):
    print('token')
elif call.startswith('gh api'):
    print('v0.1.2')
elif me == 'curl':
    out = Path('.')
    names = ['t3-0.1.2-linux-x64.tar.gz', 't3-0.1.2-win32-x64.zip']
    for name in names:
        # as upstream packs them since v0.1.18: the Linux folder has no version in its name
        bundle(out / name, 't3-linux-x64' if name.endswith('.tar.gz') else name.split('.zip')[0])
    sums = subprocess.run(['sha256sum', *names], cwd=out, capture_output=True, text=True).stdout
    (out / 'SHA256SUMS').write_text(sums)
elif call.startswith('workenv job') or 'workenv job' in call:
    job = lab / ('job' + str(len(list(lab.glob('job*')))))
    (job / 'outputs').mkdir(parents=True)
    print(json.dumps({'root': str(job)}))
elif 'windows_check' in call:
    print('"healthy": true')
elif 'scripts/check-changed.ts' in call:
    sys.exit(check_changed('.', os.environ))
elif me == 'npx':
    print(lab / 'tools/pnpm')
elif me == 'pnpm':
    Path('node_modules/.bin').mkdir(parents=True, exist_ok=True)
    Path('node_modules/.bin/vp').unlink(missing_ok=True)
    Path('node_modules/.bin/vp').symlink_to(lab / 'tools/vp')
elif call.startswith('vp test run'):
    results = []
    for name in [a for a in args if a.endswith('.test.ts')]:
        status = pop('tests', lambda t: t[name].pop(0) if t.get(name) else 'passed')
        if status == 'not found':
            continue
        results.append({'name': os.path.abspath(name), 'startTime': 0, 'endTime': 1000, 'status': status, 'message': '',
                        'assertionResults': [{'status': status, 'fullName': 'it works', 'failureMessages': [chr(27) + '[31mError' + chr(27) + '[39m: ' + status]}]})
    Path(next(a.split('=', 1)[1] for a in args if a.startswith('--outputFile.json='))).write_text(json.dumps({'testResults': results}))
    sys.exit(any(r['status'] == 'failed' for r in results))
elif call.startswith('vp run --filter t3 '):
    Path('apps/server/dist/client').mkdir(parents=True)
elif 'build-exe' in call:
    Path('apps/server/dist-exe').mkdir(parents=True, exist_ok=True)
    Path('apps/server/dist-exe/t3').write_text(os.path.abspath('apps/server/dist-exe/bin.mjs'))
elif 'build-cli-archive.ts' in call:
    linux = option('--platform') == 'linux'
    name = f"t3-{option('--version')}-" + ('linux-x64' if linux else 'win32-x64')
    bundle(Path(option('--output-dir')) / (name + ('.tar.gz' if linux else '.zip')), name)
elif 'build-desktop-artifact' in call:
    (lab / 'desktop').write_text(Path(args[0]).read_text())
    (Path(option('--output-dir')) / 'win-unpacked').mkdir(parents=True)
    (Path(option('--output-dir')) / 'win-unpacked/app').write_text('x')
elif 'smoke-cli-archive' in call:
    (lab / 'smoke').write_text(Path(args[0]).read_text())
'''

DESKTOP = 'ignore: resolveWindowsServerAsarIgnoreGlobs(input.arch),'
SMOKE = 'const port = yield* net.findAvailablePort(47700); wait(Duration.seconds(30));'
LOCK = "fatal: Unable to create '/other/.git/index.lock': File exists."
OFFLINE = 'ssh: connect to host minibox port 22: Connection timed out'


class RunTests(unittest.TestCase):
    """Whole runs on small repositories, with a faked failure in one step."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lab = lab = Path(folder.name)
        (lab / 'tools').mkdir()
        (lab / 'tools/node').write_text(TOOL.replace('LAB', repr(str(lab)), 1))
        (lab / 'tools/node').chmod(0o755)
        for name in ('gh', 'curl', 'pnpm', 'workenv', 'vp', 'ssh', 'scp', 'notify-send'):
            (lab / 'tools' / name).symlink_to('node')
        self.plan([], {})
        self.up, self.ours = lab / 'upstream', lab / 'ours'
        self.commit(self.up, 'chore: release', {
            'package.json': '{"engines": {"node": "26.8.2"}, "packageManager": "pnpm@1.0.0"}', '.env.example': '', '.gitignore': 'node_modules\ndist\n.env\n',
            'scripts/smoke-cli-archive.ts': SMOKE, 'scripts/build-desktop-artifact.ts': DESKTOP, 'a.test.ts': '', 'b.browser.test.ts': '', 'server.ts': 'one'}, 'v0.1.1')
        subprocess.run(['git', 'clone', '-q', '-b', 'patches/v0.1.1', self.up, self.ours], check=True)
        self.commit(self.ours, 'feat: first', {'first.ts': ''})
        self.commit(self.ours, 'feat: second', {'second.ts': ''})
        self.commit(self.up, 'feat: upstream news', {'news.ts': ''}, 'v0.1.2')
        self.checkout = lab / 'checkout'
        subprocess.run(['git', 'clone', '-q', '-o', 'upstream', self.up, self.checkout], check=True)
        (lab / 'config.json').write_text(json.dumps({'upstream': {
            'checkout': str(self.checkout), 'patchRemote': str(self.ours), 'stateDirectory': str(lab / 'state'),
            'series': ['patches/v*'], 'windows': {'ssh': 'minibox', 'repo': 'C:/t3'}}}))
        self.waits, self.on_wait, self.published = [], lambda: None, []

    def commit(self, repository, message, files, tag=None):
        git = lambda *a: subprocess.run(['git', '-C', repository, '-c', 'user.name=a', '-c', 'user.email=a@example.com', *a],
                                        check=True, capture_output=True)
        if not repository.exists():
            subprocess.run(['git', 'init', '-q', '-b', 'patches/v0.1.1', repository], check=True)
            git('config', 'receive.denyCurrentBranch', 'ignore')
        for name, text in files.items():
            (repository / name).parent.mkdir(parents=True, exist_ok=True)
            (repository / name).write_text(text)
        git('add', '-A')
        git('commit', '-qm', message)
        if tag:
            git('tag', tag)

    def plan(self, faults, tests):
        (self.lab / 'faults').write_text(json.dumps(faults))
        (self.lab / 'tests').write_text(json.dumps(tests))

    def weekly(self, *args):
        """One start of the run: its exit code and the calls it made."""
        (self.lab / 'calls').write_text('')

        def sleep(seconds, sleep=time.sleep):
            if seconds < 1:  # subprocess's own, while it waits for a program
                return sleep(seconds)
            self.waits.append(seconds)
            self.on_wait()

        def publish(cfg, job):
            self.published.append(job)
            if text := self.published_fault:
                raise weekly.Stop(text)

        with patch.object(sys, 'argv', ['weekly.py', *args]), patch.object(weekly, 'CONFIG', self.lab / 'config.json'), \
                patch.dict(os.environ, {'PATH': f"{self.lab / 'tools'}:{os.environ['PATH']}"}), \
                patch.object(weekly, 'node26', lambda *_: str(self.lab / 'tools/node')), \
                patch.object(weekly, 'trial', lambda *_: [[1, 'first']]), patch.object(weekly, 'publish', publish), \
                patch.object(weekly.time, 'sleep', sleep), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            try:
                weekly.main()
                code = 0
            except SystemExit as stop:
                code = stop.code
        return code, (self.lab / 'calls').read_text().splitlines()

    published_fault = None

    def state(self, name):
        return json.loads((self.lab / 'state' / name).read_text())

    def count(self, calls, part):
        return sum(part in call for call in calls)

    def lock_during_rebase(self):
        """Another git takes the index of the run's worktree while the first patch is applied."""
        hook = self.checkout / '.git/hooks/post-checkout'
        hook.write_text(f'''#!/bin/sh
folder=$(git rev-parse --absolute-git-dir)
[ -d "$folder/rebase-merge" ] && [ ! -e {self.lab}/locked ] && touch "$folder/index.lock" {self.lab}/locked
exit 0
''')
        hook.chmod(0o755)
        return self.checkout / '.git/worktrees/repo/index.lock'

    def test_a_run_passes_without_a_fault(self):
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, len(self.published)), (0, [], 1))
        self.assertEqual(self.count(calls, 'notify-send'), 0)
        self.assertEqual(self.state('weekly.json')['secondTry'], [])

    def test_the_lock_of_a_killed_git_is_no_conflict_and_goes_away(self):
        self.lock_during_rebase()
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send')), (0, [60], 0))
        passed = self.state('weekly.json')
        self.assertEqual([r['step'] for r in passed['retries']], ['Applying our patches'])
        self.assertEqual([p.split(' ', 1)[1] for p in passed['rebased']], ['feat: first', 'feat: second'])

    def test_a_lock_that_a_process_keeps_is_named_as_the_cause(self):
        lock, held = self.lock_during_rebase(), []
        self.on_wait = lambda: held or held.append(lock.open())
        code, calls = self.weekly()
        held[0].close()
        failure = self.state('weekly-failed.json')
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send')), (1, [60, 300, 900], 1))
        self.assertIn(f"Unable to create '{lock}': File exists", failure['failure'])
        self.assertNotIn('no longer applies', failure['failure'])
        self.assertTrue(lock.exists())

    def test_a_conflict_names_its_patch_and_files_at_once(self):
        self.commit(self.ours, 'feat: third', {'server.ts': 'ours'})
        self.commit(self.up, 'feat: more news', {'server.ts': 'theirs'})
        subprocess.run(['git', '-C', self.up, 'tag', '-f', 'v0.1.2'], check=True, capture_output=True)
        subprocess.run(['git', '-C', self.checkout, 'tag', '-d', 'v0.1.2'], check=True, capture_output=True)
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send')), (1, [], 1))
        self.assertEqual([c['files'] for c in self.state('weekly-failed.json')['conflicts']], [['server.ts']])

    def test_passing_problems_cost_only_a_wait(self):
        self.plan([['gh api', LOCK, 1], ['workenv job --session', "git status timed out after 5 seconds", 1],
                   ['ssh -o', OFFLINE, 2]], {})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send')), (0, [60, 60, 60, 300], 0))
        self.assertEqual(self.count(calls, 'gh run download'), 1)

    def test_a_late_failure_goes_on_after_the_last_finished_step(self):
        self.plan([['ssh -o', OFFLINE, 8]], {})
        code, first = self.weekly()
        self.assertEqual((code, self.count(first, 'notify-send')), (1, 1))
        self.assertIn(OFFLINE, self.state('weekly-failed.json')['failure'])
        source = Path(self.state('weekly-failed.json')['job']) / 'repo'
        (source / 'first.ts').write_text('left by someone')
        code, second = self.weekly()  # still offline: nobody is told twice
        self.assertEqual((code, self.count(second, 'notify-send')), (1, 0))
        code, third = self.weekly()
        self.assertEqual(code, 0)
        self.assertEqual((source / 'first.ts').read_text(), '')
        for calls in (second, third):
            for part in ('workenv job', 'workenv capacity', 'pnpm', 'actions/runs', 'vp ', 'build-', 'smoke-', 'gh release'):
                self.assertEqual(self.count([c for c in calls if not c.startswith('ssh')], part), 0, part)
        self.assertEqual(self.state('weekly.json')['job'], str(source.parent))
        self.assertFalse((self.lab / 'state/weekly-failed.json').exists())

    def test_new_commits_start_from_the_beginning_in_the_same_job(self):
        self.plan([['windows_check.py --archive', 'the runtime exited', 1]], {})
        code, _ = self.weekly()
        self.assertEqual((code, self.waits), (1, []))
        self.commit(self.ours, 'fix: third', {'third.ts': ''})
        code, calls = self.weekly()
        self.assertEqual((code, self.count([c for c in calls if not c.startswith('ssh')], 'workenv job')), (0, 0))
        for part in ('gh run download', 'effect-tsgo', 'vp run --filter t3 build', 'smoke-'):
            self.assertEqual(self.count(calls, part), 1, part)

    def on_our_own(self, *computers):
        """GitHub refuses the jobs, and these computers are there. All are this one, each with a folder of its own; `env`
        stands for a queue that has room at once."""
        (self.lab / 'refused').touch()
        config = json.loads((self.lab / 'config.json').read_text())
        config['upstream'].update(computers=[{'name': c['name']} for c in computers], ownChecks=[
            {'queue': ['env'], 'workers': [8, 5], 'folder': str(self.lab / c['name'])} | c for c in computers])
        (self.lab / 'config.json').write_text(json.dumps(config))
        tools = self.lab / 'home/.local/opt/node-v26.8.2-linux-x64/bin'
        tools.mkdir(parents=True)
        for name in ('node', 'npx'):
            (tools / name).symlink_to(self.lab / 'tools/node')
        home = patch.dict(os.environ, {'HOME': str(self.lab / 'home')})
        home.start()
        self.addCleanup(home.stop)

    def test_when_github_starts_no_jobs_our_own_computers_run_the_same_checks(self):
        self.on_our_own({'name': 'laptop'}, {'name': 'minibox'})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, sorted(self.files_tested(calls))), (0, [], ['a.test.ts', 'b.browser.test.ts']))
        for part in ('vp exec effect-tsgo vp check', 'vp run new:check'):
            self.assertEqual(self.count(calls, part), 1, part)
        passed = self.state('weekly.json')
        self.assertIn('our own computers', passed['checks']['run'])
        self.assertEqual(passed['secondTry'], [])
        self.assertIn('was not started', passed['retries'][0]['cause'])

    def test_without_computers_a_refusal_stops_the_run(self):
        (self.lab / 'refused').touch()
        self.assertEqual((self.weekly()[0], self.waits), (1, []))
        self.assertIn('was not started', self.state('weekly-failed.json')['failure'])

    def test_a_computer_that_is_gone_leaves_its_part_to_the_others(self):
        self.on_our_own({'name': 'laptop', 'queue': ['false']}, {'name': 'minibox'})
        code, calls = self.weekly()
        self.assertEqual((code, len(self.files_tested(calls))), (0, 2))

    def test_a_checkout_that_was_damaged_is_made_again(self):
        self.on_our_own({'name': 'laptop', 'workers': [8]})
        self.plan([], {'a.test.ts': ['failed'] * 4})
        self.assertEqual(self.weekly()[0], 1)
        self.commit(self.ours, 'fix: third', {'third.ts': ''})
        lane = self.lab / 'laptop/lane0'
        self.assertTrue(lane.exists())  # it stays for the next run, which gets only our changes
        (lane / '.git/index.lock').touch()
        code, calls = self.weekly()
        self.assertEqual((code, len(self.files_tested(calls))), (0, 2))

    def test_no_computer_left_ends_the_run_at_once_and_says_why(self):
        self.on_our_own({'name': 'laptop', 'queue': ['sh', '-c', 'echo no memory; exit 3']})
        self.assertEqual((self.weekly()[0], self.waits), (1, []))
        self.assertIn('laptop: worker', self.state('weekly-failed.json')['failure'])
        self.assertIn('exit 3: no memory', self.state('weekly-failed.json')['failure'])

    def test_what_fails_on_our_computers_runs_once_more_alone(self):
        self.on_our_own({'name': 'laptop'})
        self.plan([['effect-tsgo', 'error TS2322: wrong type', 1]], {'a.test.ts': ['failed', 'failed']})
        code, calls = self.weekly()
        self.assertEqual((code, self.state('weekly.json')['secondTry']), (0, ['a.test.ts', 'types: vp exec effect-tsgo vp']))
        self.assertEqual((self.files_tested(calls).count('a.test.ts'), self.count(calls, 'effect-tsgo')), (3, 2))

    def test_what_fails_again_on_our_computers_stops_the_run_and_the_next_repeats_only_that(self):
        self.on_our_own({'name': 'laptop'})
        self.plan([], {'a.test.ts': ['failed'] * 4})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send'), self.count(calls, 'vp run --filter')), (1, [], 1, 0))
        self.assertIn('a.test.ts: it works: Error: failed', self.state('weekly-failed.json')['failure'])
        code, calls = self.weekly()
        self.assertEqual((code, self.count(calls, 'effect-tsgo'), self.files_tested(calls)), (0, 0, ['a.test.ts']))

    def test_what_passed_on_our_computers_counts_for_the_same_files_in_another_commit(self):
        self.on_our_own({'name': 'laptop'})
        git = lambda *args: subprocess.run(['git', '-C', self.checkout, '-c', 'user.name=a', '-c', 'user.email=a@example.com', *args],
                                           capture_output=True, text=True, check=True).stdout.strip()
        base, commits = git('rev-parse', 'HEAD'), []
        self.commit(self.checkout, 'fix: third', {'third.ts': ''})
        for message in ('one', 'two'):
            git('commit', '--amend', '--quiet', '-m', message)
            commits.append(git('rev-parse', 'HEAD'))
        tested = []
        for commit in commits:
            code, calls = self.weekly('--check', commit, base, '--job', str(self.lab / commit))
            tested.append((code, len(self.files_tested(calls))))
        self.assertEqual(tested, [(0, 2), (0, 0)])

    def files_tested(self, calls):
        return [c.split(' --')[0].removeprefix('vp test run ') for c in calls if c.startswith('vp test run')]

    def test_the_checks_run_on_github_with_the_commit_and_its_base(self):
        code, calls = self.weekly()
        self.assertEqual((code, sorted(self.files_tested(calls))), (0, ['a.test.ts', 'b.browser.test.ts']))
        for part in ('vp exec effect-tsgo vp check', 'vp run new:check'):  # each by one job, also one that no part names
            self.assertEqual(self.count(calls, part), 1, part)
        git = lambda *a: subprocess.run(['git', '-C', self.ours, *a], capture_output=True, text=True, check=True).stdout.strip()
        workflow = (self.lab / 'github/workflow').read_text()
        commit = self.state('weekly.json')['commit']
        self.assertEqual(git('rev-parse', 'refs/checks/source'), commit)
        self.assertIn(f"ref: '{commit}'\n          fetch-depth: 3\n", workflow)
        self.assertIn(f"check-changed.ts {git('rev-parse', commit + '~2')} --compact", workflow)
        self.assertEqual(self.state('weekly.json')['checks']['run'], 'https://github.example/7')

    def test_every_job_has_a_limit_that_leaves_time_for_the_result(self):
        workflow = (Path(weekly.__file__).parent / 'weekly-checks/checks.yml').read_text()
        limits = [int(line.split(':')[1]) for line in workflow.splitlines() if 'timeout-minutes:' in line]
        self.assertEqual((limits, weekly.CHECKS), ([12, 10], 15 * 60))

    def test_a_test_that_passes_alone_is_named(self):
        self.plan([], {'b.browser.test.ts': ['failed']})
        code, calls = self.weekly()
        self.assertEqual((code, self.state('weekly.json')['secondTry']), (0, ['b.browser.test.ts']))
        self.assertEqual(self.files_tested(calls).count('b.browser.test.ts'), 2)

    def shim(self, part, args, files, times):
        """What one job of the checks calls in a repository with these files."""
        source, checks, results = self.lab / 'source', self.lab / 'checks', self.lab / 'results'
        if not source.exists():
            self.commit(source, 'feat: files', {name: '' for name in files})
        for folder in (checks, results):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
        shutil.copy(Path(weekly.__file__).parent / 'weekly-checks/vp', checks)
        (checks / 'times.json').write_text(json.dumps(times))
        (self.lab / 'calls').write_text('')
        env = {**os.environ, 'CHECK_PART': part, 'CHECK_RESULTS': str(results), 'CHECK_VP': str(self.lab / 'tools/vp'),
               'PATH': 'unused:' + os.environ['PATH']}
        done = subprocess.run([checks / 'vp', *args], cwd=source, env=env, capture_output=True, text=True)
        return done, (self.lab / 'calls').read_text().splitlines()

    def test_the_shares_hold_every_test_file_once_and_take_about_as_long(self):
        files = [f'{letter}.test.ts' for letter in 'abcdefg']
        shares = [self.files_tested(self.shim(f'tests {i}/3', ['test', 'run', *files], files, {'c.test.ts': 9, 'f.test.ts': 8})[1])[0].split()
                  for i in (1, 2, 3)]
        self.assertEqual(sorted(sum(shares, [])), files)
        self.assertEqual([shares[0], shares[1], len(shares[2])], [['c.test.ts', 'g.test.ts'], ['f.test.ts', 'e.test.ts'], 3])

    def test_the_file_that_needs_most_memory_is_checked_alone(self):
        heavy = 'apps/web/src/components/ChatView.tsx'
        files = [heavy, 'apps/web/src/components/Menu.tsx', 'apps/web/src/main.ts', 'apps/server/a.ts', 'package.json']
        check, name = ['exec', 'effect-tsgo', 'vp', 'check', '--no-fmt'], 'vp exec effect-tsgo vp check --no-fmt '
        for paths, others in (([], 'package.json apps/server apps/web/src/main.ts apps/web/src/components/Menu.tsx'),
                              (['apps/server', 'apps/web/src'], 'apps/server apps/web/src/main.ts apps/web/src/components/Menu.tsx')):
            self.assertEqual(self.shim('types', [*check, *paths], files, {})[1], [name + others])
            self.assertEqual(self.shim('types ChatView', [*check, *paths], files, {})[1], [name + heavy])
        self.assertEqual(self.shim('types ChatView', [*check, 'apps/server'], files, {})[1], [])
        self.assertEqual(self.shim('types', [*check, 'apps/server'], files, {})[1], [name + 'apps/server'])

    def test_a_failed_file_that_the_second_run_does_not_find_has_not_passed(self):
        self.plan([], {'a.test.ts': ['failed', 'not found']})
        code, _ = self.weekly()
        self.assertEqual(code, 1)
        self.assertIn('a.test.ts: did not run', self.state('weekly-failed.json')['failure'])

    def test_a_file_that_vitest_does_not_know_is_named(self):
        self.plan([], {'a.test.ts': ['not found']})
        self.assertEqual((self.weekly()[0], self.state('weekly.json')['notRun']), (0, ['a.test.ts']))

    def test_an_error_outside_the_tests_runs_all_of_them_again(self):
        self.plan([['vp test run a.test.ts', 'Unhandled Error: Failed to connect to the browser session "x"', 1]], {})
        code, calls = self.weekly()
        self.assertEqual((code, self.state('weekly.json')['secondTry']), (0, ['a.test.ts']))

    def test_a_new_start_repeats_only_the_jobs_that_have_not_passed(self):
        self.plan([], {'a.test.ts': ['failed', 'failed', 'failed', 'failed']})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'notify-send'), self.count(calls, 'vp run --filter')), (1, [], 1, 0))
        failure = self.state('weekly-failed.json')['failure']
        self.assertIn('a.test.ts: it works: Error: failed', failure)
        self.assertIn('https://github.example/7', failure)
        code, calls = self.weekly()  # it still stops the run
        self.assertEqual((code, self.count(calls, 'effect-tsgo'), self.files_tested(calls)), (1, 0, ['a.test.ts'] * 2))
        self.commit(self.ours, 'fix: third', {'third.ts': ''})
        code, calls = self.weekly()  # other commits: everything runs again
        self.assertEqual((code, len(self.files_tested(calls))), (0, 2))

    def test_a_check_that_fails_is_not_tried_again(self):
        self.plan([['effect-tsgo', 'error TS2322: wrong type', 1]], {})
        code, _ = self.weekly()
        self.assertEqual((code, self.waits), (1, []))
        self.assertIn('TS2322', self.state('weekly-failed.json')['failure'])

    def test_a_job_that_github_lost_is_repeated_once(self):
        self.plan([['job types', 'x', 1]], {})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, len(self.files_tested(calls))), (0, [30], 2))

    def test_a_job_that_github_lost_twice_stops_the_run(self):
        self.plan([['job knip', 'x', 2]], {})
        code, _ = self.weekly()
        self.assertEqual((code, self.waits), (1, [30]))
        self.assertIn('knip: failure: The runner has received a shutdown signal', self.state('weekly-failed.json')['failure'])

    def test_checks_over_the_limit_are_cancelled_and_named(self):
        (self.lab / 'slow').touch()
        with patch.object(weekly, 'CHECKS', 40):
            code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'actions/runs/7/cancel')), (1, [], 1))
        self.assertIn('not finished after', self.state('weekly-failed.json')['failure'])
        self.assertIn('knip', self.state('weekly-failed.json')['failure'])
        (self.lab / 'slow').unlink()
        code, calls = self.weekly()  # they had passed after all
        self.assertEqual((code, self.files_tested(calls)), (0, []))

    def test_the_archive_check_gets_its_own_port_and_more_time(self):
        self.weekly()
        self.assertEqual((self.lab / 'smoke').read_text(),
                         'const port = yield* net.reserveLoopbackPort(); wait(Duration.minutes(5));')

    def test_the_packages_do_not_name_the_folder_they_were_built_in(self):
        self.weekly()
        job = self.published[0]
        for archive in (job / 'outputs/runtimes').glob('*-x64.*'):
            linux = archive.suffix == '.gz'
            opened = tarfile.open(archive) if linux else zipfile.ZipFile(archive)
            with opened, tempfile.TemporaryDirectory() as folder:
                opened.extractall(folder, **({'filter': 'data'} if linux else {}))
                program = next(Path(folder).rglob('monitor.exe')).read_text()
            self.assertEqual((program[:4], len(program)), ('/t3_', len(f'{job}/repo/apps/server/dist-exe/bin.mjs')))
        self.assertIn('ignore: ["**/node_modules/.pnpm-workspace-state-v1.json", "**/node_modules/.modules.yaml", '
                      '...resolveWindowsServerAsarIgnoreGlobs(input.arch)],', (self.lab / 'desktop').read_text())

    def test_a_package_that_names_its_folder_stops_the_run_before_it_is_tried(self):
        with patch.object(weekly, 'unname', lambda *_: None):
            code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.published), (1, [], []))
        self.assertIn('linux-x64.tar.gz names folders of this computer', self.state('weekly-failed.json')['failure'])
        for part in ('--platform win', 'smoke-', 'windows_check'):
            self.assertEqual(self.count(calls, part), 0, part)
        code, calls = self.weekly()  # with the cause gone it goes on with the packages, not with the checks
        self.assertEqual((code, self.count(calls, 'actions/runs'), len(self.published)), (0, 0, 1))

    def build_on_laptop(self):
        config = json.loads((self.lab / 'config.json').read_text())
        config['upstream']['buildOn'] = {'name': 'laptop', 'ssh': 'laptop', 'folder': str(self.lab / 'far'), 'queue': ['env', 'ASKED={gb}']}
        (self.lab / 'config.json').write_text(json.dumps(config))
        return self.lab / 'far'

    def test_a_computer_without_room_lets_another_one_build(self):
        far = self.build_on_laptop()
        code, calls = self.weekly()
        self.assertEqual((code, len(self.published)), (0, 1))
        passed = self.state('weekly.json')
        job, version = Path(passed['job']), '0.1.2+custom.' + passed['commit'][:12]
        self.assertEqual(passed['builtOn'], 'laptop')
        self.assertTrue((far / 'repo/apps/server/dist/client').exists())  # built there, through its queue
        self.assertEqual(self.count(calls, 'env ASKED=8 python3'), 1)
        self.assertFalse((job / 'repo/node_modules').exists())  # and nothing of it here
        self.assertEqual(sorted(f.name for f in (job / 'outputs/runtimes').iterdir()),
                         [f't3-{version}-{name}' for name in ('linux-x64.tar.gz', 'win32-x64-desktop.zip', 'win32-x64.zip')])
        self.assertTrue(self.count(calls, 'windows_check'))  # the trials stay with this computer's data

    def test_a_build_asked_for_again_is_only_fetched(self):
        self.build_on_laptop()
        self.plan([['windows_check', 'the trial failed', 1]], {})
        self.assertEqual(self.weekly()[0], 1)
        for file in (Path(self.state('weekly-failed.json')['job']) / 'outputs/runtimes').iterdir():
            file.unlink()  # as after a copy that a dropped connection cut
        code, calls = self.weekly()
        self.assertEqual((code, self.count(calls, 'env ASKED=8 python3'), self.count(calls, 'build-exe')), (0, 1, 0))

    def test_a_taken_port_is_a_passing_problem(self):
        self.plan([['smoke-cli-archive', 'Error: listen EADDRINUSE: address already in use 127.0.0.1:47700', 1]], {})
        code, calls = self.weekly()
        self.assertEqual((code, self.waits, self.count(calls, 'build-exe')), (0, [60], 2))

    def test_a_build_that_passed_but_was_not_published_is_only_published(self):
        self.published_fault = 'HTTP 422: not allowed'
        self.assertEqual(self.weekly()[0], 1)
        self.published_fault = None
        code, calls = self.weekly()
        self.assertEqual((code, len(self.published), self.count(calls, 'vp ')), (0, 2, 0))
        self.assertEqual(self.weekly()[0], 0)
        self.assertEqual(len(self.published), 2)

    def test_a_build_published_by_hand_is_not_built_again_once_everything_passed(self):
        self.weekly()
        record = self.lab / 'state/weekly.json'
        report = json.loads(record.read_text())
        job, commits = Path(report['job']), report['passed'][-1]
        for done, passed in ((weekly.PASSED[1:], False), (weekly.PASSED, True)):  # the checks on GitHub decide
            record.unlink(missing_ok=True)
            weekly.save(job / 'outputs/steps.json', {'commits': commits, 'done': dict.fromkeys(done),
                                                     'report': {k: report[k] for k in ('target', 'commit', 'checks')}})
            self.assertEqual(self.weekly('--publish', str(job))[0], 0)
            self.assertEqual(record.exists(), passed)
        self.assertEqual(self.state('weekly.json')['published'], True)
        code, calls = self.weekly()
        self.assertEqual((code, len(self.published), self.count(calls, 'vp ')), (0, 3, 0))


class TimeLimitTests(unittest.TestCase):
    def test_a_step_out_of_time_says_so_and_takes_its_programs_along(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(weekly.Stop) as stopped, \
                redirect_stdout(io.StringIO()):
            child = Path(folder) / 'child'
            try:
                weekly.run(['sh', '-c', f'echo working; sleep 60 & echo $! > {child}; wait'], timeout=1)
            finally:
                time.sleep(0.2)
                self.assertFalse(Path(f'/proc/{child.read_text().strip()}/cwd').exists())
        self.assertRegex(str(stopped.exception), r'(?s)was stopped: not finished after 0 minutes.*working')

    def test_a_run_that_is_ended_for_its_memory_says_so(self):
        for kills, cause in ((3, 'Stopped'), (4, 'Stopped: a step needed more memory')):
            with patch.object(weekly, 'memory_kills', lambda: kills), self.assertRaises(SystemExit) as stopped:
                weekly.stop_with_cause(3)
            self.assertRegex(stopped.exception.code, f'^{cause}')
            self.assertEqual('memory' in stopped.exception.code, kills > 3)


if __name__ == '__main__':
    unittest.main()
