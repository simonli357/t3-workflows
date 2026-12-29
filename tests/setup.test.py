import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import setup


class Beside(unittest.TestCase):
    """Storage and the queue are installed after T3, and nothing about either stops the other."""

    def install(self, program, fails=False):
        """What happened, in order; the folder `given` is where the stand-in program notes its arguments."""
        with tempfile.TemporaryDirectory() as folder:
            root, done = Path(folder), []

            def install(args):
                done.append((os.environ.get('T3_PROGRAMS_DONE'), (root / 'given').exists()))
                if fails:
                    raise setup.Plain('T3 could not be installed.')
            if program is not None:
                file = root / 'companion/programs/programs.py'
                file.parent.mkdir(parents=True)
                file.write_text(program)
            with patch.object(setup, 'ROOT', root), patch.object(setup, 'LOG', root / 'log/setup.log'), patch.object(setup, 'check_computer'), \
                    patch.object(setup, 'install', install), \
                    patch.object(sys, 'argv', ['setup.py', '--repo', 'a/b']), patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop('T3_PROGRAMS_DONE', None)
                with self.assertRaises(setup.Plain) if fails else contextlib.nullcontext():
                    setup.main()
                given = root / 'given'
                return done, given.read_text().split() if given.exists() else None

    NOTE = "import pathlib, sys; pathlib.Path(sys.argv[2], 'given').write_text(' '.join([sys.argv[1], *sys.argv[3:]]))\n"

    def test_they_come_after_t3_and_their_problems_do_not_count(self):
        for ending in ('', 'sys.exit(1)', 'raise ValueError'):
            self.assertEqual(self.install(self.NOTE + ending), ([('1', False)], ['update', '--limit', '600']))

    def test_they_come_also_when_t3_fails(self):
        self.assertEqual(self.install(self.NOTE, fails=True), ([('1', False)], ['update', '--limit', '600']))

    def test_a_package_without_them_installs_t3_alone(self):
        self.assertEqual(self.install(None), ([('1', False)], None))


if __name__ == '__main__':
    unittest.main()
