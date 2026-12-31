import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name("run.py")


def write(base, rel, text):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class DagCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "dag", *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_clean_dag_passes(self):
        write(self.root, "dags/etl.py",
              '"""Historical note: fixed on 2025-01-01."""\n'
              "from datetime import datetime, timezone\n"
              "from airflow import DAG\n"
              "from airflow.operators.empty import EmptyOperator\n"
              "SQL = 'MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET v = s.v'\n"
              "with DAG(dag_id='etl', start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule='@daily', catchup=False, max_active_runs=1):\n"
              "    a = EmptyOperator(task_id='extract')\n"
              "    b = EmptyOperator(task_id='load')\n"
              "    a >> b\n")
        rep = self.run_cli("dags/etl.py", "--json", code=0)
        self.assertEqual(rep["verdict"], "pass")
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["idempotency"]["status"], "pass")
        self.assertEqual(by_name["backfill"]["status"], "skip")  # docstring date ignored!

    def test_helper_module_without_dag_passes(self):
        write(self.root, "dags/helper.py", "def fmt(x):\n    return str(x).strip()\n")
        rep = self.run_cli("dags/helper.py", "--json", code=0)
        self.assertEqual(rep["verdict"], "pass")

    def test_dynamic_start_date_and_cycle_and_dup_id_fail(self):
        write(self.root, "dags/bad.py",
              "from datetime import datetime\n"
              "from airflow import DAG\n"
              "from airflow.operators.empty import EmptyOperator\n"
              "with DAG(dag_id='bad', start_date=datetime.now(), schedule='@daily', catchup=False):\n"
              "    a = EmptyOperator(task_id='dup')\n"
              "    b = EmptyOperator(task_id='dup')\n"
              "    c = EmptyOperator(task_id='c')\n"
              "    d = EmptyOperator(task_id='d')\n"
              "    c >> d >> c\n")
        rep = self.run_cli("dags/bad.py", "--json", code=1)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["start_date"]["status"], "fail")
        self.assertEqual(by_name["dag_cycle"]["status"], "fail")
        self.assertEqual(by_name["task_ids"]["status"], "fail")

    def test_bare_insert_fails_and_delete_insert_passes(self):
        write(self.root, "dags/append.py",
              "SQL = 'INSERT INTO fact_orders SELECT * FROM staging'\n")
        rep = self.run_cli("dags/append.py", "--json", code=1)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["idempotency"]["status"], "fail")

        write(self.root, "dags/rewrite.py",
              "DEL = 'DELETE FROM fact_orders WHERE dt = \"{{ ds }}\"'\n"
              "INS = 'INSERT INTO fact_orders SELECT * FROM staging'\n")
        rep2 = self.run_cli("dags/rewrite.py", "--json", code=0)
        by_name2 = {c["name"]: c for c in rep2["checks"]}
        self.assertEqual(by_name2["idempotency"]["status"], "pass")

    def test_conflicting_schedule_and_reversed_dates_fail(self):
        write(self.root, "dags/sched.py",
              "from datetime import datetime, timezone\n"
              "from airflow import DAG\n"
              "with DAG(dag_id='s', start_date=datetime(2026, 2, 1, tzinfo=timezone.utc), "
              "end_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule='@daily', schedule_interval='@daily', max_active_runs=0):\n"
              "    pass\n")
        rep = self.run_cli("dags/sched.py", "--json", code=1)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["schedule_and_catchup"]["status"], "fail")


if __name__ == "__main__":
    unittest.main(verbosity=2)
