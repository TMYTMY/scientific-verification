"""Real Playwright Chromium integration tests for harness/web_check.py.

Run separately: python3 -B harness/integration_runtime.py
"""
import functools
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name("run.py")


def write(base, rel, text):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class _AppHandler(http.server.BaseHTTPRequestHandler):
    state = {"saved": "initial"}

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path == "/":
            body = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body><h1>Good Market</h1><div id="val">%s</div>
<button id="save" type="button">Save</button>
<script>
document.getElementById('save').addEventListener('click', async () => {
  await fetch('/api/save', {method: 'POST'});
  document.getElementById('val').textContent = 'persisted';
});
</script></body></html>""" % self.state["saved"]
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/api/board":
            data = b'{"error":"boom"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/bad":
            body = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<style>html,body{margin:0;overflow-x:hidden}.row{position:relative}.off{position:absolute;left:500px;width:120px;height:40px}</style></head>
<body><h1>Bad</h1><img src="/missing.png" alt="broken"><button class="off" type="button">Clipped</button>
<img src="https://example.invalid/pixel.png" alt="ext">
<script>console.error('boom'); console.warn('Hydration failed because server HTML did not match'); fetch('/api/board');</script>
</body></html>"""
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/next-err":
            data = b"<!doctype html><html><body>Application error: a client-side exception has occurred.</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            self.rfile.read(length)
        if self.path == "/api/save":
            self.state["saved"] = "persisted"
            data = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class WebRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AppHandler)
        cls.url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_good_route_with_reload_persistence(self):
        _AppHandler.state["saved"] = "initial"
        with tempfile.TemporaryDirectory() as td:
            spec = write(td, "spec.json", json.dumps({
                "interactions": [{
                    "name": "save persists across reload",
                    "route": "/",
                    "actions": [
                        {"action": "click", "selector": "#save"},
                        {"action": "expect_text", "selector": "#val", "text": "persisted"},
                    ],
                    "after_reload": [
                        {"action": "expect_text", "selector": "#val", "text": "persisted"},
                    ],
                }]
            }))
            p = subprocess.run(
                [sys.executable, "-B", str(CLI), "--repo", td, "web",
                 "--url", self.url, "--routes", "/", "--reload", "--spec", str(spec), "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            rep = json.loads(p.stdout)
            self.assertEqual(rep["verdict"], "pass")
            by_name = {c["name"]: c for c in rep["checks"]}
            self.assertEqual(by_name["interactions"]["status"], "pass")
            self.assertEqual(by_name["reload_persistence"]["status"], "pass")

    def test_bad_route_catches_overflow_hide_broken_img_hydration_500_ext(self):
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run(
                [sys.executable, "-B", str(CLI), "--repo", td, "web",
                 "--url", self.url, "--routes", "/bad", "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            rep = json.loads(p.stdout)
            by_name = {c["name"]: c for c in rep["checks"]}
            self.assertEqual(by_name["broken_images"]["status"], "fail")
            self.assertEqual(by_name["console_and_hydration"]["status"], "fail")
            self.assertIn("hydration", by_name["console_and_hydration"]["detail"].lower())
            self.assertEqual(by_name["network_errors"]["status"], "fail")
            self.assertIn("HTTP 500", by_name["network_errors"]["detail"])
            self.assertEqual(by_name["external_network"]["status"], "fail")
            self.assertEqual(by_name["layout_and_overflow"]["status"], "fail")
            self.assertIn("clipped interactive control", by_name["layout_and_overflow"]["detail"])

    def test_nextjs_error_page_fails_page_load(self):
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run(
                [sys.executable, "-B", str(CLI), "--repo", td, "web",
                 "--url", self.url, "--routes", "/next-err", "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            by_name = {c["name"]: c for c in json.loads(p.stdout)["checks"]}
            self.assertEqual(by_name["page_load"]["status"], "fail")
            self.assertIn("Next.js error", by_name["page_load"]["detail"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
