import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name('run.py')


class Task(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('commit', '--allow-empty', '-qm', 'base')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def sv(self, *args, code=0):
        p = subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, text=True, capture_output=True)
        self.assertEqual(p.returncode, code, p.stderr + p.stdout)
        return json.loads(p.stdout)

    def test_task(self):
        base = self.sv('begin', 'feature')['base']
        for name in ['one.py', 'two.py']:
            (self.root / name).write_text('value = 42')
            self.git('add', name)
            self.git('commit', '-qm', name)
        report = self.sv('verify', '--test', sys.executable, '-c', 'import one,two; assert one.value == two.value')
        self.assertEqual(report['base'], base)
        self.assertEqual(report['paths'], ['one.py', 'two.py'])
        self.assertEqual(report['verdict'], 'pass')
        self.assertEqual(self.sv('verify', '--test', sys.executable, '-c', 'raise SystemExit(1)', code=1)['verdict'], 'fail')

    def test_escalate(self):
        self.sv('begin', 'feature')
        (self.root / 'revenue.sql').write_text('select 1')
        self.assertEqual(self.sv('verify', code=1)['mode'], 'strict')

    def test_explore(self):
        self.assertEqual(self.sv('begin', 'explore')['mode'], 'explore')
        self.assertFalse((self.root / '.git/sv-task.json').exists())

    def test_incomplete(self):
        self.sv('begin', 'feature')
        self.assertEqual(self.sv('verify', code=1)['verdict'], 'incomplete')

    def test_high_risk(self):
        self.assertEqual(self.sv('begin', 'production write', code=1)['mode'], 'strict')

    def test_no_overwrite(self):
        self.sv('begin', 'feature')
        self.sv('begin', 'another', code=2)

    def test_dirty(self):
        (self.root / 'old.py').write_text('x=1')
        self.sv('begin', 'feature', code=2)

    def test_broken_python(self):
        self.sv('begin', 'feature')
        (self.root / 'bad.py').write_text('x=')
        self.assertEqual(self.sv('verify', code=1)['verdict'], 'fail')
