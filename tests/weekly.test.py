from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import weekly


class CopyTests(unittest.TestCase):
    def test_a_dropped_copy_starts_again(self):
        calls = []

        def run(args):
            calls.append(args)
            if len(calls) < 3:
                raise weekly.Stop('scp: Connection reset')
            return ''

        with patch.object(weekly, 'run', run), patch.object(weekly.time, 'sleep'):
            weekly.copy(['runtime.tar.gz'], 'laptop:/job/')
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1][-2:], ['runtime.tar.gz', 'laptop:/job/'])

    def test_a_copy_that_keeps_failing_stops_the_install(self):
        with patch.object(weekly, 'run', side_effect=weekly.Stop('scp: No route to host')) as run, \
                patch.object(weekly.time, 'sleep'):
            with self.assertRaises(weekly.Stop):
                weekly.copy(['runtime.zip'], 'minibox:C:/job/runtime.zip')
        self.assertEqual(run.call_count, 5)


if __name__ == '__main__':
    unittest.main()
