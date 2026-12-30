import ast
import io
import os
import pathlib
import sys
import tempfile
import tokenize
import unittest

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import task_airflow

REAL_PYTHON = os.environ.get("SV_TASK_AIRFLOW_PYTHON", sys.executable)


HEADER = (
    "from datetime import datetime, timedelta, timezone\n"
    "from airflow import DAG\n"
    "from airflow.operators.python import PythonOperator\n"
    "\n"
    "\n"
    "def _noop():\n"
    '    return "ok"\n'
    "\n"
    "\n"
)

GOOD_DAG = HEADER + (
    "with DAG(\n"
    '    dag_id="good_dag",\n'
    "    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n"
    '    schedule="@daily",\n'
    "    catchup=False,\n"
    "    max_active_runs=1,\n"
    ") as dag:\n"
    '    first = PythonOperator(task_id="first", python_callable=_noop)\n'
    '    second = PythonOperator(task_id="second", python_callable=_noop)\n'
    "    first >> second\n"
)

TASKS_A_B = (
    '    a = PythonOperator(task_id="a", python_callable=_noop)\n'
    '    b = PythonOperator(task_id="b", python_callable=_noop)\n'
    '    c = PythonOperator(task_id="c", python_callable=_noop)\n'
)

EXPECTED_NAMES = (
    "paths",
    "syntax",
    "start_date",
    "dag_cycle",
    "task_ids",
    "interval_risk",
    "idempotency",
    "backfill",
    "dagbag",
)


def build_dag(kwargs, tasks="    pass\n", pre="", extra_imports=""):
    return HEADER + extra_imports + pre + "\nwith DAG(\n" + kwargs + "\n) as dag:\n" + tasks


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return rel

    def write_bytes(self, rel, raw):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return rel

    def checks(self, paths, config=None):
        results = task_airflow.run(self.root, paths, {} if config is None else config)
        self.assertIsInstance(results, list)
        by_name = {}
        for item in results:
            self.assertEqual(set(item.keys()), {"name", "status", "detail"})
            self.assertIsInstance(item["name"], str)
            self.assertIsInstance(item["status"], str)
            self.assertIn(item["status"], ("pass", "fail", "warn", "skip"))
            self.assertEqual(item["status"], item["status"].lower())
            self.assertIsInstance(item["detail"], str)
            self.assertTrue(item["detail"].strip())
            self.assertNotIn(item["name"], by_name)
            by_name[item["name"]] = item
        return by_name

    def check(self, paths, name, config=None):
        return self.checks(paths, config)[name]


class ContractAndPathTests(Base):
    def test_good_dag_reports_every_check(self):
        self.write("dags/good.py", GOOD_DAG)
        got = self.checks(["dags/good.py"])
        self.assertEqual(set(EXPECTED_NAMES), set(got.keys()))
        self.assertEqual(got["paths"]["status"], "pass")
        self.assertEqual(got["syntax"]["status"], "pass")
        self.assertEqual(got["start_date"]["status"], "pass")
        self.assertEqual(got["dag_cycle"]["status"], "pass")
        self.assertEqual(got["task_ids"]["status"], "pass")
        self.assertEqual(got["interval_risk"]["status"], "pass")
        self.assertEqual(got["idempotency"]["status"], "skip")
        self.assertEqual(got["backfill"]["status"], "pass")
        self.assertEqual(got["dagbag"]["status"], "skip")
        self.assertIn("not enabled", got["dagbag"]["detail"])

    def test_deterministic_static_output(self):
        self.write("dags/good.py", GOOD_DAG)
        first = task_airflow.run(self.root, ["dags/good.py"], {})
        second = task_airflow.run(self.root, ["dags/good.py"], {})
        self.assertEqual(first, second)

    def test_absolute_path_rejected(self):
        self.write("good.py", GOOD_DAG)
        got = self.checks([str(self.root / "good.py")])
        self.assertEqual(got["paths"]["status"], "fail")
        self.assertIn("absolute", got["paths"]["detail"])
        self.assertEqual(got["syntax"]["status"], "skip")

    def test_traversal_path_rejected(self):
        got = self.checks(["../outside.py"])
        self.assertEqual(got["paths"]["status"], "fail")
        self.assertIn("escapes root", got["paths"]["detail"])

    def test_symlink_escape_rejected(self):
        outside = tempfile.TemporaryDirectory()
        try:
            target = pathlib.Path(outside.name) / "secret.py"
            target.write_text("x = 1\n", encoding="utf-8")
            link = self.root / "link.py"
            try:
                os.symlink(str(target), str(link))
            except (OSError, NotImplementedError):
                got = self.checks([str(target)])
                self.assertEqual(got["paths"]["status"], "fail")
                return
            got = self.checks(["link.py"])
            self.assertEqual(got["paths"]["status"], "fail")
            self.assertIn("escapes root", got["paths"]["detail"])
        finally:
            outside.cleanup()

    def test_missing_path_fails(self):
        got = self.checks(["no_such.py"])
        self.assertEqual(got["paths"]["status"], "fail")
        self.assertIn("not found", got["paths"]["detail"])

    def test_non_python_path_warns(self):
        self.write("README.md", "# hello\n")
        got = self.checks(["README.md"])
        self.assertEqual(got["paths"]["status"], "warn")
        self.assertIn("skipped non-Python", got["paths"]["detail"])
        self.assertEqual(got["syntax"]["status"], "skip")

    def test_empty_and_none_paths_skip(self):
        for paths in ([], None):
            got = self.checks(paths)
            self.assertEqual(got["paths"]["status"], "skip")
            self.assertEqual(got["syntax"]["status"], "skip")
            self.assertFalse([r for r in got.values() if r["status"] == "pass"])

    def test_non_list_paths_fails(self):
        self.write("good.py", GOOD_DAG)
        got = self.checks("good.py")
        self.assertEqual(got["paths"]["status"], "fail")
        self.assertIn("list", got["paths"]["detail"])

    def test_missing_root_fails(self):
        got = self.checks(["x.py"], config={})
        good = task_airflow.run(self.root / "missing", ["x.py"], {})
        by_name = dict((r["name"], r) for r in good)
        self.assertEqual(by_name["paths"]["status"], "fail")
        for name in EXPECTED_NAMES[1:]:
            self.assertEqual(by_name[name]["status"], "skip")
            self.assertIn("not a directory", by_name[name]["detail"])
        self.assertEqual(got["paths"]["status"], "fail")

    def test_bad_config_type_reports_config_fail_and_still_runs(self):
        self.write("good.py", GOOD_DAG)
        results = task_airflow.run(self.root, ["good.py"], ["not", "a", "dict"])
        by_name = dict((r["name"], r) for r in results)
        self.assertEqual(by_name["config"]["status"], "fail")
        self.assertIn("dict", by_name["config"]["detail"])
        self.assertEqual(by_name["syntax"]["status"], "pass")
        self.assertEqual(by_name["start_date"]["status"], "pass")

    def test_directory_expansion_ignores_hidden_and_pycache(self):
        self.write("dags/one.py", GOOD_DAG)
        self.write("dags/sub/two.py", GOOD_DAG)
        self.write("dags/.hidden/bad.py", "def broken(:\n")
        self.write("dags/__pycache__/cached.py", "def broken(:\n")
        self.write("dags/notes.txt", "not python\n")
        got = self.checks(["dags"])
        self.assertEqual(got["paths"]["status"], "pass")
        self.assertIn("2 Python file(s)", got["paths"]["detail"])
        self.assertEqual(got["syntax"]["status"], "pass")

    def test_no_silent_pass_on_empty_input(self):
        self.write("good.py", GOOD_DAG)
        got = self.checks([])
        for name in EXPECTED_NAMES:
            self.assertNotEqual(got[name]["status"], "pass")
            self.assertTrue(got[name]["detail"].strip())


class SyntaxTests(Base):
    def test_valid_files_pass(self):
        self.write("a.py", GOOD_DAG)
        self.write("b.py", "def add(x):\n    return x + 1\n")
        got = self.check(["a.py", "b.py"], "syntax")
        self.assertEqual(got["status"], "pass")
        self.assertIn("all 2 file(s)", got["detail"])

    def test_syntax_error_fails(self):
        self.write("bad.py", "def broken(:\n    pass\n")
        got = self.check(["bad.py"], "syntax")
        self.assertEqual(got["status"], "fail")
        self.assertIn("bad.py:", got["detail"])
        self.assertIn("failed to parse", got["detail"])

    def test_invalid_utf8_fails(self):
        self.write_bytes("bad.py", b"\xff\xfe\x00\x01not utf8")
        got = self.check(["bad.py"], "syntax")
        self.assertEqual(got["status"], "fail")
        self.assertIn("not UTF-8", got["detail"])

    def test_unparsable_file_not_silently_passed(self):
        self.write("good.py", GOOD_DAG)
        self.write("bad.py", "def broken(:\n")
        got = self.checks(["good.py", "bad.py"])
        self.assertEqual(got["syntax"]["status"], "fail")
        self.assertEqual(got["start_date"]["status"], "warn")
        self.assertIn("unparsable", got["start_date"]["detail"])

    def test_syntax_error_only_file_skips_dag_checks(self):
        self.write("bad.py", "def broken(:\n")
        got = self.checks(["bad.py"])
        self.assertEqual(got["syntax"]["status"], "fail")
        self.assertEqual(got["start_date"]["status"], "skip")
        self.assertIn("failed syntax", got["start_date"]["detail"])
        self.assertEqual(got["dag_cycle"]["status"], "skip")


class StartDateTests(Base):
    def start(self, source, config=None):
        self.write("dags/case.py", source)
        return self.check(["dags/case.py"], "start_date", config)

    def test_static_datetime_with_timezone_passes(self):
        got = self.start(GOOD_DAG)
        self.assertEqual(got["status"], "pass")
        self.assertIn("1 DAG(s)", got["detail"])

    def test_static_pendulum_datetime_passes(self):
        src = (
            "import pendulum\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="p", start_date=pendulum.datetime(2026, 1, 1), schedule="@daily") as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_static_date_object_passes(self):
        src = (
            "from datetime import date\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="d", start_date=date(2026, 1, 1), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_static_default_args_name_passes(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow import DAG\n"
            "\n"
            "START = datetime(2026, 1, 1, tzinfo=timezone.utc)\n"
            'BASE = {"start_date": START, "retries": 1}\n'
            "\n"
            'with DAG(dag_id="x", default_args=BASE, schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_static_timedelta_arithmetic_passes(self):
        src = (
            "from datetime import datetime, timedelta, timezone\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="x", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc) - timedelta(days=2), '
            'schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_static_strptime_passes(self):
        src = (
            "from datetime import datetime\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="x", start_date=datetime.strptime("2026-01-01", "%Y-%m-%d"), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_dynamic_datetime_now_fails(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime.now(),\n    schedule="@daily",\n    catchup=False,')
        got = self.start(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("dynamic", got["detail"])
        self.assertIn("now", got["detail"])

    def test_dynamic_datetime_utcnow_fails(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime.utcnow(),\n    schedule="@daily",\n    catchup=False,')
        got = self.start(src)
        self.assertEqual(got["status"], "fail")

    def test_dynamic_date_today_fails(self):
        src = (
            "from datetime import date\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="x", start_date=date.today(), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")

    def test_dynamic_pendulum_now_fails(self):
        src = (
            "import pendulum\n"
            "from airflow import DAG\n"
            "\n"
            'with DAG(dag_id="x", start_date=pendulum.now(), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")

    def test_dynamic_helper_call_fails(self):
        src = (
            "from datetime import datetime\n"
            "from airflow import DAG\n"
            "\n"
            "def get_start():\n"
            "    return datetime.now()\n"
            "\n"
            'with DAG(dag_id="x", start_date=get_start(), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("get_start", got["detail"])

    def test_dynamic_module_constant_fails(self):
        src = (
            "from datetime import datetime\n"
            "from airflow import DAG\n"
            "\n"
            "START = datetime.now()\n"
            "\n"
            'with DAG(dag_id="x", start_date=START, schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("START", got["detail"])

    def test_dynamic_default_args_dict_fails(self):
        src = (
            "from datetime import datetime\n"
            "from airflow import DAG\n"
            "\n"
            "START = datetime.now()\n"
            'BASE = {"start_date": START}\n'
            "\n"
            'with DAG(dag_id="x", default_args=BASE, schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("START", got["detail"])

    def test_string_start_date_fails(self):
        src = build_dag('    dag_id="x",\n    start_date="2026-01-01",\n    schedule="@daily",\n    catchup=False,')
        got = self.start(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("string literal", got["detail"])

    def test_missing_start_date_warns(self):
        src = build_dag('    dag_id="x",\n    schedule="@daily",\n    catchup=False,')
        got = self.start(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("no start_date", got["detail"])

    def test_none_start_date_warns(self):
        src = build_dag('    dag_id="x",\n    start_date=None,\n    schedule="@daily",\n    catchup=False,')
        got = self.start(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("None", got["detail"])

    def test_default_args_unresolvable_warns(self):
        src = (
            "from airflow import DAG\n"
            "from helpers import load_args\n"
            "\n"
            'with DAG(dag_id="x", default_args=load_args(), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("not statically confirmed", got["detail"])

    def test_function_parameter_start_date_warns(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow import DAG\n"
            "\n"
            "def make_dag(name, when):\n"
            '    with DAG(dag_id=name, start_date=when, schedule="@daily", catchup=False) as dag:\n'
            "        pass\n"
            "    return dag\n"
            "\n"
            'one = make_dag("one", datetime(2026, 1, 1, tzinfo=timezone.utc))\n'
        )
        got = self.start(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("function parameter", got["detail"])

    def test_star_kwargs_warns(self):
        src = (
            "from airflow import DAG\n"
            "from helpers import extra_args\n"
            "\n"
            'with DAG(dag_id="x", **extra_args()) as dag:\n'
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("kwargs", got["detail"])

    def test_dag_decorator_dynamic_fails(self):
        src = (
            "from datetime import datetime\n"
            "from airflow.decorators import dag\n"
            "\n"
            '@dag(start_date=datetime.now(), schedule="@daily")\n'
            "def my_dag():\n"
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "fail")

    def test_dag_decorator_static_passes(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow.decorators import dag\n"
            "\n"
            '@dag(start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False)\n'
            "def my_dag():\n"
            "    pass\n"
        )
        got = self.start(src)
        self.assertEqual(got["status"], "pass")

    def test_no_dag_definitions_skips(self):
        got = self.start("def helper():\n    return 1\n")
        self.assertEqual(got["status"], "skip")
        self.assertIn("no DAG", got["detail"])


class CycleTests(Base):
    def cycle(self, source, name="dag_cycle"):
        self.write("dags/case.py", source)
        return self.check(["dags/case.py"], name)

    def test_linear_chain_passes(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),', TASKS_A_B + "    a >> b >> c\n")
        got = self.cycle(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("acyclic", got["detail"])

    def test_diamond_passes(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    a >> [b, c]\n    b >> c\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "pass")

    def test_rshift_cycle_fails(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),', TASKS_A_B + "    a >> b\n    b >> a\n")
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("cycle", got["detail"])
        self.assertIn("a -> b -> a", got["detail"])

    def test_lshift_cycle_fails(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),', TASKS_A_B + "    a << b\n    b << a\n")
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> a", got["detail"])

    def test_set_downstream_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    a.set_downstream(b)\n    b.set_downstream(a)\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> a", got["detail"])

    def test_set_upstream_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    a.set_upstream(b)\n    b.set_upstream(a)\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")

    def test_list_operand_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    a >> [b, c]\n    b >> a\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> a", got["detail"])

    def test_self_loop_fails(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),', TASKS_A_B + "    a >> a\n")
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> a", got["detail"])

    def test_chain_function_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    chain(a, b, c)\n    c >> a\n",
            extra_imports="from airflow.models.baseoperator import chain\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> c -> a", got["detail"])

    def test_cross_downstream_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    cross_downstream(a, b)\n    b >> a\n",
            extra_imports="from airflow.models.baseoperator import cross_downstream\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")

    def test_taskflow_call_cycle_fails(self):
        src = (
            "from airflow.decorators import task\n"
            "\n"
            "@task\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "@task\n"
            "def b(x):\n"
            "    return x\n"
            "\n"
            "ta = a()\n"
            "tb = b(ta)\n"
            "tb >> ta\n"
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> a", got["detail"])

    def test_taskflow_call_chain_passes(self):
        src = (
            "from airflow.decorators import task\n"
            "\n"
            "@task\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "@task\n"
            "def b(x):\n"
            "    return x\n"
            "\n"
            "tb = b(a())\n"
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("1 edge(s)", got["detail"])

    def test_unresolved_operand_warns_not_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            '    a = PythonOperator(task_id="a", python_callable=_noop)\n    a >> build_downstream()\n',
            extra_imports="from helpers import build_downstream\n",
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("build_downstream", got["detail"])

    def test_inline_operator_cycle_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            '    PythonOperator(task_id="a") >> PythonOperator(task_id="b") >> PythonOperator(task_id="a")\n',
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")

    def test_module_level_dag_kwargs_cycle_fails(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow import DAG\n"
            "from airflow.operators.python import PythonOperator\n"
            "\n"
            'dag = DAG(dag_id="mod", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False)\n'
            'a = PythonOperator(task_id="a", dag=dag)\n'
            'b = PythonOperator(task_id="b", dag=dag)\n'
            "b >> a\n"
            "a >> b\n"
        )
        got = self.cycle(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("a -> b -> a", got["detail"])

    def test_no_edges_skips(self):
        got = self.cycle(GOOD_DAG.split("    first >> second")[0])
        self.assertEqual(got["status"], "skip")
        self.assertIn("no task dependency edges", got["detail"])

    def test_edges_do_not_mix_across_files(self):
        one = build_dag(
            '    dag_id="one",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    a >> b\n",
        )
        two = build_dag(
            '    dag_id="two",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            TASKS_A_B + "    b >> a\n",
        )
        self.write("dags/one.py", one)
        self.write("dags/two.py", two)
        got = self.check(["dags/one.py", "dags/two.py"], "dag_cycle")
        self.assertEqual(got["status"], "pass")
        self.assertIn("2 edge(s)", got["detail"])


class TaskIdTests(Base):
    def task_ids(self, source):
        self.write("dags/case.py", source)
        return self.check(["dags/case.py"], "task_ids")

    def test_unique_task_ids_pass(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),', TASKS_A_B)
        got = self.task_ids(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("3 task_id(s) unique", got["detail"])

    def test_duplicate_task_id_fails(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),',
            '    a = PythonOperator(task_id="same", python_callable=_noop)\n'
            '    b = PythonOperator(task_id="same", python_callable=_noop)\n',
        )
        got = self.task_ids(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("'same'", got["detail"])

    def test_duplicate_across_with_blocks_allowed(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow import DAG\n"
            "from airflow.operators.python import PythonOperator\n"
            "\n"
            'with DAG(dag_id="one", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False) as d1:\n'
            '    t = PythonOperator(task_id="x")\n'
            "\n"
            'with DAG(dag_id="two", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False) as d2:\n'
            '    t = PythonOperator(task_id="x")\n'
        )
        got = self.task_ids(src)
        self.assertEqual(got["status"], "pass")

    def test_dag_kwarg_style_duplicate_fails(self):
        src = (
            "from datetime import datetime, timezone\n"
            "from airflow import DAG\n"
            "from airflow.operators.python import PythonOperator\n"
            "\n"
            'dag = DAG(dag_id="mod", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False)\n'
            'a = PythonOperator(task_id="dup", dag=dag)\n'
            'b = PythonOperator(task_id="dup", dag=dag)\n'
            "a >> b\n"
        )
        got = self.task_ids(src)
        self.assertEqual(got["status"], "fail")
        self.assertIn("'dup'", got["detail"])

    def test_no_task_ids_skips(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),')
        got = self.task_ids(src)
        self.assertEqual(got["status"], "skip")
        self.assertIn("no task_id", got["detail"])


class IntervalTests(Base):
    AWARE_START = "datetime(2025, 12, 1, tzinfo=timezone.utc)"

    def interval(self, kwargs, config=None):
        self.write("dags/case.py", build_dag(kwargs))
        return self.check(["dags/case.py"], "interval_risk", config)

    def test_clean_bounded_catchup_passes(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            "    end_date=datetime(2026, 2, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=True,\n"
            "    max_active_runs=1," % self.AWARE_START
        )
        got = self.interval(kwargs, {"reference_date": "2026-01-01"})
        self.assertEqual(got["status"], "pass")
        self.assertIn("consistent", got["detail"])

    def test_end_before_start_fails(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=datetime(2026, 2, 1, tzinfo=timezone.utc),\n"
            "    end_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=False,"
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "fail")
        self.assertIn("end_date", got["detail"])

    def test_end_equal_start_fails(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n"
            "    end_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=False,"
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "fail")

    def test_schedule_and_schedule_interval_fails(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            '    schedule="@daily",\n'
            '    schedule_interval="@hourly",\n'
            "    catchup=False," % self.AWARE_START
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "fail")
        self.assertIn("schedule_interval", got["detail"])

    def test_timetable_and_schedule_fails(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            '    schedule="@daily",\n'
            "    timetable=build_timetable(),\n"
            "    catchup=False," % self.AWARE_START
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "fail")
        self.assertIn("timetable", got["detail"])

    def test_missing_schedule_warns(self):
        kwargs = '    dag_id="x",\n    start_date=%s,\n    catchup=False,' % self.AWARE_START
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "warn")
        self.assertIn("no schedule", got["detail"])

    def test_dynamic_schedule_warns(self):
        kwargs = '    dag_id="x",\n    start_date=%s,\n    schedule=SCHED,\n    catchup=False,' % self.AWARE_START
        self.write("dags/case.py", build_dag(kwargs, extra_imports="from cfg import SCHED\n"))
        got = self.check(["dags/case.py"], "interval_risk")
        self.assertEqual(got["status"], "warn")
        self.assertIn("not a literal", got["detail"])

    def test_naive_start_date_warns(self):
        kwargs = '    dag_id="x",\n    start_date=datetime(2026, 1, 1),\n    schedule="@daily",\n    catchup=False,'
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "warn")
        self.assertIn("naive", got["detail"])

    def test_schedule_none_with_catchup_true_warns(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=datetime(2025, 12, 1, tzinfo=timezone.utc),\n"
            "    schedule=None,\n"
            "    catchup=True,\n"
            "    max_active_runs=1,"
        )
        got = self.interval(kwargs, {"reference_date": "2026-01-01"})
        self.assertEqual(got["status"], "warn")
        self.assertIn("schedule=None", got["detail"])

    def test_catchup_without_reference_date_warns(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            '    schedule="@daily",\n'
            "    catchup=True,\n"
            "    max_active_runs=1," % self.AWARE_START
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "warn")
        self.assertIn("reference_date", got["detail"])

    def test_catchup_old_start_exceeds_max_days_warns(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=datetime(2020, 1, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=True,\n"
            "    max_active_runs=1,"
        )
        got = self.interval(kwargs, {"reference_date": "2026-01-01", "max_catchup_days": 366})
        self.assertEqual(got["status"], "warn")
        self.assertIn("spans", got["detail"])

    def test_catchup_without_max_active_runs_warns(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            "    end_date=datetime(2026, 2, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=True," % self.AWARE_START
        )
        got = self.interval(kwargs, {"reference_date": "2026-01-01"})
        self.assertEqual(got["status"], "warn")
        self.assertIn("max_active_runs", got["detail"])

    def test_max_active_runs_zero_fails(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=%s,\n"
            '    schedule="@daily",\n'
            "    catchup=False,\n"
            "    max_active_runs=0," % self.AWARE_START
        )
        got = self.interval(kwargs)
        self.assertEqual(got["status"], "fail")
        self.assertIn("max_active_runs", got["detail"])

    def test_invalid_reference_date_config_warns(self):
        kwargs = '    dag_id="x",\n    start_date=%s,\n    schedule="@daily",\n    catchup=False,' % self.AWARE_START
        got = self.interval(kwargs, {"reference_date": "01/02/2026"})
        self.assertEqual(got["status"], "warn")
        self.assertIn("reference_date", got["detail"])

    def test_invalid_max_catchup_days_config_warns(self):
        kwargs = '    dag_id="x",\n    start_date=%s,\n    schedule="@daily",\n    catchup=False,' % self.AWARE_START
        got = self.interval(kwargs, {"max_catchup_days": "many"})
        self.assertEqual(got["status"], "warn")
        self.assertIn("max_catchup_days", got["detail"])

    def test_max_catchup_days_boundary(self):
        kwargs = (
            '    dag_id="x",\n'
            "    start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n'
            "    catchup=True,\n"
            "    max_active_runs=1,"
        )
        ok = self.interval(kwargs, {"reference_date": "2026-01-01", "max_catchup_days": 366})
        self.assertEqual(ok["status"], "pass")
        tight = self.interval(kwargs, {"reference_date": "2026-01-01", "max_catchup_days": 30})
        self.assertEqual(tight["status"], "warn")
        self.assertIn("max_catchup_days 30", tight["detail"])

    def test_no_dag_definitions_skips(self):
        self.write("dags/case.py", "def helper():\n    return 1\n")
        got = self.check(["dags/case.py"], "interval_risk")
        self.assertEqual(got["status"], "skip")


class IdempotencyTests(Base):
    def idem(self, source, filename="dags/case.py"):
        self.write(filename, source)
        return self.check([filename], "idempotency")

    def test_insert_overwrite_passes(self):
        got = self.idem('def load():\n    return "INSERT OVERWRITE TABLE t SELECT 1"\n')
        self.assertEqual(got["status"], "pass")
        self.assertIn("INSERT OVERWRITE", got["detail"])

    def test_merge_into_passes(self):
        got = self.idem('def load():\n    return "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET v = s.v"\n')
        self.assertEqual(got["status"], "pass")
        self.assertIn("MERGE INTO", got["detail"])

    def test_kw_if_exists_replace_passes(self):
        got = self.idem('def load(df, con):\n    df.to_sql("t", con=con, if_exists="replace")\n')
        self.assertEqual(got["status"], "pass")
        self.assertIn("if_exists=replace", got["detail"])

    def test_kw_mode_overwrite_passes(self):
        got = self.idem('def save(df):\n    write_table(df, mode="overwrite")\n')
        self.assertEqual(got["status"], "pass")

    def test_upsert_on_conflict_passes(self):
        got = self.idem(
            'def load():\n'
            '    return "INSERT INTO t (id, v) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET v = EXCLUDED.v"\n'
        )
        self.assertEqual(got["status"], "pass")
        self.assertIn("upsert", got["detail"])

    def test_delete_then_insert_passes(self):
        got = self.idem(
            'def load():\n'
            '    delete_sql = "DELETE FROM t WHERE ds = \'{{ ds }}\'"\n'
            '    insert_sql = "INSERT INTO t SELECT * FROM s WHERE ds = \'{{ ds }}\'"\n'
            '    return delete_sql, insert_sql\n'
        )
        self.assertEqual(got["status"], "pass")
        self.assertIn("delete+insert", got["detail"])

    def test_truncate_table_passes(self):
        got = self.idem('def load():\n    return ["TRUNCATE TABLE t", "INSERT INTO t SELECT 1"]\n')
        self.assertEqual(got["status"], "pass")
        self.assertIn("TRUNCATE TABLE", got["detail"])

    def test_bare_insert_into_fails(self):
        got = self.idem('def load():\n    return "INSERT INTO t SELECT 1"\n')
        self.assertEqual(got["status"], "fail")
        self.assertIn("INSERT INTO", got["detail"])

    def test_append_mode_fails(self):
        got = self.idem('def load(df, con):\n    df.to_sql("t", con=con, if_exists="append")\n')
        self.assertEqual(got["status"], "fail")
        self.assertIn("append", got["detail"])

    def test_mixed_overwrite_and_bare_insert_warns(self):
        got = self.idem(
            'def load():\n'
            '    good = "INSERT OVERWRITE TABLE a SELECT 1"\n'
            '    bad = "INSERT INTO b SELECT 1"\n'
        )
        self.assertEqual(got["status"], "warn")
        self.assertIn("verify every write", got["detail"])

    def test_write_without_idiom_warns(self):
        got = self.idem('def load(df, con):\n    df.to_sql("t", con=con)\n')
        self.assertEqual(got["status"], "warn")
        self.assertIn("to_sql", got["detail"])

    def test_update_without_idiom_warns(self):
        got = self.idem('def load():\n    return "UPDATE t SET v = 1 WHERE id = 2"\n')
        self.assertEqual(got["status"], "warn")

    def test_select_only_skips(self):
        got = self.idem('def query():\n    return "SELECT count(*) FROM t"\n')
        self.assertEqual(got["status"], "skip")
        self.assertIn("no write/load evidence", got["detail"])

    def test_pure_computation_skips(self):
        got = self.idem("def add(a, b):\n    return a + b\n")
        self.assertEqual(got["status"], "skip")

    def test_one_pass_one_skip_aggregates_pass(self):
        self.write("dags/load.py", 'def load():\n    return "INSERT OVERWRITE TABLE t SELECT 1"\n')
        self.write("dags/calc.py", "def add(a, b):\n    return a + b\n")
        got = self.check(["dags/load.py", "dags/calc.py"], "idempotency")
        self.assertEqual(got["status"], "pass")
        self.assertIn("1 file(s) skipped", got["detail"])

    def test_one_fail_one_pass_aggregates_fail(self):
        self.write("dags/good.py", 'def load():\n    return "INSERT OVERWRITE TABLE t SELECT 1"\n')
        self.write("dags/bad.py", 'def load():\n    return "INSERT INTO t SELECT 1"\n')
        got = self.check(["dags/good.py", "dags/bad.py"], "idempotency")
        self.assertEqual(got["status"], "fail")
        self.assertIn("dags/bad.py", got["detail"])


class BackfillTests(Base):
    def backfill(self, source, config=None):
        self.write("dags/case.py", source)
        return self.check(["dags/case.py"], "backfill", config)

    def test_catchup_false_passes(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            '    schedule="@daily",\n    catchup=False,'
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("catchup=False", got["detail"])

    def test_catchup_true_bounded_passes(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            "    end_date=datetime(2026, 2, 1, tzinfo=timezone.utc),\n"
            '    schedule="@daily",\n    catchup=True,'
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("bounded", got["detail"])

    def test_catchup_true_unbounded_warns(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            '    schedule="@daily",\n    catchup=True,'
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("no end_date", got["detail"])

    def test_catchup_unset_warns(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n    schedule="@daily",'
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("catchup not set explicitly", got["detail"])

    def test_catchup_dynamic_warns(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            '    schedule="@daily",\n    catchup=FLAG,',
            extra_imports="from cfg import FLAG\n",
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("not a static bool", got["detail"])

    def test_manual_schedule_dag_passes(self):
        src = build_dag('    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),')
        got = self.backfill(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("manual-schedule", got["detail"])

    def test_catchup_true_manual_schedule_warns(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n    catchup=True,'
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("catchup=True with no schedule", got["detail"])

    def test_hardcoded_date_literal_warns(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            '    schedule="@daily",\n    catchup=False,',
            '    PythonOperator(task_id="a", python_callable=_noop, op_kwargs={"sql": "SELECT 1 WHERE ds = \'2026-01-01\'"})\n',
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "warn")
        self.assertIn("2026-01-01", got["detail"])

    def test_templated_run_date_passes(self):
        src = build_dag(
            '    dag_id="x",\n    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),\n'
            '    schedule="@daily",\n    catchup=False,',
            '    PythonOperator(task_id="a", python_callable=_noop, op_kwargs={"sql": "SELECT 1 WHERE ds = \'{{ ds }}\'"})\n',
        )
        got = self.backfill(src)
        self.assertEqual(got["status"], "pass")
        self.assertIn("templating", got["detail"])

    def test_no_dag_and_no_date_evidence_skips(self):
        got = self.backfill("def add(a, b):\n    return a + b\n")
        self.assertEqual(got["status"], "skip")
        self.assertIn("no DAG definitions", got["detail"])


class DagBagTests(Base):
    def dagbag(self, config, files=None):
        if files is None:
            self.write("good.py", GOOD_DAG)
            files = ["good.py"]
        return self.check(files, "dagbag", config)

    def test_disabled_by_default_skips(self):
        self.assertEqual(self.dagbag({})["status"], "skip")
        self.assertEqual(self.dagbag({"dagbag": False})["status"], "skip")
        self.assertEqual(self.dagbag({"dagbag": {"enabled": False}})["status"], "skip")

    def test_invalid_enabled_type_fails(self):
        got = self.dagbag({"dagbag": {"enabled": "yes"}})
        self.assertEqual(got["status"], "fail")
        self.assertIn("enabled", got["detail"])

    def test_invalid_config_type_fails(self):
        got = self.dagbag({"dagbag": ["on"]})
        self.assertEqual(got["status"], "fail")
        self.assertIn("dagbag", got["detail"])

    def test_invalid_timeout_fails(self):
        got = self.dagbag({"dagbag": {"enabled": True, "timeout_seconds": "slow"}})
        self.assertEqual(got["status"], "fail")
        self.assertIn("timeout_seconds", got["detail"])

    def test_invalid_python_type_fails(self):
        got = self.dagbag({"dagbag": {"enabled": True, "python": 3}})
        self.assertEqual(got["status"], "fail")
        self.assertIn("python", got["detail"])

    def test_untrusted_python_fails(self):
        from unittest.mock import patch
        with patch.object(task_airflow, "DEFAULT_DAGBAG_PYTHON", str(self.root / "other")):
            got = self.dagbag({"dagbag": {"enabled": True, "python": sys.executable}})
        self.assertEqual(got["status"], "fail")
        self.assertIn("untrusted", got["detail"])

    def test_missing_python_fails(self):
        got = self.dagbag({"dagbag": {"enabled": True, "python": REAL_PYTHON + "-missing"}})
        self.assertEqual(got["status"], "fail")
        self.assertIn("not found", got["detail"])

class SourceHygieneTests(unittest.TestCase):
    def sources(self):
        module = HERE / "task_airflow.py"
        tests = HERE / "test_task_airflow.py"
        return {
            "task_airflow.py": module.read_text(encoding="utf-8"),
            "test_task_airflow.py": tests.read_text(encoding="utf-8"),
        }

    def test_python38_grammar(self):
        for name, text in self.sources().items():
            try:
                ast.parse(text, filename=name, feature_version=(3, 8))
            except TypeError:
                ast.parse(text, filename=name, feature_version=8)

    def test_no_comment_tokens(self):
        for name, text in self.sources().items():
            tokens = [tok for tok in tokenize.generate_tokens(io.StringIO(text).readline) if tok.type == tokenize.COMMENT]
            self.assertEqual(tokens, [], "%s contains comment tokens" % name)

    def test_no_forbidden_side_effect_tokens(self):
        text = self.sources()["task_airflow.py"].lower()
        for token in (
            "os.remove",
            "os.unlink",
            ".unlink(",
            "shutil",
            "rmtree",
            "pip install",
            "git ",
            "github",
            "urllib",
            "http.client",
            "socket",
            "requests",
        ):
            self.assertNotIn(token, text, "forbidden token in task_airflow.py: %s" % token)

    def test_trusted_interpreter_constant(self):
        self.assertEqual(task_airflow.DEFAULT_DAGBAG_PYTHON, os.environ.get("SV_TASK_AIRFLOW_PYTHON", sys.executable))

    def test_documented_check_names_match_module(self):
        self.assertEqual(task_airflow.CHECK_ORDER, EXPECTED_NAMES)
        self.assertEqual(task_airflow.STATUSES, ("pass", "fail", "warn", "skip"))


if __name__ == "__main__":
    unittest.main(verbosity=2)