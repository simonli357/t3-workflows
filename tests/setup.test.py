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
    """Storage and the queue are installed first, and nothing about them stops T3."""

    def install(self, program):
        with tempfile.TemporaryDirectory() as folder:
            root, done = Path(folder), []
            if program is not None:
                file = root / 'companion/programs/programs.py'
                file.parent.mkdir(parents=True)
                file.write_text(program)
            with patch.object(setup, 'ROOT', root), patch.object(setup, 'LOG', root / 'log/setup.log'), patch.object(setup, 'check_computer'), \
                    patch.object(setup, 'install', lambda args: done.append(os.environ.get('T3_PROGRAMS_DONE'))), \
                    patch.object(sys, 'argv', ['setup.py', '--repo', 'a/b']), patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop('T3_PROGRAMS_DONE', None)
                setup.main()
                given = root / 'given'
                return done, given.read_text().split() if given.exists() else None

    def test_t3_is_installed_after_them_whether_they_work_or_not(self):
        note = "import pathlib, sys; pathlib.Path(sys.argv[2], 'given').write_text(' '.join([sys.argv[1], *sys.argv[3:]]))\n"
        for ending in ('', 'sys.exit(1)', 'raise ValueError'):
            self.assertEqual(self.install(note + ending), (['1'], ['update', '--adopt']))

    def test_a_package_without_them_installs_t3_alone(self):
        self.assertEqual(self.install(None), ([None], None))


if __name__ == '__main__':
    unittest.main()
