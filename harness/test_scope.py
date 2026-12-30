import json
import sys
import unittest
from pathlib import Path

import test_task


class Scope(unittest.TestCase):
    def setUp(self):
        self.task = test_task.Task()
        self.task.setUp()
        self.addCleanup(self.task.doCleanups)
        self.root = self.task.root

    def verify(self, name, text, config, expected):
        cfg = self.root / '.git' / 'approved.json'
        cfg.write_text(json.dumps(config))
        self.task.sv('begin', 'feature', '--config', str(cfg))
        (self.root / name).write_text(text)
        report = self.task.sv('verify', '--test', sys.executable, '-c', 'from pathlib import Path; assert Path(%r).stat().st_size' % name, code=int(expected != 'pass'))
        self.assertEqual(report['verdict'], expected)
        return report

    def test_static_web(self):
        report = self.verify('index.html', '<p>test</p>', {}, 'pass')
        self.assertGreater(report['skipped'], 0)

    def test_broken_link(self):
        self.verify('index.html', '<a href="missing.html">bad</a>', {}, 'fail')

    def test_web_requested_missing(self):
        self.verify('index.html', '<p>test</p>', {'web': {'playwright': {'enabled': True, 'python': 'missing_python_executable_xyz'}}}, 'incomplete')

    def test_csv(self):
        self.verify('a.csv', 'id\n1\n2\n', {'data': {'tables': {'a': {'path': 'a.csv'}}, 'uniqueness': [{'table': 'a', 'columns': ['id']}]}}, 'pass')

    def test_duplicate(self):
        self.verify('a.csv', 'id\n1\n1\n', {'data': {'tables': {'a': {'path': 'a.csv'}}, 'uniqueness': [{'table': 'a', 'columns': ['id']}]}}, 'fail')

    def test_csv_no_contract(self):
        self.verify('a.csv', 'id\n1\n', {}, 'incomplete')

    def test_sql_warning(self):
        self.verify('read.sql', 'select x from t where x = NULL', {}, 'incomplete')

    def test_clean_sql(self):
        self.verify('read.sql', 'select x from t', {}, 'pass')

    def test_dag(self):
        self.verify('example.py', "from airflow import DAG\nimport pendulum\nwith DAG('a',start_date=pendulum.datetime(2025,1,1),schedule='@daily',catchup=False):\n a=EmptyOperator(task_id='a')\n", {}, 'pass')

    def test_portable(self):
        for file in Path(__file__).parent.glob('task_*.py'):
            self.assertNotIn('/opt/' + 'data/', file.read_text(encoding='utf8'), file.name)
