from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import weekly


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class WeeklyTests(unittest.TestCase):
    """Series are replayed onto the new tag one patch at a time, so every conflict names its patch."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, 'init', '-q')
        for name in ('a', 'b', 'c'):
            (self.repo / name).write_text('upstream\n')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', 'upstream')
        git(self.repo, 'tag', 'v0.1.0')
        (self.repo / 'b').write_text('upstream changed b\n')
        (self.repo / 'c').write_text('upstream changed c\n')
        git(self.repo, 'commit', '-qam', 'upstream next')
        git(self.repo, 'tag', 'v0.1.1')

    def tearDown(self):
        self.tmp.cleanup()

    def series(self, branch, *changes):
        git(self.repo, 'checkout', '-q', '--detach', 'v0.1.0')
        short = []
        for name, subject in changes:
            (self.repo / name).write_text(f'ours {subject}\n')
            git(self.repo, 'commit', '-qam', subject)
            short.append(git(self.repo, 'rev-parse', '--short', 'HEAD'))
        return {'branch': branch, 'base': 'v0.1.0', 'head': git(self.repo, 'rev-parse', 'HEAD')}, short

    def rebase(self, *parts):
        target = git(self.repo, 'rev-parse', 'v0.1.1')
        git(self.repo, 'checkout', '-q', '--detach', target)
        report = {}
        weekly.rebase(self.repo, list(parts), target, 'v0.1.1', report)
        return report

    def test_every_conflicting_patch_is_named(self):
        server, s = self.series('patches/v0.1.0', ('a', 'server one'), ('b', 'server two'))
        screens, w = self.series('screens', ('c', 'screens one'))
        with self.assertRaises(weekly.Stop) as stop:
            self.rebase(server, screens)
        self.assertEqual(str(stop.exception).splitlines(), [
            f'Patch {s[1]} server two (patches/v0.1.0) no longer applies to v0.1.1. Conflicts in: b',
            f'Patch {w[0]} screens one (screens) no longer applies to v0.1.1. Conflicts in: c'])
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_series_stack_in_order_and_the_first_is_kept_alone(self):
        server, _ = self.series('patches/v0.1.0', ('a', 'server one'))
        git(self.repo, 'checkout', '-q', '--detach', 'v0.1.0')
        (self.repo / 'd').write_text('screens\n')
        git(self.repo, 'add', 'd')
        git(self.repo, 'commit', '-qm', 'screens one')
        screens = {'branch': 'screens', 'base': 'v0.1.0', 'head': git(self.repo, 'rev-parse', 'HEAD')}
        report = self.rebase(server, screens)
        self.assertEqual([line.split(' ', 1)[1] for line in report['rebased']], ['server one', 'screens one'])
        self.assertEqual(git(self.repo, 'log', '--format=%s', '-1', report['firstTip']), 'server one')
        self.assertEqual(git(self.repo, 'rev-parse', report['firstTip'] + '^'), git(self.repo, 'rev-parse', 'v0.1.1'))

    def test_versions_sort_numerically(self):
        self.assertGreater(weekly.version('v0.1.16'), weekly.version('v0.1.9'))


if __name__ == '__main__':
    unittest.main()
