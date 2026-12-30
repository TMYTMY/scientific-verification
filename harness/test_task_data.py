import csv
import io
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_data

ALLOWED = ("pass", "fail", "warn", "skip")
FAMILIES = (
    "sql_null",
    "sql_timezone",
    "sql_join",
    "schema_drift",
    "uniqueness",
    "fanout",
    "missing_dates",
    "null_loss",
    "sum",
    "tz_boundary",
)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def table(self, rel, header, rows):
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
        return self.write(rel, buffer.getvalue())

    def run_checks(self, paths, config):
        results = task_data.run(self.root, paths, config)
        self.assert_shape(results)
        return results

    def assert_shape(self, results):
        self.assertIsInstance(results, list)
        seen = set()
        for item in results:
            self.assertIsInstance(item, dict)
            self.assertEqual(sorted(item), ["detail", "name", "status"])
            self.assertIn(item["status"], ALLOWED)
            self.assertEqual(item["status"], item["status"].lower())
            self.assertIsInstance(item["name"], str)
            self.assertTrue(item["name"])
            self.assertIsInstance(item["detail"], str)
            self.assertNotIn(item["name"], seen)
            seen.add(item["name"])

    def by_name(self, results, name):
        for item in results:
            if item["name"] == name:
                return item
        self.fail("missing result " + name)

    def status(self, results, name):
        return self.by_name(results, name)["status"]

    def detail(self, results, name):
        return self.by_name(results, name)["detail"]

    def expect_config_fail(self, config, paths=None, needle=None):
        results = self.run_checks(paths or [], config)
        self.assertEqual(len(results), 1, results)
        self.assertEqual(results[0]["name"], "config")
        self.assertEqual(results[0]["status"], "fail")
        if needle is not None:
            self.assertIn(needle, results[0]["detail"])
        return results

    def single_table(self, header, rows, **sections):
        self.table("orders.csv", header, rows)
        config = {"tables": {"orders": {"path": "orders.csv", "schema": header}}}
        config.update(sections)
        return config


class SqlStaticTests(Base):
    def test_clean_sql_passes_all_families(self):
        self.write(
            "q.sql",
            "SELECT COUNT(*) AS n\n"
            "FROM orders\n"
            "WHERE created_at >= CAST('2026-01-01T00:00:00Z' AS TIMESTAMP);\n",
        )
        results = self.run_checks(["q.sql"], {})
        for name in ("sql_null", "sql_timezone", "sql_join"):
            self.assertEqual(self.status(results, name), "pass")
        self.assertIn("sql_files=1", self.detail(results, "sql_null"))

    def test_null_rules_warn(self):
        self.write(
            "q.sql",
            "SELECT COUNT(email) AS n, COUNT(*) AS all_rows\n"
            "FROM users\n"
            "WHERE status NOT IN (SELECT status FROM blocked)\n"
            "  AND note <> 'x'\n"
            "  AND deleted_at = NULL;\n",
        )
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_null"), "warn")
        detail = self.detail(results, "sql_null")
        for rule in (
            "not-in-subquery-drops-null",
            "not-equal-drops-null",
            "count-column-skips-null",
            "compare-with-null",
        ):
            self.assertIn(rule, detail)
        self.assertIn("q.sql:", detail)
        self.assertEqual(self.status(results, "sql_timezone"), "pass")
        self.assertEqual(self.status(results, "sql_join"), "pass")

    def test_count_expression_with_literal_warns(self):
        self.write("q.sql", "SELECT COUNT(1) AS n, COUNT(*) AS m FROM t;\n")
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_null"), "warn")
        self.assertIn("count-column-skips-null", self.detail(results, "sql_null"))
        self.assertIn("hits=1", self.detail(results, "sql_null"))

    def test_timezone_rules_warn(self):
        self.write(
            "q.sql",
            "SELECT * FROM orders WHERE created_at >= CURRENT_DATE;\n"
            "SELECT CAST(created_at AS DATE) AS d FROM orders;\n"
            "SELECT * FROM orders WHERE created_at >= NOW();\n",
        )
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_timezone"), "warn")
        detail = self.detail(results, "sql_timezone")
        self.assertIn("floating-time", detail)
        self.assertIn("date-truncation-without-timezone", detail)
        self.assertEqual(self.status(results, "sql_null"), "pass")
        self.assertEqual(self.status(results, "sql_join"), "pass")

    def test_timezone_marker_suppresses_truncation_warning(self):
        self.write(
            "q.sql",
            "SELECT CAST(created_at AT TIME ZONE 'UTC' AS DATE) AS d FROM orders;\n",
        )
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_timezone"), "pass")

    def test_join_rules_warn(self):
        self.write(
            "q.sql",
            "SELECT * FROM orders o JOIN dim_customer d ON o.customer_id = d.customer_id;\n"
            "SELECT * FROM orders o LEFT JOIN dim_customer d ON o.customer_id = d.customer_id"
            " WHERE d.customer_id IS NULL;\n"
            "SELECT * FROM orders CROSS JOIN dim_customer;\n",
        )
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_join"), "warn")
        detail = self.detail(results, "sql_join")
        self.assertIn("join-verify-key-uniqueness", detail)
        self.assertIn("join-without-on", detail)
        self.assertIn("hits=3", detail)
        self.assertEqual(self.status(results, "sql_null"), "pass")

    def test_join_on_next_line_reports_join_line(self):
        self.write(
            "q.sql",
            "SELECT *\nFROM orders o\nLEFT JOIN dim_customer d\n  ON o.customer_id = d.customer_id;\n",
        )
        results = self.run_checks(["q.sql"], {})
        self.assertEqual(self.status(results, "sql_join"), "warn")
        self.assertIn("q.sql:3:join-verify-key-uniqueness", self.detail(results, "sql_join"))

    def test_comments_and_literals_are_ignored(self):
        self.write(
            "q.sql",
            "-- DROP TABLE x; SELECT COUNT(a) FROM t WHERE a <> NULL OR b NOT IN (SELECT c FROM d)"
            " JOIN e\n"
            "/* JOIN f ON f.id = g.id CURRENT_DATE */\n"
            "SELECT 'JOIN t ON 1 = 1 <> CURRENT_DATE' AS label FROM orders;\n",
        )
        results = self.run_checks(["q.sql"], {})
        for name in ("sql_null", "sql_timezone", "sql_join"):
            self.assertEqual(self.status(results, name), "pass")

    def test_missing_sql_file_fails_instead_of_passing(self):
        results = self.run_checks(["missing.sql"], {})
        for name in ("sql_null", "sql_timezone", "sql_join"):
            self.assertEqual(self.status(results, name), "fail")
            self.assertIn("missing.sql", self.detail(results, name))

    def test_no_sql_paths_skip(self):
        results = self.run_checks([], {})
        for name in ("sql_null", "sql_timezone", "sql_join"):
            self.assertEqual(self.status(results, name), "skip")

    def test_sql_files_config_scan(self):
        self.write("extra/q.sql", "SELECT COUNT(a) FROM t;\n")
        results = self.run_checks([], {"sql_files": ["extra/q.sql"]})
        self.assertEqual(self.status(results, "sql_null"), "warn")
        self.assertIn("extra/q.sql:1:count-column-skips-null", self.detail(results, "sql_null"))

    def test_duplicate_sql_source_scanned_once(self):
        self.write("q.sql", "SELECT COUNT(a) FROM t;\n")
        results = self.run_checks(["q.sql"], {"sql_files": ["q.sql"]})
        self.assertIn("hits=1", self.detail(results, "sql_null"))
        self.assertIn("sql_files=1", self.detail(results, "sql_join"))

    def test_non_sql_paths_ignored_by_sql_scan(self):
        self.write("notes.txt", "SELECT COUNT(a) <> CURRENT_DATE JOIN\n")
        results = self.run_checks(["notes.txt"], {})
        for name in ("sql_null", "sql_timezone", "sql_join"):
            self.assertEqual(self.status(results, name), "skip")

    def test_paths_must_be_relative_local(self):
        for bad in (
            "../x.sql",
            "/abs/x.sql",
            "C:\\x.sql",
            "https://example.com/x.sql",
            "//host/share/x.sql",
            "",
            7,
        ):
            self.expect_config_fail({}, paths=[bad])
        self.expect_config_fail({}, paths="q.sql")

    def test_paths_tuple_accepted(self):
        self.write("q.sql", "SELECT COUNT(a) FROM t;\n")
        results = task_data.run(self.root, ("q.sql",), {})
        self.assert_shape(results)
        self.assertEqual(self.status(results, "sql_null"), "warn")


class ConfigValidationTests(Base):
    def test_config_must_be_object(self):
        self.expect_config_fail([], needle="must be an object")
        self.expect_config_fail("nope", needle="must be an object")

    def test_unknown_top_level_key(self):
        self.expect_config_fail({"uniquness": []}, needle="unknown keys")
        self.expect_config_fail({"tables": {}, "extra": 1}, needle="unknown keys")

    def test_root_must_exist(self):
        results = task_data.run(self.root / "nope", [], {})
        self.assert_shape(results)
        self.assertEqual(results[0]["name"], "config")
        self.assertEqual(results[0]["status"], "fail")

    def test_tables_section_validation(self):
        self.expect_config_fail({"tables": []}, needle="tables must be an object")
        self.expect_config_fail({"tables": {"t": {}}}, needle="needs path")
        self.expect_config_fail({"tables": {"t": {"path": "a.csv", "extra": 1}}}, needle="unknown keys")
        self.expect_config_fail({"tables": {"t": {"path": "a.csv", "schema": []}}}, needle="non-empty list")
        self.expect_config_fail(
            {"tables": {"t": {"path": "a.csv", "schema": ["a", "a"]}}}, needle="duplicate columns"
        )
        self.expect_config_fail(
            {"tables": {"t": {"path": "a.csv", "schema": ["a"], "types": {"a": "money"}}}},
            needle="unknown type",
        )
        self.expect_config_fail(
            {"tables": {"t": {"path": "a.csv", "schema": ["a"], "types": {"b": "int"}}}},
            needle="not in schema",
        )
        self.expect_config_fail({"tables": {"t": {"path": "../a.csv"}}}, needle="..")
        self.expect_config_fail({"tables": {"t": {"path": "/tmp/a.csv"}}}, needle="relative")
        self.expect_config_fail(
            {"tables": {"t": {"path": "https://example.com/a.csv"}}}, needle="local relative path"
        )
        self.expect_config_fail({"tables": {"t": {"path": "a.csv", "schema": "a"}}}, needle="non-empty list")

    def test_null_tokens_validation(self):
        self.expect_config_fail({"null_tokens": "x"}, needle="non-empty list")
        self.expect_config_fail({"null_tokens": []}, needle="non-empty list")
        self.expect_config_fail({"null_tokens": [1]}, needle="strings")

    def test_sql_files_validation(self):
        self.expect_config_fail({"sql_files": "q.sql"}, needle="must be a list")
        self.expect_config_fail({"sql_files": ["../q.sql"]}, needle="..")

    def test_uniqueness_validation(self):
        tables = {"t": {"path": "t.csv", "schema": ["a", "b"]}}
        self.expect_config_fail({"tables": tables, "uniqueness": "t"}, needle="must be a list")
        self.expect_config_fail({"tables": tables, "uniqueness": ["t"]}, needle="must be an object")
        self.expect_config_fail(
            {"tables": tables, "uniqueness": [{"table": "x", "columns": ["a"]}]}, needle="unknown table"
        )
        self.expect_config_fail(
            {"tables": tables, "uniqueness": [{"table": "t", "columns": ["z"]}]}, needle="unknown column"
        )
        self.expect_config_fail(
            {"tables": tables, "uniqueness": [{"table": "t", "columns": []}]}, needle="non-empty list"
        )
        self.expect_config_fail(
            {"tables": tables, "uniqueness": [{"table": "t", "columns": ["a", "a"]}]},
            needle="duplicate columns",
        )
        self.expect_config_fail(
            {"tables": tables, "uniqueness": [{"table": "t", "columns": ["a"], "x": 1}]},
            needle="unknown keys",
        )

    def test_fanout_validation(self):
        tables = {
            "l": {"path": "l.csv", "schema": ["k", "v"]},
            "r": {"path": "r.csv", "schema": ["k", "w"]},
        }
        good = {"left": "l", "right": "r", "left_columns": ["k"], "right_columns": ["k"]}
        self.expect_config_fail({"tables": tables, "fanout": "x"}, needle="must be a list")
        self.expect_config_fail(
            {"tables": tables, "fanout": [dict(good, left_columns=["k", "v"])]},
            needle="equal left and right key counts",
        )
        self.expect_config_fail({"tables": tables, "fanout": [dict(good, join="outer")]}, needle="left or inner")
        self.expect_config_fail(
            {"tables": tables, "fanout": [dict(good, right="missing")]}, needle="unknown table"
        )
        self.expect_config_fail(
            {"tables": tables, "fanout": [{"left": "l", "right": "r"}]}, needle="left_columns"
        )
        self.expect_config_fail(
            {"tables": tables, "fanout": [{"left": "l", "right": "r", "left_columns": ["k"], "right_columns": ["k"], "extra": 1}]},
            needle="unknown keys",
        )

    def test_missing_dates_validation(self):
        tables = {"t": {"path": "t.csv", "schema": ["day"]}}
        good = {"table": "t", "column": "day", "start": "2026-01-01", "end": "2026-01-02"}
        self.expect_config_fail({"tables": tables, "missing_dates": "x"}, needle="must be a list")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, start="2026-13-01")]}, needle="YYYY-MM-DD")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, start="20260101")]}, needle="YYYY-MM-DD")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, end="2025-12-31")]}, needle="start is after end")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, offset_hours=15)]}, needle="between -12 and 14")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, offset_hours="8")]}, needle="integer offset")
        self.expect_config_fail({"tables": tables, "missing_dates": [dict(good, column="z")]}, needle="unknown column")
        self.expect_config_fail({"tables": tables, "missing_dates": [{"table": "t", "column": "day", "start": "2026-01-01"}]}, needle=".end")

    def test_null_loss_validation(self):
        tables = {"t": {"path": "t.csv", "schema": ["a"]}}
        good = {"table": "t", "column": "a"}
        self.expect_config_fail({"tables": tables, "null_loss": "x"}, needle="must be a list")
        self.expect_config_fail({"tables": tables, "null_loss": [dict(good, allow=-1)]}, needle="non-negative integer")
        self.expect_config_fail({"tables": tables, "null_loss": [dict(good, allow=True)]}, needle="non-negative integer")
        self.expect_config_fail({"tables": tables, "null_loss": [dict(good, allow="0")]}, needle="non-negative integer")

    def test_sum_validation(self):
        tables = {
            "t": {"path": "t.csv", "schema": ["a", "day", "status"]},
            "u": {"path": "u.csv", "schema": ["a"]},
        }
        good = {"table": "t", "column": "a", "equals": 1}
        self.expect_config_fail({"tables": tables, "sum": "x"}, needle="must be a list")
        self.expect_config_fail({"tables": tables, "sum": [{"table": "t", "column": "a"}]}, needle="needs equals")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, equals=True)]}, needle="number or a source spec")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, equals=[])]}, needle="must not be empty")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, tolerance=-1)]}, needle=">= 0")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, tolerance="1")]}, needle="must be a number")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, start="2026-01-01", end="2026-01-02")]}, needle="range needs date_column")
        self.expect_config_fail({"tables": tables, "sum": [dict(good, start="2026-01-01")]}, needle="both start and end")
        self.expect_config_fail(
            {"tables": tables, "sum": [dict(good, date_column="day", start="2026-01-03", end="2026-01-02")]},
            needle="start is after end",
        )
        self.expect_config_fail(
            {"tables": tables, "sum": [dict(good, filter={"status": []})]}, needle="non-empty list"
        )
        self.expect_config_fail({"tables": tables, "sum": [dict(good, filter={})]}, needle="non-empty object")
        self.expect_config_fail(
            {"tables": tables, "sum": [dict(good, filter={"nope": ["x"]})]}, needle="unknown column"
        )
        self.expect_config_fail(
            {"tables": tables, "sum": [dict(good, equals={"table": "missing", "column": "a"})]},
            needle="unknown table",
        )
        self.expect_config_fail(
            {"tables": tables, "sum": [dict(good, equals={"table": "u", "column": "a", "extra": 1})]},
            needle="unknown keys",
        )
        self.expect_config_fail({"tables": tables, "sum": [{"table": "t", "column": "z", "equals": 1}]}, needle="unknown column")

    def test_tz_boundary_validation(self):
        tables = {"t": {"path": "t.csv", "schema": ["ts"]}}
        good = {"table": "t", "column": "ts", "offset_hours": 8, "date": "2026-01-15"}
        self.expect_config_fail({"tables": tables, "tz_boundary": "x"}, needle="must be a list")
        self.expect_config_fail({"tables": tables, "tz_boundary": [dict(good, offset_hours=15)]}, needle="between -12 and 14")
        self.expect_config_fail({"tables": tables, "tz_boundary": [{"table": "t", "column": "ts", "date": "2026-01-15"}]}, needle="integer offset")
        self.expect_config_fail({"tables": tables, "tz_boundary": [dict(good, date="2026-02-30")]}, needle="YYYY-MM-DD")
        self.expect_config_fail({"tables": tables, "tz_boundary": [dict(good, date="2026-01-15T00:00:00Z")]}, needle="YYYY-MM-DD")
        self.expect_config_fail({"tables": tables, "tz_boundary": [dict(good, column="z")]}, needle="unknown column")

    def test_invalid_config_returns_only_config_fail(self):
        self.write("q.sql", "SELECT COUNT(a) FROM t;\n")
        self.table("orders.csv", ["id"], [["1"]])
        results = self.expect_config_fail(
            {
                "tables": {"orders": {"path": "orders.csv", "schema": ["id"]}},
                "uniqueness": [{"table": "orders", "columns": ["missing"]}],
            },
            paths=["q.sql"],
        )
        self.assertEqual(len(results), 1)


class InputLoadingTests(Base):
    def config(self):
        return {
            "tables": {"orders": {"path": "orders.csv", "schema": ["id", "amount"]}},
            "uniqueness": [{"table": "orders", "columns": ["id"]}],
            "sum": [{"table": "orders", "column": "amount", "equals": 1}],
        }

    def test_missing_file_fails_inputs_and_checks(self):
        results = self.run_checks([], self.config())
        self.assertEqual(self.status(results, "input:orders"), "fail")
        self.assertIn("missing file", self.detail(results, "input:orders"))
        for name in ("schema_drift:orders", "uniqueness:orders.id", "sum:orders.amount"):
            self.assertEqual(self.status(results, name), "fail")

    def test_zero_byte_file_is_input_error(self):
        self.write("orders.csv", "")
        results = self.run_checks([], self.config())
        self.assertEqual(self.status(results, "input:orders"), "fail")
        self.assertIn("empty file", self.detail(results, "input:orders"))
        for name in ("schema_drift:orders", "uniqueness:orders.id", "sum:orders.amount"):
            self.assertEqual(self.status(results, name), "fail")

    def test_header_only_fails_every_check(self):
        self.table("orders.csv", ["id", "amount"], [])
        results = self.run_checks([], self.config())
        self.assertNotIn("input:orders", [item["name"] for item in results])
        for name in ("schema_drift:orders", "uniqueness:orders.id", "sum:orders.amount"):
            self.assertEqual(self.status(results, name), "fail")
            self.assertIn("no data rows", self.detail(results, name))

    def test_duplicate_header_is_input_error(self):
        self.write("orders.csv", "id,amount,amount\n1,2,3\n")
        results = self.run_checks([], self.config())
        self.assertEqual(self.status(results, "input:orders"), "fail")
        self.assertIn("duplicate column", self.detail(results, "input:orders"))

    def test_ragged_rows_fail_schema(self):
        self.write("orders.csv", "id,amount\n1,2\n2\n")
        results = self.run_checks([], self.config())
        self.assertNotIn("input:orders", [item["name"] for item in results])
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("ragged rows 1", self.detail(results, "schema_drift:orders"))

    def test_bad_encoding_is_input_error(self):
        (self.root / "orders.csv").write_bytes(b"id,amount\n1,\xff\xfe\n")
        results = self.run_checks([], self.config())
        self.assertEqual(self.status(results, "input:orders"), "fail")

    def test_utf8_bom_header_is_handled(self):
        self.write("orders.csv", "\ufeffid,amount\n1,2\n")
        results = self.run_checks([], self.config())
        self.assertEqual(self.status(results, "schema_drift:orders"), "pass")
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "pass")

    def test_table_path_must_stay_inside_root(self):
        self.write("orders.csv", "id,amount\n1,2\n")
        results = self.run_checks(
            [], {"tables": {"orders": {"path": "sub/../../orders.csv"}}, "uniqueness": [{"table": "orders", "columns": ["id"]}]}
        )
        self.assertEqual(results[0]["name"], "config")
        self.assertEqual(results[0]["status"], "fail")


class UniquenessTests(Base):
    def test_unique_key_passes(self):
        config = self.single_table(
            ["id", "amount"],
            [["1", "10"], ["2", "20"], ["3", "30"]],
            uniqueness=[{"table": "orders", "columns": ["id"]}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "pass")
        self.assertIn("distinct=3", self.detail(results, "uniqueness:orders.id"))

    def test_duplicate_key_fails_with_sample(self):
        config = self.single_table(
            ["id", "amount"],
            [["1", "10"], ["1", "11"], ["2", "20"]],
            uniqueness=[{"table": "orders", "columns": ["id"]}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "fail")
        detail = self.detail(results, "uniqueness:orders.id")
        self.assertIn("duplicates=1", detail)
        self.assertIn(json.dumps(["1"]), detail)

    def test_null_key_fails(self):
        config = self.single_table(
            ["id", "amount"],
            [["1", "10"], ["", "20"]],
            uniqueness=[{"table": "orders", "columns": ["id"]}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "fail")
        self.assertIn("null_keys=1", self.detail(results, "uniqueness:orders.id"))

    def test_composite_key_pass_and_fail(self):
        config = self.single_table(
            ["a", "b"],
            [["1", "x"], ["1", "y"], ["2", "x"]],
            uniqueness=[{"table": "orders", "columns": ["a", "b"]}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.a+b"), "pass")
        config = self.single_table(
            ["a", "b"],
            [["1", "x"], ["1", "x"]],
            uniqueness=[{"table": "orders", "columns": ["a", "b"]}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.a+b"), "fail")

    def test_duplicate_entry_names_are_unique(self):
        config = self.single_table(
            ["id"],
            [["1"]],
            uniqueness=[
                {"table": "orders", "columns": ["id"]},
                {"table": "orders", "columns": ["id"]},
            ],
        )
        results = self.run_checks([], config)
        names = [item["name"] for item in results]
        self.assertIn("uniqueness:orders.id", names)
        self.assertIn("uniqueness:orders.id:2", names)


class FanoutTests(Base):
    def fanout(self, left_rows, right_rows, spec=None, left_header=None, right_header=None):
        lh = left_header or ["id", "customer_id"]
        rh = right_header or ["customer_id", "name"]
        self.table("orders.csv", lh, left_rows)
        self.table("dim.csv", rh, right_rows)
        entry = spec or {
            "left": "orders",
            "right": "dim",
            "left_columns": ["customer_id"],
            "right_columns": ["customer_id"],
        }
        config = {
            "tables": {
                "orders": {"path": "orders.csv", "schema": lh},
                "dim": {"path": "dim.csv", "schema": rh},
            },
            "fanout": [entry],
        }
        return self.run_checks([], config)

    def test_one_to_one_passes(self):
        results = self.fanout([["1", "c1"], ["2", "c2"]], [["c1", "A"], ["c2", "B"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "pass")
        self.assertIn("before=2 after=2", self.detail(results, "fanout:orders->dim"))

    def test_duplicate_right_key_fails(self):
        results = self.fanout([["1", "c1"], ["2", "c2"]], [["c1", "A"], ["c1", "B"], ["c2", "C"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "fail")
        detail = self.detail(results, "fanout:orders->dim")
        self.assertIn("extra=1", detail)
        self.assertIn("before=2 after=3", detail)
        self.assertIn(json.dumps(["c1"]), detail)

    def test_left_join_unmatched_warns(self):
        results = self.fanout([["1", "c1"], ["2", "c9"]], [["c1", "A"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "warn")
        self.assertIn("unmatched=1", self.detail(results, "fanout:orders->dim"))

    def test_inner_join_unmatched_fails(self):
        results = self.fanout(
            [["1", "c1"], ["2", "c9"]], [["c1", "A"]], spec={"left": "orders", "right": "dim", "left_columns": ["customer_id"], "right_columns": ["customer_id"], "join": "inner"}
        )
        self.assertEqual(self.status(results, "fanout:orders->dim"), "fail")
        self.assertIn("after=1", self.detail(results, "fanout:orders->dim"))

    def test_left_null_key_warns(self):
        results = self.fanout([["1", "c1"], ["2", ""]], [["c1", "A"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "warn")
        self.assertIn("left_null_keys=1", self.detail(results, "fanout:orders->dim"))

    def test_right_null_key_warns(self):
        results = self.fanout([["1", "c1"]], [["c1", "A"], ["", "Z"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "warn")
        self.assertIn("right_null_keys=1", self.detail(results, "fanout:orders->dim"))

    def test_unreferenced_right_duplicates_warn(self):
        results = self.fanout([["1", "c1"]], [["c1", "A"], ["c5", "B"], ["c5", "C"]])
        self.assertEqual(self.status(results, "fanout:orders->dim"), "warn")
        detail = self.detail(results, "fanout:orders->dim")
        self.assertIn("right_duplicate_keys=1", detail)
        self.assertIn("extra=0", detail)

    def test_composite_keys(self):
        spec = {"left": "orders", "right": "dim", "left_columns": ["a", "b"], "right_columns": ["a", "b"]}
        results = self.fanout(
            [["1", "x"], ["1", "y"]],
            [["1", "x"], ["1", "y"]],
            spec=spec,
            left_header=["a", "b"],
            right_header=["a", "b", "v"],
        )
        self.assertEqual(self.status(results, "fanout:orders->dim"), "pass")
        results = self.fanout(
            [["1", "x"]],
            [["1", "x"], ["1", "x"]],
            spec=spec,
            left_header=["a", "b"],
            right_header=["a", "b", "v"],
        )
        self.assertEqual(self.status(results, "fanout:orders->dim"), "fail")

    def test_missing_right_table_fails_not_skips(self):
        self.table("orders.csv", ["id", "customer_id"], [["1", "c1"]])
        config = {
            "tables": {
                "orders": {"path": "orders.csv", "schema": ["id", "customer_id"]},
                "dim": {"path": "dim.csv", "schema": ["customer_id"]},
            },
            "fanout": [{"left": "orders", "right": "dim", "left_columns": ["customer_id"], "right_columns": ["customer_id"]}],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "fanout:orders->dim"), "fail")
        self.assertIn("dim", self.detail(results, "fanout:orders->dim"))


class MissingDatesTests(Base):
    def check(self, rows, start="2026-01-01", end="2026-01-03", column="day", offset=None):
        entry = {"table": "orders", "column": column, "start": start, "end": end}
        if offset is not None:
            entry["offset_hours"] = offset
        config = self.single_table(["day", "v"], rows, missing_dates=[entry])
        results = self.run_checks([], config)
        return results, "missing_dates:orders." + column

    def test_full_range_passes(self):
        results, name = self.check([["2026-01-01", "1"], ["2026-01-02", "2"], ["2026-01-03", "3"]])
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("expected_dates=3 present=3", self.detail(results, name))

    def test_gap_fails(self):
        results, name = self.check([["2026-01-01", "1"], ["2026-01-03", "3"]])
        self.assertEqual(self.status(results, name), "fail")
        detail = self.detail(results, name)
        self.assertIn("missing=1", detail)
        self.assertIn("2026-01-02", detail)

    def test_null_date_fails(self):
        results, name = self.check([["2026-01-01", "1"], ["", "2"], ["2026-01-03", "3"]])
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("bad_values=1", self.detail(results, name))

    def test_unparsable_date_fails(self):
        results, name = self.check([["2026-01-01", "1"], ["not-a-date", "2"], ["2026-01-03", "3"]])
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("bad_values=1", self.detail(results, name))

    def test_out_of_range_rows_are_reported_not_failed(self):
        results, name = self.check(
            [["2026-01-01", "1"], ["2026-01-02", "2"], ["2026-01-03", "3"], ["2026-02-01", "4"]]
        )
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("out_of_range=1", self.detail(results, name))

    def test_single_day_range(self):
        results, name = self.check([["2026-01-01", "1"]], start="2026-01-01", end="2026-01-01")
        self.assertEqual(self.status(results, name), "pass")
        results, name = self.check([["2026-01-02", "1"]], start="2026-01-01", end="2026-01-01")
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("2026-01-01", self.detail(results, name))

    def test_timestamp_with_offset_maps_local_date(self):
        rows = [["2026-01-14T16:30:00Z", "1"], ["2026-01-15T15:59:59Z", "2"]]
        results, name = self.check(rows, start="2026-01-15", end="2026-01-15", offset=8)
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("present=1", self.detail(results, name))
        rows = [["2026-01-14T15:59:59Z", "1"]]
        results, name = self.check(rows, start="2026-01-15", end="2026-01-15", offset=8)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("out_of_range=1", self.detail(results, name))

    def test_negative_offset_maps_local_date(self):
        rows = [["2026-01-15T04:59:59Z", "1"], ["2026-01-15T05:00:00Z", "2"]]
        results, name = self.check(rows, start="2026-01-15", end="2026-01-15", offset=-5)
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("present=1", self.detail(results, name))
        self.assertIn("out_of_range=1", self.detail(results, name))

    def test_date_only_values_with_offset(self):
        rows = [["2026-01-15", "1"]]
        results, name = self.check(rows, start="2026-01-15", end="2026-01-15", offset=8)
        self.assertEqual(self.status(results, name), "pass")


class NullLossTests(Base):
    def check(self, rows, allow=None):
        entry = {"table": "orders", "column": "email"}
        if allow is not None:
            entry["allow"] = allow
        config = self.single_table(["id", "email"], rows, null_loss=[entry])
        results = self.run_checks([], config)
        return results, "null_loss:orders.email"

    def test_no_nulls_passes(self):
        results, name = self.check([["1", "a"], ["2", "b"]])
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("nulls=0", self.detail(results, name))

    def test_nulls_fail(self):
        results, name = self.check([["1", ""], ["2", "b"]])
        self.assertEqual(self.status(results, name), "fail")
        detail = self.detail(results, name)
        self.assertIn("nulls=1", detail)
        self.assertIn("allow=0", detail)

    def test_allow_threshold(self):
        rows = [["1", ""], ["2", "b"]]
        results, name = self.check(rows, allow=1)
        self.assertEqual(self.status(results, name), "pass")
        results, name = self.check([["1", ""], ["2", ""]], allow=1)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("nulls=2", self.detail(results, name))

    def test_null_tokens_are_counted(self):
        rows = [["1", "NULL"], ["2", "\\N"], ["3", "null"], ["4", "x"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("nulls=3", self.detail(results, name))

    def test_empty_cell_is_null_with_custom_tokens(self):
        self.table("orders.csv", ["id", "email"], [["1", ""], ["2", "NA"]])
        config = {
            "null_tokens": ["NA"],
            "tables": {"orders": {"path": "orders.csv", "schema": ["id", "email"]}},
            "null_loss": [{"table": "orders", "column": "email"}],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "null_loss:orders.email"), "fail")
        self.assertIn("nulls=2", self.detail(results, "null_loss:orders.email"))

    def test_custom_null_tokens_replace_defaults(self):
        self.table("orders.csv", ["id", "email"], [["1", "NULL"], ["2", "NA"]])
        config = {
            "null_tokens": ["NA"],
            "tables": {"orders": {"path": "orders.csv", "schema": ["id", "email"]}},
            "null_loss": [{"table": "orders", "column": "email"}],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "null_loss:orders.email"), "fail")
        self.assertIn("nulls=1", self.detail(results, "null_loss:orders.email"))


class SumTests(Base):
    def test_decimal_sum_is_exact(self):
        config = self.single_table(
            ["id", "amount"],
            [["1", "0.1"], ["2", "0.2"]],
            sum=[{"table": "orders", "column": "amount", "equals": 0.3}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")
        self.assertIn("diff=0", self.detail(results, "sum:orders.amount"))

    def test_wrong_sum_fails(self):
        config = self.single_table(
            ["id", "amount"],
            [["1", "0.1"], ["2", "0.2"]],
            sum=[{"table": "orders", "column": "amount", "equals": 0.31}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")
        detail = self.detail(results, "sum:orders.amount")
        self.assertIn("sum=0.3", detail)
        self.assertIn("expected=0.31", detail)
        self.assertIn("diff=0.01", detail)

    def test_tolerance_boundary(self):
        rows = [["1", "10.00"], ["2", "5.001"]]
        config = self.single_table(
            ["id", "amount"], rows, sum=[{"table": "orders", "column": "amount", "equals": 15.0, "tolerance": 0.001}]
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")
        config = self.single_table(
            ["id", "amount"], rows, sum=[{"table": "orders", "column": "amount", "equals": 15.0, "tolerance": 0.0001}]
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")

    def test_filter_limits_rows(self):
        rows = [["1", "10", "kept"], ["2", "5", "kept"], ["3", "100", "dropped"]]
        config = self.single_table(
            ["id", "amount", "status"],
            rows,
            sum=[{"table": "orders", "column": "amount", "equals": 15, "filter": {"status": ["kept"]}}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")
        self.assertIn("rows=2", self.detail(results, "sum:orders.amount"))
        config = self.single_table(
            ["id", "amount", "status"],
            rows,
            sum=[{"table": "orders", "column": "amount", "equals": 15, "filter": {"status": ["other"]}}],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")
        self.assertIn("no rows matched", self.detail(results, "sum:orders.amount"))

    def test_date_range_limits_rows(self):
        rows = [["1", "2026-01-01", "10"], ["2", "2026-01-02", "5"], ["3", "2026-01-03", "7"]]
        config = self.single_table(
            ["id", "day", "amount"],
            rows,
            sum=[
                {
                    "table": "orders",
                    "column": "amount",
                    "equals": 15,
                    "date_column": "day",
                    "start": "2026-01-01",
                    "end": "2026-01-02",
                }
            ],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")
        self.assertIn("rows=2", self.detail(results, "sum:orders.amount"))
        config["sum"][0]["equals"] = 22
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")

    def test_timestamp_range_uses_utc_date(self):
        rows = [["1", "2026-01-15T00:00:00Z", "10"], ["2", "2026-01-14T23:59:59Z", "5"]]
        config = self.single_table(
            ["id", "ts", "amount"],
            rows,
            sum=[
                {
                    "table": "orders",
                    "column": "amount",
                    "equals": 10,
                    "date_column": "ts",
                    "start": "2026-01-15",
                    "end": "2026-01-15",
                }
            ],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")
        self.assertIn("rows=1", self.detail(results, "sum:orders.amount"))

    def test_bad_date_in_range_fails(self):
        rows = [["1", "nope", "10"]]
        config = self.single_table(
            ["id", "day", "amount"],
            rows,
            sum=[
                {
                    "table": "orders",
                    "column": "amount",
                    "equals": 10,
                    "date_column": "day",
                    "start": "2026-01-01",
                    "end": "2026-01-02",
                }
            ],
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")
        self.assertIn("bad_dates=1", self.detail(results, "sum:orders.amount"))

    def test_non_numeric_and_null_values_fail(self):
        config = self.single_table(
            ["id", "amount"], [["1", "abc"]], sum=[{"table": "orders", "column": "amount", "equals": 0}]
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")
        self.assertIn("non-numeric=1", self.detail(results, "sum:orders.amount"))
        config = self.single_table(
            ["id", "amount"], [["1", ""]], sum=[{"table": "orders", "column": "amount", "equals": 0}]
        )
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "fail")
        self.assertIn("non-numeric=1", self.detail(results, "sum:orders.amount"))

    def test_conservation_from_sources(self):
        self.table("total.csv", ["amount"], [["100"], ["40"]])
        self.table("retained.csv", ["amount"], [["60"], ["30"]])
        self.table("excluded.csv", ["amount"], [["40"], ["10"]])
        config = {
            "tables": {
                "total": {"path": "total.csv", "schema": ["amount"]},
                "retained": {"path": "retained.csv", "schema": ["amount"]},
                "excluded": {"path": "excluded.csv", "schema": ["amount"]},
            },
            "sum": [
                {
                    "table": "total",
                    "column": "amount",
                    "equals": [
                        {"table": "retained", "column": "amount"},
                        {"table": "excluded", "column": "amount"},
                    ],
                }
            ],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:total.amount"), "pass")
        detail = self.detail(results, "sum:total.amount")
        self.assertIn("sum=140", detail)
        self.assertIn("expected_from=", detail)
        self.table("excluded.csv", ["amount"], [["41"], ["10"]])
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:total.amount"), "fail")
        self.assertIn("expected=141", self.detail(results, "sum:total.amount"))

    def test_source_with_filter_and_empty_source(self):
        self.table("total.csv", ["amount"], [["30"]])
        self.table("retained.csv", ["amount", "status"], [["20", "kept"], ["99", "dropped"]])
        self.table("excluded.csv", ["amount"], [["10"]])
        config = {
            "tables": {
                "total": {"path": "total.csv", "schema": ["amount"]},
                "retained": {"path": "retained.csv", "schema": ["amount", "status"]},
                "excluded": {"path": "excluded.csv", "schema": ["amount"]},
            },
            "sum": [
                {
                    "table": "total",
                    "column": "amount",
                    "equals": [
                        {"table": "retained", "column": "amount", "filter": {"status": ["kept"]}},
                        {"table": "excluded", "column": "amount"},
                    ],
                }
            ],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:total.amount"), "pass")
        self.table("excluded.csv", ["amount"], [])
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:total.amount"), "fail")
        self.assertIn("source excluded", self.detail(results, "sum:total.amount"))


    def test_non_finite_equals_is_config_error(self):
        self.table("orders.csv", ["id", "amount"], [["1", "1"]])
        self.expect_config_fail(
            {
                "tables": {"orders": {"path": "orders.csv"}},
                "sum": [{"table": "orders", "column": "amount", "equals": float("nan")}],
            },
            needle="finite",
        )

    def test_decimal_arguments_are_accepted(self):
        self.table("orders.csv", ["id", "amount"], [["1", "0.1"], ["2", "0.2"]])
        config = {
            "tables": {"orders": {"path": "orders.csv"}},
            "sum": [
                {
                    "table": "orders",
                    "column": "amount",
                    "equals": Decimal("0.3"),
                    "tolerance": Decimal("0"),
                }
            ],
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "sum:orders.amount"), "pass")


class SchemaTests(Base):
    def test_typed_schema_passes(self):
        self.table(
            "orders.csv",
            ["id", "amount", "day", "ts", "name"],
            [["1", "10.5", "2026-01-01", "2026-01-01T00:00:00Z", "a"], ["2", "", "2026-01-02", "", ""]],
        )
        config = {
            "tables": {
                "orders": {
                    "path": "orders.csv",
                    "schema": ["id", "amount", "day", "ts", "name"],
                    "types": {
                        "id": "int",
                        "amount": "decimal",
                        "day": "date",
                        "ts": "timestamp",
                        "name": "string",
                    },
                }
            }
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "pass")
        self.assertIn("columns=5 rows=2", self.detail(results, "schema_drift:orders"))

    def test_missing_extra_and_order_drift_fail(self):
        self.table("orders.csv", ["id"], [["1"]])
        config = {"tables": {"orders": {"path": "orders.csv", "schema": ["id", "amount"]}}}
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("missing columns", self.detail(results, "schema_drift:orders"))
        self.table("orders.csv", ["id", "amount", "note"], [["1", "2", "x"]])
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("extra columns", self.detail(results, "schema_drift:orders"))
        self.assertIn('"note"', self.detail(results, "schema_drift:orders"))
        self.table("orders.csv", ["amount", "id"], [["2", "1"]])
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("column order differs", self.detail(results, "schema_drift:orders"))

    def test_type_drift_fails_for_each_kind(self):
        self.table(
            "orders.csv",
            ["id", "amount", "day", "ts"],
            [["x", "abc", "2026-13-01", "not-a-timestamp"]],
        )
        config = {
            "tables": {
                "orders": {
                    "path": "orders.csv",
                    "schema": ["id", "amount", "day", "ts"],
                    "types": {"id": "int", "amount": "decimal", "day": "date", "ts": "timestamp"},
                }
            }
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        detail = self.detail(results, "schema_drift:orders")
        self.assertIn("type drift", detail)
        for col in ("id", "amount", "day", "ts"):
            self.assertIn('"column": "' + col + '"', detail)

    def test_int_type_rejects_decimal_text(self):
        self.table("orders.csv", ["id"], [["1.5"]])
        config = {"tables": {"orders": {"path": "orders.csv", "schema": ["id"], "types": {"id": "int"}}}}
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("type drift", self.detail(results, "schema_drift:orders"))

    def test_types_only_config_checks_types_without_column_list(self):
        self.table("orders.csv", ["id", "amount"], [["1", "2"]])
        config = {
            "tables": {"orders": {"path": "orders.csv", "types": {"id": "int", "amount": "decimal"}}}
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "pass")

    def test_typed_column_missing_from_header_fails(self):
        self.table("orders.csv", ["id", "amount"], [["1", "2"]])
        config = {
            "tables": {
                "orders": {
                    "path": "orders.csv",
                    "types": {"amount": "decimal", "missing": "int"},
                }
            }
        }
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "schema_drift:orders"), "fail")
        self.assertIn("missing_column", self.detail(results, "schema_drift:orders"))

    def test_schema_declaration_absent_skips(self):
        self.table("orders.csv", ["id"], [["1"]])
        results = self.run_checks([], {"tables": {"orders": {"path": "orders.csv"}}})
        self.assertEqual(self.status(results, "schema_drift"), "skip")


class TzBoundaryTests(Base):
    def check(self, rows, offset=8, day="2026-01-15"):
        config = self.single_table(
            ["id", "ts"],
            rows,
            tz_boundary=[{"table": "orders", "column": "ts", "offset_hours": offset, "date": day}],
        )
        results = self.run_checks([], config)
        return results, "tz_boundary:orders.ts@" + day

    def test_window_boundaries_pass(self):
        rows = [
            ["1", "2026-01-14T16:00:00Z"],
            ["2", "2026-01-15T00:00:00+00:00"],
            ["3", "2026-01-15T15:59:59Z"],
        ]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "pass")
        detail = self.detail(results, name)
        self.assertIn("utc_window=[2026-01-14T16:00:00Z,2026-01-15T16:00:00Z)", detail)
        self.assertIn("inside=3", detail)

    def test_rows_outside_window_fail(self):
        rows = [
            ["1", "2026-01-14T15:59:59Z"],
            ["2", "2026-01-14T16:00:00Z"],
            ["3", "2026-01-15T16:00:00Z"],
        ]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        detail = self.detail(results, name)
        self.assertIn("outside=2", detail)
        self.assertIn("inside=1", detail)
        self.assertIn("2026-01-14T15:59:59Z", detail)

    def test_naive_timestamp_is_utc(self):
        rows = [["1", "2026-01-15 04:00:00"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "pass")

    def test_non_utc_offset_warns(self):
        rows = [["1", "2026-01-15T08:00:00+08:00"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "warn")
        detail = self.detail(results, name)
        self.assertIn("inside=1", detail)
        self.assertIn("non_utc_offsets=1", detail)

    def test_non_utc_offset_outside_fails(self):
        rows = [["1", "2026-01-14T23:00:00+08:00"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("outside=1", self.detail(results, name))

    def test_negative_offset_window(self):
        rows = [["1", "2026-01-15T04:59:59Z"]]
        results, name = self.check(rows, offset=-5)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("outside=1", self.detail(results, name))
        rows = [["1", "2026-01-15T05:00:00Z"], ["2", "2026-01-16T04:59:59Z"]]
        results, name = self.check(rows, offset=-5)
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("utc_window=[2026-01-15T05:00:00Z,2026-01-16T05:00:00Z)", self.detail(results, name))

    def test_zero_offset_window(self):
        rows = [["1", "2026-01-15T00:00:00Z"], ["2", "2026-01-15T23:59:59Z"]]
        results, name = self.check(rows, offset=0)
        self.assertEqual(self.status(results, name), "pass")
        self.assertIn("utc_window=[2026-01-15T00:00:00Z,2026-01-16T00:00:00Z)", self.detail(results, name))

    def test_compact_offset_is_accepted(self):
        rows = [["1", "2026-01-14T16:00:00+0000"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "pass")
        rows = [["1", "2026-01-14T16:00:00-0800"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "warn")
        self.assertIn("inside=1", self.detail(results, name))
        self.assertIn("non_utc_offsets=1", self.detail(results, name))
        rows = [["1", "2026-01-14T16:00:00+0800"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("outside=1", self.detail(results, name))

    def test_invalid_timestamps_fail(self):
        rows = [["1", ""], ["2", "not-a-timestamp"], ["3", "2026-01-15"], ["4", "2026-01-15T12:00:00Z"]]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        detail = self.detail(results, name)
        self.assertIn("invalid=3", detail)
        self.assertIn("inside=1", detail)

    def test_more_than_five_outside_rows_counts_all(self):
        rows = [["%d" % index, "2026-01-20T00:00:%02dZ" % index] for index in range(7)]
        results, name = self.check(rows)
        self.assertEqual(self.status(results, name), "fail")
        self.assertIn("outside=7", self.detail(results, name))


class ContractTests(Base):
    def test_empty_config_skips_all_families(self):
        results = self.run_checks([], {})
        self.assertEqual([item["name"] for item in results], list(FAMILIES))
        for item in results:
            self.assertEqual(item["status"], "skip")

    def test_only_configured_family_runs(self):
        config = self.single_table(["id"], [["1"]], uniqueness=[{"table": "orders", "columns": ["id"]}])
        results = self.run_checks([], config)
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "pass")
        for name in ("fanout", "missing_dates", "null_loss", "sum", "tz_boundary"):
            self.assertEqual(self.status(results, name), "skip")
        self.assertEqual(self.status(results, "schema_drift:orders"), "pass")

    def test_sql_warning_does_not_hide_data_checks(self):
        self.write("q.sql", "SELECT COUNT(a) FROM t;\n")
        config = self.single_table(["id"], [["1"]], uniqueness=[{"table": "orders", "columns": ["id"]}])
        results = self.run_checks(["q.sql"], config)
        self.assertEqual(self.status(results, "sql_null"), "warn")
        self.assertEqual(self.status(results, "uniqueness:orders.id"), "pass")

    def test_broken_project_has_no_pass(self):
        self.write("q.sql", "SELECT COUNT(x) FROM a JOIN b ON a.id = b.id WHERE a.ts >= CURRENT_DATE;\n")
        self.table(
            "orders.csv",
            ["id", "customer_id", "day", "amount", "ts", "extra"],
            [
                ["1", "c1", "2026-01-01", "10", "2026-01-15T12:00:00Z", "e"],
                ["1", "", "2026-01-03", "bad", "2026-01-14T15:00:00Z", "e"],
                ["3", "c9", "", "5", "2026-01-15T16:00:00Z", "e"],
            ],
        )
        self.table("dim.csv", ["customer_id", "name"], [["c1", "A"], ["c1", "B"]])
        config = {
            "tables": {
                "orders": {
                    "path": "orders.csv",
                    "schema": ["id", "customer_id", "day", "amount", "ts"],
                    "types": {"amount": "decimal", "ts": "timestamp"},
                },
                "dim": {"path": "dim.csv"},
            },
            "uniqueness": [{"table": "orders", "columns": ["id"]}],
            "fanout": [
                {
                    "left": "orders",
                    "right": "dim",
                    "left_columns": ["customer_id"],
                    "right_columns": ["customer_id"],
                }
            ],
            "missing_dates": [
                {"table": "orders", "column": "day", "start": "2026-01-01", "end": "2026-01-03"}
            ],
            "null_loss": [{"table": "orders", "column": "customer_id"}],
            "sum": [{"table": "orders", "column": "amount", "equals": 100}],
            "tz_boundary": [
                {"table": "orders", "column": "ts", "offset_hours": 8, "date": "2026-01-15"}
            ],
        }
        results = self.run_checks(["q.sql"], config)
        self.assertTrue(results)
        for item in results:
            self.assertIn(item["status"], ("fail", "warn"), item["name"] + ": " + item["detail"])
        failures = [item["name"] for item in results if item["status"] == "fail"]
        self.assertIn("schema_drift:orders", failures)
        self.assertIn("uniqueness:orders.id", failures)
        self.assertIn("fanout:orders->dim", failures)
        self.assertIn("missing_dates:orders.day", failures)
        self.assertIn("null_loss:orders.customer_id", failures)
        self.assertIn("sum:orders.amount", failures)
        self.assertIn("tz_boundary:orders.ts@2026-01-15", failures)
        self.assertEqual(self.status(results, "sql_null"), "warn")
        self.assertEqual(self.status(results, "sql_timezone"), "warn")
        self.assertEqual(self.status(results, "sql_join"), "warn")

    def test_repeated_runs_are_identical(self):
        self.write("q.sql", "SELECT COUNT(a) FROM t;\n")
        config = self.single_table(["id"], [["1"]], uniqueness=[{"table": "orders", "columns": ["id"]}])
        first = self.run_checks(["q.sql"], config)
        second = self.run_checks(["q.sql"], config)
        self.assertEqual(first, second)

    def test_module_has_no_network_or_subprocess_imports(self):
        source = Path(task_data.__file__).read_text(encoding="utf-8").lower()
        for token in ("urllib", "socket", "requests", "httpx", "http", "ftplib", "subprocess", "telnet"):
            self.assertNotIn(token, source)

    def test_module_uses_stdlib_only(self):
        source = Path(task_data.__file__).read_text(encoding="utf-8")
        self.assertIn("import csv", source)
        self.assertNotIn("import os", source)
        self.assertNotIn("pip", source)

    def test_detail_includes_file_line_and_rule(self):
        self.write("nested/q.sql", "\n\nSELECT COUNT(a) FROM t;\n")
        results = self.run_checks(["nested/q.sql"], {})
        detail = self.detail(results, "sql_null")
        self.assertIn("nested/q.sql:3:count-column-skips-null", detail)


if __name__ == "__main__":
    unittest.main()
