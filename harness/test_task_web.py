"""Tests for harness/task_web.py: static links, offline browser checks, interactions and API fixtures."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import task_web

STATUSES = {"pass", "fail", "warn", "skip"}
def write(base, rel, content):
    path = Path(base) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def by_name(results):
    return {item["name"]: item for item in results}


def playwright_python():
    candidates = [
        os.environ.get("SV_TASK_WEB_PLAYWRIGHT_PYTHON"),
        sys.executable,
    ]
    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        proc = subprocess.run([candidate, "-B", "-c", "import playwright"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if proc.returncode == 0:
            return candidate
    return None


def browsers_path(python):
    revision = ""
    code = (
        "import json, os, playwright\n"
        "path = os.path.join(os.path.dirname(playwright.__file__), 'driver', 'package', 'browsers.json')\n"
        "data = json.load(open(path, encoding='utf-8'))\n"
        "print(next((str(b['revision']) for b in data['browsers'] if b['name'] == 'chromium'), ''))\n"
    )
    proc = subprocess.run([python, "-B", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if proc.returncode == 0:
        revision = proc.stdout.strip()
    candidates = [
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
        os.path.join(os.path.expanduser("~"), ".cache", "ms-playwright"),
        os.path.join(os.path.expanduser("~"), ".pw-browsers"),
    ]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            names = os.listdir(candidate)
            if revision:
                wanted = ("chromium-" + revision, "chromium_headless_shell-" + revision)
                if any(name in names for name in wanted):
                    return candidate
            elif any(name.startswith("chromium") for name in names):
                return candidate
    return None


def browser_config(**extra):
    python = playwright_python()
    if not python:
        return None
    cfg = {"python": python, "timeout_ms": 10000, "settle_ms": 150}
    path = browsers_path(python)
    if path:
        cfg["browsers_path"] = path
    cfg.update(extra)
    return {"playwright": cfg}


GOOD_INDEX = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Good</title><link rel="stylesheet" href="style.css"></head>
<body><h1 id="top">Good page</h1>
<a href="sub/page.html#section">section</a>
<a href="#top">top</a>
<a href="https://example.com/external">external</a>
<a href="mailto:nobody@example.com">mail</a>
<img src="logo.svg" srcset="logo.svg 1x" alt="logo">
<form action="submit.html"><input id="name" aria-label="name"><select id="color"><option value="red">Red</option><option value="blue">Blue</option></select><button id="greet" type="button">Greet</button></form>
<p id="greeting">Hello</p>
<button id="inc" type="button">+</button><span id="count">0</span>
<button id="load" type="button">Load</button><div id="result"></div>
<script src="app.js"></script></body></html>
"""
GOOD_CSS = "body{margin:0;font-family:sans-serif;max-width:100%;overflow-wrap:anywhere}img{max-width:100%;height:auto}\n"
GOOD_JS = """let count = 0;
document.getElementById('inc').addEventListener('click', function () {
  count += 1;
  document.getElementById('count').textContent = String(count);
});
document.getElementById('greet').addEventListener('click', function () {
  document.getElementById('greeting').textContent = 'Hello ' + document.getElementById('name').value;
});
document.getElementById('load').addEventListener('click', async function () {
  const response = await fetch('/api/hello');
  const data = await response.json();
  document.getElementById('result').textContent = data.message;
});
"""
GOOD_LOGO = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16" fill="teal"/></svg>'
GOOD_SUB = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><h1 id="section">Section</h1><a href="../index.html">Back</a></body></html>
"""


class TaskWebTests(unittest.TestCase):
    def assert_shape(self, results):
        self.assertIsInstance(results, list)
        self.assertTrue(results)
        for item in results:
            self.assertEqual(set(item.keys()), {"name", "status", "detail"})
            self.assertIsInstance(item["name"], str)
            self.assertIn(item["status"], STATUSES)
            self.assertEqual(item["status"], item["status"].lower())
            self.assertIsInstance(item["detail"], str)

    def make_good_site(self):
        tmp = tempfile.TemporaryDirectory(prefix="task-web-good-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        write(base, "index.html", GOOD_INDEX)
        write(base, "style.css", GOOD_CSS)
        write(base, "app.js", GOOD_JS)
        write(base, "logo.svg", GOOD_LOGO)
        write(base, "sub/page.html", GOOD_SUB)
        write(base, "submit.html", "<!doctype html><html><body><h1>Submitted</h1></body></html>")
        return base

    def test_static_good_site_passes_and_skips_browser(self):
        base = self.make_good_site()
        results = task_web.run(base, ["."], {})
        self.assert_shape(results)
        checks = by_name(results)
        self.assertEqual(checks["no_live_url"]["status"], "pass")
        self.assertEqual(checks["input_paths"]["status"], "pass")
        self.assertEqual(checks["static_local_links"]["status"], "pass")
        self.assertIn("3 HTML", checks["input_paths"]["detail"])
        self.assertEqual(checks["browser_checks"]["status"], "skip")
        self.assertTrue(all(item["status"] in STATUSES for item in results))

    def test_static_bad_links_fail_with_named_targets(self):
        tmp = tempfile.TemporaryDirectory(prefix="task-web-bad-static-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        write(base, "index.html", """<!doctype html><html><body>
<a href="missing.html">missing</a>
<script src="missing.js"></script>
<a href="#nowhere">bad anchor</a>
<a href="empty/">no index</a>
<a href="../outside.html">escape</a>
<img src="missing.png">
</body></html>""")
        (base / "empty").mkdir()
        results = task_web.run(base, ["index.html"], {})
        self.assert_shape(results)
        checks = by_name(results)
        self.assertEqual(checks["static_local_links"]["status"], "fail")
        detail = checks["static_local_links"]["detail"]
        for needle in ("missing.html", "missing.js", "missing anchor", "empty/", "escapes root", "missing.png"):
            self.assertIn(needle, detail)

    def test_live_urls_are_rejected_and_never_opened(self):
        base = self.make_good_site()
        results = task_web.run(base, ["https://example.com/index.html"], {})
        self.assert_shape(results)
        checks = by_name(results)
        self.assertEqual(checks["no_live_url"]["status"], "fail")
        self.assertIn("https://example.com/index.html", checks["no_live_url"]["detail"])
        self.assertEqual(checks["browser_checks"]["status"], "skip")
        results2 = task_web.run(base, ["index.html"], {"base_url": "https://example.com/"})
        checks2 = by_name(results2)
        self.assertEqual(checks2["no_live_url"]["status"], "fail")
        self.assertEqual(checks2["browser_checks"]["status"], "skip")

    def test_missing_and_escaping_paths(self):
        base = self.make_good_site()
        results = task_web.run(base, ["nope.html", "../outside.html", "/etc/hosts"], {})
        self.assert_shape(results)
        checks = by_name(results)
        self.assertEqual(checks["input_paths"]["status"], "fail")
        self.assertIn("nope.html", checks["input_paths"]["detail"])
        self.assertIn("outside.html", checks["input_paths"]["detail"])
        self.assertIn("/etc/hosts", checks["input_paths"]["detail"])

    def test_playwright_unavailable_is_optional_or_required(self):
        base = self.make_good_site()
        optional = task_web.run(base, ["index.html"], {"playwright": {"enabled": True, "python": "/nonexistent/python"}})
        self.assert_shape(optional)
        self.assertEqual(by_name(optional)["browser_checks"]["status"], "skip")
        required = task_web.run(base, ["index.html"], {"playwright": {"enabled": True, "python": "/nonexistent/python", "required": True}})
        self.assertEqual(by_name(required)["browser_checks"]["status"], "fail")

if __name__ == "__main__":
    unittest.main(verbosity=2)