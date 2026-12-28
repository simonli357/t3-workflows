from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import own_checks


def result(code=0):
    return {'code': code, 'seconds': 1, 'files': {}, 'output': ''}


class ShareTests(unittest.TestCase):
    """Who does which part, for workers that ask one after the other."""

    def checks(self, parts, *computers, done=()):
        sizes = patch.dict(own_checks.PARTS, {'types': (136, 5), 'types ChatView': (34, 8), 'knip': (40, 3), 'i18n': (16, 3), 'tests': (240, 4)})
        sizes.start()
        self.addCleanup(sizes.stop)
        self.computers = [own_checks.Computer({'name': str(i), 'queue': [], 'workers': w}) for i, w in enumerate(computers)]
        checks = own_checks.Checks(parts, time.time() + 60, {part: result() for part in done})
        checks.sizes = [gb for workers in computers for gb in workers]
        checks.changed.acquire()
        self.addCleanup(checks.changed.release)
        return checks

    def test_the_longest_part_that_fits_goes_first_and_a_passed_one_not_again(self):
        checks = self.checks(['i18n', 'types', 'types ChatView', 'tests 1/2', 'tests 2/2'], [8], [4], done=['tests 2/2'])
        big, small = self.computers
        self.assertEqual([checks.take(c, gb)['part'] for c, gb in ((small, 4), (small, 4), (big, 8), (big, 8))],
                         ['tests 1/2', 'i18n', 'types', 'types ChatView'])

    def test_a_part_that_is_too_large_for_every_worker_goes_to_the_largest(self):
        checks = self.checks(['types ChatView'], [5, 4])
        self.assertEqual(checks.take(self.computers[0], 5)['part'], 'types ChatView')

    def test_a_worker_that_nothing_left_fits_gives_its_place_back(self):
        checks = self.checks(['knip', 'types ChatView'], [8, 6])
        computer = self.computers[0]
        checks.give(checks.take(computer, 6), result())
        self.assertIsNone(checks.take(computer, 6))  # at once: the 8 GB worker may be waiting in the queue for these 6
        self.assertEqual(checks.take(computer, 8)['part'], 'types ChatView')

    def test_a_finished_part_still_running_elsewhere_does_not_keep_a_worker(self):
        checks = self.checks(['knip', 'types ChatView'], [6], [6], [6, 8])
        slow = checks.take(self.computers[0], 6)
        slow['since'] -= 1000
        big = checks.take(self.computers[2], 8)
        checks.give(checks.take(self.computers[1], 6), result())
        checks.give(big, None)
        with patch.object(checks.changed, 'wait', side_effect=AssertionError('waiting for a passed part')):
            self.assertIsNone(checks.take(self.computers[2], 6))

    def test_a_worker_still_waiting_for_ready_releases_its_queue_place(self):
        checks = self.checks(['knip', 'types ChatView'], [6, 8], [6])
        run = checks.take(self.computers[1], 6)
        closed = threading.Event()
        with patch('own_checks.subprocess.Popen') as start:
            lane = start.return_value
            lane.poll.return_value = None
            lane.stdin.close.side_effect = closed.set

            def ready():
                checks.give(run, result())
                checks.changed.release()
                try:
                    self.assertTrue(closed.wait(2), 'lane still holds the queue before ready')
                finally:
                    checks.changed.acquire()
                return b''

            lane.stdout.readline.side_effect = ready
            own_checks.serve(checks, self.computers[0], 0, 6, 'base', print)
            start.assert_called_once()
            self.assertEqual(checks.take(self.computers[0], 8)['part'], 'types ChatView')

    def test_the_part_of_a_lost_worker_goes_to_another(self):
        checks = self.checks(['knip'], [4], [4])
        checks.give(checks.take(self.computers[0], 4), None)
        run = checks.take(self.computers[1], 4)
        checks.give(run, result())
        self.assertEqual((checks.results['knip']['computer'], checks.results['knip']['first']), ('1', None))

    def test_a_second_try_waits_until_nothing_else_runs_there(self):
        checks, given = self.checks(['knip', 'i18n'], [4, 4]), []
        computer = self.computers[0]
        first, other = checks.take(computer, 4), checks.take(computer, 4)
        checks.give(first, result(1))

        def again():
            with checks.changed:
                given.append(checks.take(computer, 4))
        worker = threading.Thread(target=again)
        worker.start()
        checks.changed.wait(0.3)
        self.assertEqual(given, [])
        checks.give(other, result())
        checks.changed.release()
        worker.join()
        checks.changed.acquire()
        self.assertEqual((given[0]['part'], computer.alone), ('knip', True))
        checks.give(given[0], result(1))
        self.assertEqual((checks.results['knip']['code'], computer.alone, checks.over()), (1, False, True))

    def test_a_free_computer_also_does_what_takes_too_long_and_the_first_result_counts(self):
        checks = self.checks(['knip'], [4], [4])
        slow = checks.take(self.computers[0], 4)
        slow['since'] -= 1000
        fast = checks.take(self.computers[1], 4)
        self.assertEqual(fast['part'], 'knip')
        checks.give(slow, result(1))  # the other may still pass
        self.assertFalse(checks.over())
        checks.give(fast, result())
        self.assertEqual(checks.results['knip']['computer'], '1')

    def test_what_passed_is_kept_at_once(self):
        checks, kept = self.checks(['knip', 'i18n'], [4]), []
        checks.keep = lambda passed: kept.append(sorted(passed))
        for _ in range(2):
            checks.give(checks.take(self.computers[0], 4), result())
        self.assertEqual(kept, [['knip'], ['i18n', 'knip']])


STATION = Path(__file__).resolve().parents[1] / 'release/weekly-checks/station.py'


class StationTests(unittest.TestCase):
    def test_what_a_program_started_ends_with_it_also_in_a_group_of_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            pid = Path(folder) / 'pid'
            script = f"setsid sh -c 'echo $$ > {pid}; exec sleep 300' > /dev/null 2>&1 & while [ ! -s {pid} ]; do sleep 0.1; done"
            code = f"import sys; sys.path.insert(0, {str(STATION.parent)!r}); import station; station.adopt(); print(station.start(['sh', '-c', {script!r}]))"
            done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.stdout.strip(), "(0, '')", done.stderr)
            self.assertFalse(Path(f'/proc/{pid.read_text().strip()}').exists())


if __name__ == '__main__':
    unittest.main()
