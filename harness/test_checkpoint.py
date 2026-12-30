import importlib.util
import os
from unittest.mock import patch

import test_task


class Checkpoint(test_task.unittest.TestCase):
    setUp = test_task.Task.setUp
    git = test_task.Task.git
    sv = test_task.Task.sv

    def test_local(self):
        spec = importlib.util.spec_from_file_location('gate', test_task.CLI.parents[1] / 'hermes-plugin/sv-gate/__init__.py')
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        root = str(self.root)
        def check():
            return gate._gate_terminal('git commit -m local', {'workdir': root}, 'offline')
        self.sv('begin', 'feature', '--local-checkpoints')
        with patch.object(gate, '_append_jsonl'), patch.object(gate, '_harness_path', return_value=str(test_task.CLI)), patch.object(gate, '_exempt_repos', return_value=set()), patch.dict(os.environ, SV_LOCAL_TASK_REPOS=root):
            for name in ('first.py', 'second.py'):
                (self.root / name).write_text('a=1')
                self.assertEqual(check()['action'], 'block')
                self.git('add', name)
                self.assertIsNone(check())
                self.git('commit', '-m', 'local')
            (self.root / 'billing.py').write_text('x=1')
            self.git('add', 'billing.py')
            self.assertEqual(check()['action'], 'block')
            self.sv('abandon')

    def test_finish(self):
        self.sv('begin', 'feature')
        f = self.root / 'x.py'
        f.write_text('x=1')
        self.sv('review', '--bugs', '1', '--false-alarms', '0', '--tool-calls', '2')
        report = self.sv('verify', '--test', test_task.sys.executable, '-c', 'import x; assert x.x')
        self.assertEqual(report['metrics']['review']['bugs'], 1)
        f.write_text('x=2')
        self.sv('finish', code=2)
        self.sv('verify', '--test', test_task.sys.executable, '-c', 'import x; assert x.x')
        self.sv('finish')
