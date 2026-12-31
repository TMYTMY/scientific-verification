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


class DataCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "data", *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_compare_exact_match_passes(self):
        write(self.root, "tableau.csv", "date,channel,gmv,orders\n2026-12-29,web,100.10,2\n2026-12-30,app,0.20,1\n")
        write(self.root, "sql.csv", "date,channel,gmv,orders\n2026-12-29,web,100.10,2\n2026-12-30,app,0.20,1\n")
        rep = self.run_cli("--compare", "tableau.csv", "sql.csv", "--key", "date,channel", "--sum", "gmv,orders", "--json")
        self.assertEqual(rep["verdict"], "pass")
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["date_coverage"]["status"], "pass")
        self.assertEqual(by_name["key_integrity"]["status"], "pass")
        self.assertEqual(by_name["sum:gmv"]["status"], "pass")

    def test_compare_catches_stale_date_dup_key_and_top_diffs(self):
        write(self.root, "tableau.csv",
              "date,channel,gmv\n"
              "2026-12-29,web,100.00\n"
              "2026-12-29,app,50.00\n"
              "2026-12-29,app,10.00\n")  # duplicate key!
        write(self.root, "sql.csv",
              "date,channel,gmv\n"
              "2026-12-29,web,120.00\n"
              "2026-12-30,web,30.00\n")  # extra date!
        rep = self.run_cli("--compare", "tableau.csv", "sql.csv", "--key", "date,channel", "--sum", "gmv", "--top", "2", "--json", code=1)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["date_coverage"]["status"], "fail")
        self.assertEqual(by_name["key_integrity"]["status"], "fail")
        self.assertEqual(by_name["sum:gmv"]["status"], "fail")
        self.assertIn("mismatched_groups=", by_name["sum:gmv"]["detail"])

    def test_compare_tolerance_and_decimal_precision(self):
        write(self.root, "a.csv", "k,v\n1,0.1\n2,0.2\n")
        write(self.root, "b.csv", "k,v\n1,0.1\n2,0.2\n")
        rep = self.run_cli("--compare", "a.csv", "b.csv", "--key", "k", "--sum", "v", "--tol", "0", "--json")
        self.assertEqual(rep["verdict"], "pass")
        write(self.root, "c.csv", "k,v\n1,0.1\n2,0.205\n")
        self.run_cli("--compare", "a.csv", "c.csv", "--key", "k", "--sum", "v", "--tol", "0.01", "--json")
        self.run_cli("--compare", "a.csv", "c.csv", "--key", "k", "--sum", "v", "--tol", "0.001", "--json", code=1)

    def test_sql_join_on_and_count_col_warn_not_blocked(self):
        write(self.root, "q.sql", "SELECT COUNT(u.email) FROM orders o LEFT JOIN users u ON o.user_id = u.id;\n")
        rep = self.run_cli("--sql", "q.sql", "--json", code=0)
        self.assertEqual(rep["verdict"], "pass")
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["sql_join"]["status"], "warn")
        self.assertEqual(by_name["sql_null"]["status"], "warn")
        # --strict-sql turns notices into failures
        self.run_cli("--sql", "q.sql", "--strict-sql", "--json", code=1)

    def test_sql_hard_hazards_fail(self):
        write(self.root, "bad.sql",
              "SELECT * FROM a JOIN b\n"
              "WHERE a.x = NULL\n"
              "  AND a.id NOT IN (SELECT id FROM c)\n"
              "  AND a.dt = CURRENT_DATE;\n")
        rep = self.run_cli("--sql", "bad.sql", "--json", code=1)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["sql_join"]["status"], "fail")
        self.assertEqual(by_name["sql_null"]["status"], "fail")
        self.assertEqual(by_name["sql_timezone"]["status"], "fail")

    def test_sql_using_and_cross_join_not_hard_fail(self):
        write(self.root, "ok.sql", "SELECT * FROM a JOIN b USING (id) CROSS JOIN c;\n")
        rep = self.run_cli("--sql", "ok.sql", "--json", code=0)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertNotEqual(by_name["sql_join"]["status"], "fail")

    def test_config_contract_clears_sql_join_when_fanout_passes(self):
        write(self.root, "sub/orders.csv", "id,cust_id,amt,day\n1,c1,10.50,2026-01-01\n2,c2,20.00,2026-01-02\n")
        write(self.root, "sub/dims.csv", "cust_id,name\nc1,Alice\nc2,Bob\n")
        write(self.root, "q.sql", "SELECT * FROM orders o LEFT JOIN dims d ON o.cust_id = d.cust_id;\n")
        cfg = write(self.root, "contract.json", json.dumps({
            "tables": {
                "orders": {"path": "sub/orders.csv", "schema": ["id", "cust_id", "amt", "day"], "types": {"id": "int", "amt": "decimal", "day": "date"}},
                "dims": {"path": "sub/dims.csv", "schema": ["cust_id", "name"]},
            },
            "uniqueness": [{"table": "orders", "columns": ["id"]}],
            "fanout": [{"left": "orders", "right": "dims", "left_columns": ["cust_id"], "right_columns": ["cust_id"]}],
            "missing_dates": [{"table": "orders", "column": "day", "start": "2026-01-01", "end": "2026-01-02"}],
            "null_loss": [{"table": "orders", "column": "cust_id", "allow": 0}],
            "sum": [{"table": "orders", "column": "amt", "equals": 30.50, "tolerance": 0}],
            "sql_files": ["q.sql"],
        }))
        rep = self.run_cli("--config", str(cfg), "--json", code=0)
        by_name = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by_name["sql_join"]["status"], "pass")
        self.assertIn("verified by passing fanout", by_name["sql_join"]["detail"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
