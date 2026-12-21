from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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


if __name__ == '__main__':
    unittest.main()
