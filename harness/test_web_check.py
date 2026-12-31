import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name("run.py")
sys.path.insert(0, str(CLI.parent))
import web_check


def write(base, rel, text):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class WebCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "web", *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_static_good_site_and_non_html_args(self):
        write(self.root, "index.html", '<!doctype html><html><body><h1 id="top">Hi</h1><script src="app.js"></script><link rel="stylesheet" href="style.css"><a href="#top">top</a><a href="sub/page.html#sec">sub</a></body></html>')
        write(self.root, "sub/page.html", '<!doctype html><html><body><h2 id="sec">Sec</h2></body></html>')
        write(self.root, "app.js", "console.log('ok');\n")
        write(self.root, "style.css", "body{margin:0}\n")
        # Passing .html + .js + .css together must NOT fail
        rep = self.run_cli("index.html", "app.js", "style.css", "--json")
        self.assertEqual(rep["verdict"], "pass")
        # Passing only app.js must fall back to scanning root HTML
        rep2 = self.run_cli("app.js", "--json")
        self.assertEqual(rep2["verdict"], "pass")
        checks = {c["name"]: c for c in rep2["checks"]}
        self.assertEqual(checks["static_local_links"]["status"], "pass")

    def test_static_broken_link_and_anchor_fail(self):
        write(self.root, "index.html", '<!doctype html><html><body><a href="missing.html">x</a><a href="#nope">y</a><a href="../outside.html">z</a></body></html>')
        rep = self.run_cli("index.html", "--json", code=1)
        self.assertEqual(rep["verdict"], "fail")
        detail = {c["name"]: c["detail"] for c in rep["checks"]}["static_local_links"]
        self.assertIn("missing.html", detail)
        self.assertIn("missing anchor", detail)
        self.assertIn("escapes root", detail)

    def test_non_loopback_url_rejected(self):
        rep = self.run_cli("--url", "https://example.com", "--json", code=2)
        self.assertEqual(rep["verdict"], "error")
        self.assertEqual(rep["checks"][0]["name"], "loopback_only")

    def test_positional_live_url_rejected(self):
        rep = self.run_cli("https://example.com/index.html", "--json", code=2)
        self.assertEqual(rep["verdict"], "error")

    def test_missing_playwright_errors_clearly(self):
        write(self.root, "index.html", "<!doctype html><html><body>Hi</body></html>")
        rep = self.run_cli("--browser", "--python", "/nonexistent/python", "--json", code=2)
        self.assertEqual(rep["verdict"], "error")
        self.assertTrue(any(c["name"] == "playwright" for c in rep["checks"]))

    def test_host_allowed_glob_matching(self):
        self.assertTrue(web_check._host_allowed("cdn.digitaloceanspaces.com", ["*.digitaloceanspaces.com"]))
        self.assertTrue(web_check._host_allowed("api-uat.cardstation.app", ["api-uat.cardstation.app"]))
        self.assertFalse(web_check._host_allowed("evil.example.com", ["*.digitaloceanspaces.com"]))

    def test_is_loopback_url(self):
        self.assertTrue(web_check._is_loopback_url("http://127.0.0.1:3000/market"))
        self.assertTrue(web_check._is_loopback_url("http://localhost:3000"))
        self.assertTrue(web_check._is_loopback_url("http://[::1]:3000"))
        self.assertFalse(web_check._is_loopback_url("https://api.cardstation.app"))
        self.assertFalse(web_check._is_loopback_url("file:///etc/passwd"))

    def test_pure_ts_dir_no_html_skips_cleanly(self):
        write(self.root, "src/index.ts", "export const x = 1;\n")
        rep = self.run_cli("src/index.ts", "--json", code=0)
        self.assertEqual(rep["verdict"], "pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
