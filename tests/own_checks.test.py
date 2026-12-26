import errno
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release/weekly-checks'))
import own_checks
import station


def result(code=0):
    return {'code': code, 'seconds': 1, 'files': {}, 'output': ''}


class ShareTests(unittest.TestCase):
    """Who does which part, for workers that ask one after the other."""

    def checks(self, parts, *computers, done=()):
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


class StationTests(unittest.TestCase):
    def test_a_file_with_all_the_names_the_disk_allows_is_copied(self):
        with tempfile.TemporaryDirectory() as folder:
            one, other = Path(folder) / 'one', Path(folder) / 'other'
            one.write_text('package')
            with patch('os.link', side_effect=OSError(errno.EMLINK, 'Too many links')):
                station.link(str(one), str(other))
            self.assertEqual((other.read_text(), other.stat().st_nlink), ('package', 1))
            with patch('os.link', side_effect=OSError(errno.EACCES, 'no')), self.assertRaises(OSError):
                station.link(str(one), str(Path(folder) / 'third'))


if __name__ == '__main__':
    unittest.main()
