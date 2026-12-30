import tempfile
import unittest
from pathlib import Path

from test_task_airflow import Base, DagBagTests, REAL_PYTHON
from test_task_web import TaskWebTests, browser_config, by_name, task_web, write


class DagRuntime(Base):
    dagbag = DagBagTests.dagbag

    def test_real_venv_dagbag_passes(self):
        got = self.dagbag({"dagbag": True})
        self.assertEqual(got["status"], "pass")
        self.assertIn("sv_harness_dummy", got["detail"])
        self.assertIn("import error", got["detail"])
        self.assertIn("no project code parsed", got["detail"])

    def test_explicit_python_and_options_pass(self):
        got = self.dagbag({"dagbag": {"enabled": True, "python": REAL_PYTHON, "timeout_seconds": 90}})
        self.assertEqual(got["status"], "pass")

    def test_dagbag_does_not_execute_project_code(self):
        marker = self.root / "marker.txt"
        src = (
            "from datetime import datetime, timezone\n"
            "from pathlib import Path\n"
            "from airflow import DAG\n"
            "\n"
            'Path(%r).write_text("imported", encoding="utf-8")\n'
            'with DAG(dag_id="side_effect", start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), schedule="@daily", catchup=False) as dag:\n'
            "    pass\n" % str(marker)
        )
        self.write("dags/side_effect.py", src)
        got = self.dagbag({"dagbag": True}, ["dags/side_effect.py"])
        self.assertEqual(got["status"], "pass")
        self.assertFalse(marker.exists())


class BrowserRuntime(unittest.TestCase):
    assert_shape = TaskWebTests.assert_shape
    make_good_site = TaskWebTests.make_good_site

    def test_real_browser_good_site_passes_all_checks(self):
        cfg = browser_config(
            interactions=[
                {"name": "counter", "page": "index.html", "actions": [
                    {"action": "click", "selector": "#inc"},
                    {"action": "click", "selector": "#inc"},
                    {"action": "expect_text", "selector": "#count", "text": "2"}]},
                {"name": "form", "page": "index.html", "actions": [
                    {"action": "fill", "selector": "#name", "value": "Ada"},
                    {"action": "select", "selector": "#color", "value": "blue"},
                    {"action": "click", "selector": "#greet"},
                    {"action": "expect_text", "selector": "#greeting", "text": "Hello Ada"},
                    {"action": "expect_value", "selector": "#name", "value": "Ada"},
                    {"action": "expect_visible", "selector": "#greeting"}]},
            ],
            api_fixtures=[
                {"name": "hello renders", "page": "index.html",
                 "routes": [{"url": "**/api/hello", "method": "GET", "status": 200, "json": {"message": "hi"}}],
                 "actions": [{"action": "click", "selector": "#load"},
                             {"action": "expect_text", "selector": "#result", "text": "hi"}]},
                {"name": "request assertion", "page": "index.html",
                 "routes": {"**/api/check": {"status": 201, "json": {"ok": True, "items": [1, 2]}}},
                 "request": {"url": "/api/check", "method": "POST", "json": {"x": 1}},
                 "expect": {"status": 201, "json_contains": {"ok": True}, "text_contains": "items"}},
            ])
        self.assertIsNotNone(cfg, "Playwright required for integration tests")
        base = self.make_good_site()
        results = task_web.run(base, ["index.html"], cfg)
        self.assert_shape(results)
        checks = by_name(results)
        for name in ("browser_engine", "browser_page_load", "browser_blank", "browser_mobile_overflow",
                     "browser_console_errors", "browser_external_network", "browser_interactions",
                     "browser_api_fixtures"):
            self.assertEqual(checks[name]["status"], "pass", (name, checks[name]))
        self.assertIn("chromium", checks["browser_engine"]["detail"])

    def test_real_browser_bad_site_fails_each_behavior(self):
        cfg = browser_config(
            interactions=[{"name": "wrong counter", "page": "wide.html", "actions": [
                {"action": "click", "selector": "#btn"},
                {"action": "expect_text", "selector": "#out", "text": "9"}]}],
            api_fixtures=[{"name": "wrong expectation", "page": "wide.html",
                           "routes": [{"url": "**/api/x", "status": 200, "json": {"ok": True}}],
                           "request": {"url": "/api/x"},
                           "expect": {"status": 500, "json": {"ok": False}}}])
        self.assertIsNotNone(cfg, "Playwright required for integration tests")
        tmp = tempfile.TemporaryDirectory(prefix="task-web-bad-browser-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        write(base, "wide.html", """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<style>.wide{width:800px;height:20px;background:red}</style></head><body>
<h1>Wide</h1><div class="wide"></div>
<img src="https://example.invalid/pixel.png" alt="remote">
<button id="btn" type="button">Go</button><span id="out">0</span>
<script>console.error('boom'); document.getElementById('btn').addEventListener('click', function () { document.getElementById('out').textContent = '1'; });</script>
</body></html>""")
        write(base, "blank.html", "<!doctype html><html><body></body></html>")
        results = task_web.run(base, ["wide.html", "blank.html"], cfg)
        self.assert_shape(results)
        checks = by_name(results)
        self.assertEqual(checks["browser_page_load"]["status"], "pass")
        self.assertEqual(checks["browser_blank"]["status"], "fail")
        self.assertEqual(checks["browser_mobile_overflow"]["status"], "fail")
        self.assertEqual(checks["browser_console_errors"]["status"], "fail")
        self.assertEqual(checks["browser_external_network"]["status"], "fail")
        self.assertIn("blocked", checks["browser_external_network"]["detail"])
        self.assertIn("example.invalid", checks["browser_external_network"]["detail"])
        self.assertEqual(checks["browser_interactions"]["status"], "fail")
        self.assertEqual(checks["browser_api_fixtures"]["status"], "fail")


if __name__ == "__main__":
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls) for cls in (DagRuntime, BrowserRuntime))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
