from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'release'))
import release
import switchover

KIT = """import json, pathlib, sys
home = pathlib.Path(sys.argv[sys.argv.index('--home') + 1])
with (home / 'phases').open('a') as log: log.write(sys.argv[1] + '\\n')
if sys.argv[1] == 'before-start': (home / 'userdata/settings.json').write_text('{"v2": true}')
if sys.argv[1] == 'after-start' and (home / 'break').exists(): sys.exit(1)
"""


class Server:
    """Stands in for the service: starting the new build imports the copy."""
    unit, unit_text, log = 'x.service', 'old unit', None
    runs = 'fork'

    def inspect(self): pass
    def stop(self): Server.runs = None
    def alive(self): return True
    def launch(self): Server.runs = 'fork'

    def start(self, runtime):
        Server.runs = Path(runtime).name
        if Server.runs != 'fork':
            with closing(sqlite3.connect(Path(runtime).parents[2] / 'userdata/statev2.sqlite')) as db, db:
                db.executescript('CREATE TABLE orchestration_v2_legacy_imports(transcript_imported_at, last_error);'
                                 'INSERT INTO orchestration_v2_legacy_imports VALUES(1, NULL);')


@unittest.skipIf(release.WINDOWS, 'the service half; Windows is rehearsed on the real desktop')
class SwitchoverTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.home, self.job = root / 'home', root
        (self.home / 'userdata').mkdir(parents=True)
        with closing(sqlite3.connect(self.home / 'userdata/state.sqlite')) as db, db:
            db.executescript("CREATE TABLE effect_sql_migrations(migration_id, name);"
                             "INSERT INTO effect_sql_migrations VALUES(1, 'First'), (55, 'CustomWorkers');")
        (self.home / 'userdata/settings.json').write_text('{"mine": 1}')
        (self.home / 'userdata/statev2.sqlite').write_bytes(b'from October')
        release.save(self.home / 'runtime/service-state.json', {'protocol': 3, 'activeVersion': 'fork'})
        old, new = self.home / 'runtime/versions/fork', root / 'new'
        (new / 'client').mkdir(parents=True)
        old.mkdir(parents=True)
        (old / '.install-complete').write_text('fork')
        (new / 't3').write_text('v2')
        (new / 'client/index.html').write_text('v2')
        release.save(new / 'package.json', {'version': 'v2', 'sourceCommit': 'abc'})
        (root / 'kit').mkdir()
        (root / 'kit/kit.py').write_text(KIT)
        (root / 'kit/prepare-v2.sql').write_text('DELETE FROM effect_sql_migrations WHERE migration_id >= 55;')
        self.args = switchover.parser().parse_args(['--job', str(root), '--runtime', str(new), '--kit', str(root / 'kit'),
                                                    '--port', '49000', '--growth-gib', '0'])
        self.args.isolated = False
        Server.runs = 'fork'
        for target, value in [('controller', lambda *a, **k: Server()), ('unit_environment', lambda unit: ''),
                              ('descriptor', lambda port: {'serverVersion': Server.runs}),
                              ('health', lambda *a: {'answeredSeconds': 1})]:
            patcher = patch.object(switchover, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def phases(self):
        return (self.home / 'phases').read_text().split()

    def settings(self):
        return json.loads((self.home / 'userdata/settings.json').read_text())

    def ledger(self, name):
        return [row[0] for row in release.ledger(self.home / 'userdata' / name)]

    def test_switch_then_rollback_leaves_the_fork_as_it_was(self):
        switchover.switch(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.phases()), ('v2', ['before-start', 'after-start']))
        self.assertEqual((self.ledger('state.sqlite'), self.ledger('statev2.sqlite')), ([1, 55], [1]))
        self.assertEqual([f.read_bytes() for f in (self.home / 'userdata').glob('statev2.before-*')], [b'from October'])
        self.assertEqual((self.home / 'service.env').read_text(), 'T3CODE_LAN=false\n')
        self.assertFalse((self.home / 'runtime/versions/fork/.install-complete').exists())
        with self.assertRaisesRegex(RuntimeError, 'already switched'):
            switchover.switch(self.args, self.home, self.job)

        switchover.rollback(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.settings(), self.ledger('state.sqlite')), ('fork', {'mine': 1}, [1, 55]))
        self.assertTrue((self.home / 'runtime/versions/fork/.install-complete').exists())
        self.assertFalse((self.home / 'userdata/statev2.sqlite').exists())
        with self.assertRaisesRegex(RuntimeError, 'not switched'):
            switchover.rollback(self.args, self.home, self.job)
        time.sleep(1)  # the kept files are named by the second
        switchover.switch(self.args, self.home, self.job)
        self.assertEqual(Server.runs, 'v2')

    def test_a_failed_switch_brings_the_fork_back(self):
        (self.home / 'break').touch()
        with self.assertRaisesRegex(RuntimeError, 'fork is running again'):
            switchover.switch(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.settings(), self.phases()[-1]), ('fork', {'mine': 1}, 'rollback'))

    def test_rollback_refuses_a_fork_database_that_moved_on(self):
        switchover.switch(self.args, self.home, self.job)
        with closing(sqlite3.connect(self.home / 'userdata/state.sqlite')) as db, db:
            db.execute('CREATE TABLE newer(value)')
        with self.assertRaisesRegex(RuntimeError, 'changed since the switch'):
            switchover.rollback(self.args, self.home, self.job)

    def test_a_fresh_computer_gets_the_build_and_has_nothing_to_go_back_to(self):
        for name in ('state.sqlite', 'statev2.sqlite'):
            (self.home / 'userdata' / name).unlink()
        (self.home / 'runtime/service-state.json').unlink()
        Server.runs = None
        with patch.object(Server, 'start', lambda self, runtime: setattr(Server, 'runs', Path(runtime).name)):
            switchover.switch(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.phases()), ('v2', ['before-start', 'after-start']))
        with self.assertRaisesRegex(RuntimeError, 'not switched'):
            switchover.rollback(self.args, self.home, self.job)

    def test_chats_of_a_t3_that_was_never_installed_come_along_and_go_back(self):
        (self.home / 'userdata/statev2.sqlite').unlink()
        (self.home / 'runtime/service-state.json').unlink()
        Server.runs = None
        switchover.switch(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.ledger('statev2.sqlite')), ('v2', [1]))
        switchover.rollback(self.args, self.home, self.job)
        self.assertEqual((Server.runs, self.settings(), self.ledger('state.sqlite')), (None, {'mine': 1}, [1, 55]))
        self.assertFalse((self.home / 'userdata/statev2.sqlite').exists())

    def test_the_official_v2_database_is_never_replaced(self):
        release.save(self.home / 'runtime/service-state.json', {'protocol': 3, 'activeVersion': '0.1.15'})
        with self.assertRaisesRegex(RuntimeError, 'already uses the new database'):
            switchover.switch(self.args, self.home, self.job)
        self.assertEqual((self.home / 'userdata/statev2.sqlite').read_bytes(), b'from October')

    def test_an_older_fork_without_some_tables_is_prepared_too(self):
        (self.home / 'userdata/statev2.sqlite').unlink()
        release.carry_over(self.home / 'userdata', '-- a comment\n\nDROP TABLE never_there;\nALTER TABLE effect_sql_migrations DROP COLUMN gone;\n'
                           '-- a comment; with a semicolon\nDELETE FROM effect_sql_migrations WHERE migration_id >= 55;')
        self.assertEqual(self.ledger('statev2.sqlite'), [1])

    def test_a_service_that_names_its_host_keeps_it(self):
        with patch.object(switchover, 'unit_environment', lambda unit: 'T3CODE_HOST=0.0.0.0'):
            switchover.keep_local(self.home, 'x.service')
        self.assertFalse((self.home / 'service.env').exists())


if __name__ == '__main__':
    unittest.main()
