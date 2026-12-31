#!/usr/bin/env python3
"""Stateless web smoke verifier for Next.js/dev servers and static HTML+JS sites.

Python 3.8+, stdlib only. Playwright Chromium is invoked optionally in a subprocess.
"""
import fnmatch
import functools
import html.parser
import http.server
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

SKIP_DIRS = {
    ".git", "node_modules", ".next", "dist", "out",
    ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
}
HTML_SUFFIXES = (".html", ".htm")
TAG_ATTRS = {
    "a": ("href",),
    "area": ("href",),
    "link": ("href",),
    "script": ("src",),
    "img": ("src", "srcset"),
    "iframe": ("src",),
    "frame": ("src",),
    "embed": ("src",),
    "source": ("src", "srcset"),
    "audio": ("src",),
    "video": ("src", "poster"),
    "input": ("src",),
    "track": ("src",),
    "form": ("action",),
    "object": ("data",),
    "blockquote": ("cite",),
    "q": ("cite",),
    "del": ("cite",),
    "ins": ("cite",),
    "body": ("background",),
    "table": ("background",),
    "td": ("background",),
    "th": ("background",),
    "html": ("manifest",),
    "image": ("href", "xlink:href"),
    "use": ("href", "xlink:href"),
}
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
TEMPLATE_MARKERS = ("{{", "}}", "{%", "<%", "${")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_VIEWPORTS = [
    {"name": "desktop", "width": 1280, "height": 800},
    {"name": "mobile", "width": 390, "height": 844},
]
NEXT_ERROR_MARKERS = (
    "application error: a client-side exception",
    "unhandled runtime error",
    "this page could not be found",
    "__next_error__",
)
HYDRATION_MARKERS = (
    "hydration failed",
    "didn't match",
    "did not match",
    "hydration mismatch",
)


def _result(name, status, detail):
    return {"name": str(name), "status": status, "detail": str(detail)}


def _short(value, limit=260):
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _is_loopback_url(url):
    text = str(url or "").strip()
    if not text:
        return False
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in LOOPBACK_HOSTS


def _is_live_url(value):
    return bool(re.match(r"^(?:https?:)?//", str(value).strip(), re.I))


def _is_external_or_special(ref):
    text = ref.strip()
    if not text or text.startswith("//") or SCHEME_RE.match(text):
        return True
    return any(marker in text for marker in TEMPLATE_MARKERS)


def _parse_viewport(raw):
    m = re.match(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$", str(raw))
    if not m:
        raise ValueError("invalid viewport %r (expected WxH, e.g. 390x844)" % (raw,))
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        raise ValueError("viewport dimensions must be positive: %r" % (raw,))
    name = "mobile" if w <= 500 else ("desktop" if w >= 1000 else "%dx%d" % (w, h))
    return {"name": name, "width": w, "height": h}


def _host_allowed(hostname, patterns):
    host = (hostname or "").lower()
    if not host:
        return False
    return any(fnmatch.fnmatch(host, pat.lower().strip()) for pat in patterns if pat.strip())


def _within_root(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


class _LinkParser(html.parser.HTMLParser):
    def __init__(self):
        html.parser.HTMLParser.__init__(self, convert_charrefs=True)
        self.links = []
        self.anchors = set()
        self.base = None

    def handle_starttag(self, tag, attrs):
        values = {}
        for key, value in attrs:
            if value is not None:
                values[key.lower()] = value
        if values.get("id"):
            self.anchors.add(values["id"])
        if tag == "a" and values.get("name"):
            self.anchors.add(values["name"])
        if tag == "base" and self.base is None and values.get("href"):
            self.base = values["href"]
        for attr in TAG_ATTRS.get(tag, ()):
            if attr in values:
                self.links.append((attr, values[attr]))


def _parse_html(path):
    parser = _LinkParser()
    try:
        parser.feed(path.read_bytes().decode("utf-8-sig", errors="replace"))
        parser.close()
    except Exception:
        pass
    return parser


def _iter_srcset(value):
    for part in value.split(","):
        item = part.strip()
        if item:
            yield item.split()[0]


def _resolve_ref(root, page, base_dir, ref):
    text = ref.strip()
    split = urlsplit(text)
    fragment = split.fragment
    if text.startswith("#") or not split.path:
        return page, None, fragment
    rel_path = unquote(split.path)
    candidate = (root / rel_path.lstrip("/")) if rel_path.startswith("/") else (base_dir / rel_path)
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    if not _within_root(resolved, root):
        return None, "escapes root", fragment
    if resolved.is_dir():
        for name in ("index.html", "index.htm"):
            option = resolved / name
            if option.is_file():
                return option, None, fragment
        return None, "directory has no index.html", fragment
    if not resolved.is_file():
        return None, "not found", fragment
    return resolved, None, fragment


def _scan_dir_html(root):
    pages = set()
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".git"))
        for name in sorted(files):
            if name.lower().endswith(HTML_SUFFIXES):
                pages.add((Path(current) / name).resolve().relative_to(root).as_posix())
    return sorted(pages)


def _collect_pages(root, paths):
    """Collect HTML pages; silently skip non-HTML assets (e.g. .js/.css/.ts) and fall back to scanning root."""
    errors = []
    live = []
    pages = set()
    skipped_non_html = []
    if not paths:
        return _scan_dir_html(root), errors, live, skipped_non_html
    for raw in paths:
        text = str(raw).strip()
        if not text:
            continue
        if _is_live_url(text):
            live.append(text)
            continue
        if os.path.isabs(text) or text.startswith("~"):
            errors.append("%s: path must be relative to root" % text)
            continue
        rel = text.replace("\\", "/")
        if ".." in PurePosixPath(rel).parts:
            errors.append("%s: path escapes root" % text)
            continue
        candidate = root / rel
        if any(ch in rel for ch in "*?["):
            matches = sorted(root.glob(rel))
            if not matches:
                errors.append("%s: glob matched nothing" % text)
            for match in matches:
                _add_candidate(root, match, pages, errors, skipped_non_html)
            continue
        _add_candidate(root, candidate, pages, errors, skipped_non_html)
    if not pages and not errors and not live and skipped_non_html:
        # Caller passed only .js/.css/.ts files -> scan existing HTML pages under root.
        pages.update(_scan_dir_html(root))
    return sorted(pages), errors, live, skipped_non_html


def _add_candidate(root, candidate, pages, errors, skipped_non_html):
    try:
        resolved = candidate.resolve()
    except OSError:
        errors.append("%s: cannot resolve" % candidate)
        return
    if not _within_root(resolved, root):
        errors.append("%s: path escapes root" % candidate)
        return
    if resolved.is_dir():
        for current, dirs, files in os.walk(resolved):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                if name.lower().endswith(HTML_SUFFIXES):
                    pages.add((Path(current) / name).resolve().relative_to(root).as_posix())
    elif resolved.is_file():
        if resolved.suffix.lower() in HTML_SUFFIXES:
            pages.add(resolved.relative_to(root).as_posix())
        else:
            skipped_non_html.append(resolved.relative_to(root).as_posix())
    else:
        errors.append("%s: not found" % candidate)


def _scan_links(root, pages):
    cache = {rel: _parse_html(root / rel) for rel in pages}
    broken = []
    checked = 0
    for rel in pages:
        page_path = root / rel
        parser = cache[rel]
        base_dir = page_path.parent
        if parser.base and not _is_external_or_special(parser.base):
            bp = unquote(urlsplit(parser.base.strip()).path or "")
            if bp:
                base_dir = (root / bp.lstrip("/")) if bp.startswith("/") else (page_path.parent / bp)
                if not bp.endswith("/") and base_dir.suffix:
                    base_dir = base_dir.parent
        for attr, raw in parser.links:
            values = _iter_srcset(raw) if attr == "srcset" else [raw]
            for value in values:
                ref = value.strip()
                if _is_external_or_special(ref) or ref == "#" or ref.startswith("#/"):
                    continue
                if attr == "action" and ref in (".", "./"):
                    continue
                checked += 1
                target, reason, fragment = _resolve_ref(root, page_path, base_dir, ref)
                if reason:
                    broken.append("%s %s=%r (%s)" % (rel, attr, ref, reason))
                    continue
                if not fragment or fragment.startswith("/"):
                    continue
                if target is None or target.suffix.lower() not in HTML_SUFFIXES:
                    continue
                try:
                    target_rel = target.resolve().relative_to(root).as_posix()
                except Exception:
                    continue
                target_parser = cache.get(target_rel)
                if target_parser is None:
                    target_parser = _parse_html(target)
                    cache[target_rel] = target_parser
                anchor = unquote(fragment)
                if anchor not in target_parser.anchors:
                    broken.append("%s %s=%r (missing anchor on %s)" % (rel, attr, ref, target_rel))
    return broken, checked


def _playwright_version(python):
    if not python or not (os.path.isfile(python) or shutil.which(python)):
        return None
    code = (
        "import importlib.metadata as m\n"
        "try:\n"
        "    print(m.version('playwright'))\n"
        "except Exception:\n"
        "    import playwright\n"
        "    print(getattr(playwright, '__version__', 'unknown'))\n"
    )
    try:
        proc = subprocess.run(
            [python, "-B", "-c", code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=15, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    lines = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()
    return lines[-1].strip() if lines else None


def _select_python(explicit=None):
    if explicit:
        ver = _playwright_version(explicit)
        return (explicit, ver) if ver else (None, None)
    candidates = []
    for env_key in ("SV_WEB_PYTHON", "SV_TASK_WEB_PLAYWRIGHT_PYTHON"):
        val = os.environ.get(env_key)
        if val:
            candidates.append(val)
    for env_key in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        prefix = os.environ.get(env_key)
        if prefix:
            candidates.append(os.path.join(prefix, "bin", "python3"))
            candidates.append(os.path.join(prefix, "bin", "python"))
            candidates.append(os.path.join(prefix, "Scripts", "python.exe"))
    candidates.extend([sys.executable, shutil.which("python3") or "", shutil.which("python") or ""])
    seen = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        ver = _playwright_version(cand)
        if ver:
            return cand, ver
    return None, None


class _QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        return


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return


def _start_static_server(root):
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = _QuietServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.daemon = True
    thread.start()
    return server, "http://127.0.0.1:%d" % port


def _start_custom_server(cmd_str, cwd, url, timeout_s=30):
    argv = shlex.split(cmd_str, posix=(os.name != "nt"))
    if not argv:
        raise ValueError("--start command is empty")
    kwargs = {
        "cwd": str(cwd),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("server exited early with code %d" % proc.returncode)
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status < 500:
                    return proc
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                return proc
            last_err = exc
        except Exception as exc:
            last_err = exc
        time.sleep(0.25)
    _stop_process(proc)
    raise RuntimeError("server did not become ready at %s within %ss (%s)" % (url, timeout_s, last_err))


def _stop_process(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass


_BROWSER_SCRIPT = r'''
import fnmatch
import json
import sys
import time
from urllib.parse import quote, urlsplit
from playwright.sync_api import sync_playwright

def short(value, limit=240):
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[:limit - 3] + "..."

JOB = json.loads(sys.stdin.read())
BASE_URL = JOB["base_url"].rstrip("/")
BASE_PARSED = urlsplit(BASE_URL)
ROUTES = JOB["routes"]
VIEWPORTS = JOB["viewports"]
TIMEOUT_MS = int(JOB["timeout_ms"])
SETTLE_MS = int(JOB["settle_ms"])
TOL = float(JOB["overflow_tol"])
ALLOW_READ = [str(p).lower() for p in JOB["allow_read_hosts"]]
IGNORE_CONSOLE = [str(x) for x in JOB["ignore_console"]]
IGNORE_STATUS = set(int(x) for x in JOB["ignore_status"])
DO_RELOAD = bool(JOB["reload"])
NEXT_MARKERS = JOB["next_error_markers"]
HYDRATION_MARKERS = JOB["hydration_markers"]
SPEC = JOB.get("spec") or {}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

def is_loopback(url):
    try:
        p = urlsplit(url)
        if p.scheme in ("data", "blob", "about"):
            return True
        if p.scheme not in ("http", "https", "ws", "wss"):
            return False
        return (p.hostname or "").lower() in LOOPBACK
    except Exception:
        return False

def host_allowed(url):
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    return any(fnmatch.fnmatch(host, pat) for pat in ALLOW_READ)

def route_url(route):
    r = str(route or "/")
    if r.startswith("/"):
        return BASE_URL + r
    return BASE_URL + "/" + quote(r, safe="/?=#&")

METRICS_JS = r"""
(tol) => {
  const de = document.documentElement;
  const body = document.body;
  const vw = de ? de.clientWidth : window.innerWidth;
  const scrollWidth = Math.max(de ? de.scrollWidth : 0, body ? body.scrollWidth : 0);
  const offenders = [];
  const clipped = [];
  const brokenImages = [];
  function inScrollableAncestor(el) {
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const ox = window.getComputedStyle(cur).overflowX;
      if (ox === 'auto' || ox === 'scroll') return true;
      cur = cur.parentElement;
    }
    return false;
  }
  function labelOf(el) {
    let name = el.tagName.toLowerCase();
    if (el.id) name += '#' + el.id;
    else if (el.className && typeof el.className === 'string') {
      const c = el.className.trim().split(/\s+/).slice(0, 2).join('.');
      if (c) name += '.' + c;
    }
    return name;
  }
  if (body) {
    for (const el of body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      const s = window.getComputedStyle(el);
      if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none' || s.opacity === '0') continue;
      if (r.right > vw + tol || r.left < -tol) {
        if (offenders.length < 5) {
          offenders.push({element: labelOf(el), left: Math.round(r.left), right: Math.round(r.right)});
        }
        const isInteractive = el.matches('button, a, input, select, [role="button"]');
        if (isInteractive && !inScrollableAncestor(el) && clipped.length < 5) {
          clipped.push({element: labelOf(el), left: Math.round(r.left), right: Math.round(r.right), vw: vw});
        }
      }
    }
    for (const img of body.querySelectorAll('img[src]')) {
      const s = window.getComputedStyle(img);
      const r = img.getBoundingClientRect();
      if (s.display === 'none' || s.visibility === 'hidden') continue;
      if (img.complete && img.naturalWidth === 0) {
        brokenImages.push(img.currentSrc || img.getAttribute('src') || '?');
      }
    }
  }
  const text = body ? (body.innerText || '').trim() : '';
  const media = Array.from(document.querySelectorAll('canvas,svg,video,iframe,object,embed,img')).some((el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 || el.tagName.toLowerCase() === 'svg';
  });
  const hasNextError = !!document.querySelector('#__next_error__');
  return {
    vw: vw,
    scroll_width: scrollWidth,
    overflow_px: Math.max(0, scrollWidth - vw),
    offenders: offenders,
    clipped: clipped,
    broken_images: brokenImages.slice(0, 8),
    blank: !body || (text.length === 0 && !media),
    text_sample: text.slice(0, 1000).toLowerCase(),
    has_next_error: hasNextError,
  };
}
"""

def wait_for_text(locator, expected, exact, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = None
    while True:
        try:
            if locator.count() > 0:
                last = locator.first.inner_text(timeout=min(1000, timeout_ms))
        except Exception as exc:
            last = "<error: %s>" % short(exc, 80)
        if last is not None:
            if (exact and last.strip() == str(expected).strip()) or (not exact and str(expected) in last):
                return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(0.05)

def run_action(page, act):
    kind = str(act.get("action") or act.get("type") or "").lower()
    sel = act.get("selector") or act.get("target")
    val = act.get("value", act.get("text"))
    tmo = int(act.get("timeout_ms", TIMEOUT_MS))
    if kind == "click":
        page.click(sel, timeout=tmo)
    elif kind == "fill":
        page.fill(sel, "" if val is None else str(val), timeout=tmo)
    elif kind == "select":
        page.select_option(sel, str(val), timeout=tmo)
    elif kind == "press":
        key = act.get("key") or val
        if sel:
            page.press(sel, str(key), timeout=tmo)
        else:
            page.keyboard.press(str(key))
    elif kind == "wait":
        ms = act.get("ms", val)
        if ms is not None:
            page.wait_for_timeout(int(ms))
        else:
            page.wait_for_selector(sel, timeout=tmo)
    elif kind == "expect_text":
        ok, last = wait_for_text(page.locator(sel), val, bool(act.get("exact", False)), tmo)
        if not ok:
            raise AssertionError("expect_text %s: want %r, got %r" % (sel, val, short(last, 120)))
    elif kind == "expect_value":
        got = page.locator(sel).first.input_value(timeout=tmo)
        if got != str(val):
            raise AssertionError("expect_value %s: want %r, got %r" % (sel, val, got))
    elif kind == "expect_visible":
        page.locator(sel).first.wait_for(state="visible", timeout=tmo)
    elif kind == "expect_hidden":
        page.locator(sel).first.wait_for(state="hidden", timeout=tmo)
    elif kind == "expect_count":
        got = page.locator(sel).count()
        if got != int(act.get("count", val)):
            raise AssertionError("expect_count %s: want %s, got %s" % (sel, act.get("count", val), got))
    elif kind == "expect_url":
        if str(val) not in page.url:
            raise AssertionError("expect_url: want %r in %r" % (val, page.url))
    elif kind == "expect_js":
        expr = act.get("expression") or val
        got = page.evaluate(expr)
        if "expected" in act and got != act["expected"]:
            raise AssertionError("expect_js %s: want %r, got %r" % (expr, act["expected"], got))
        elif "expected" not in act and not got:
            raise AssertionError("expect_js %s returned falsy: %r" % (expr, got))
    else:
        raise ValueError("unknown spec action %r" % kind)

def register_mock_routes(context, routes_cfg):
    items = []
    if isinstance(routes_cfg, dict):
        for pat, val in routes_cfg.items():
            spec = dict(val) if isinstance(val, dict) else {"body": str(val)}
            spec.setdefault("url", pat)
            items.append(spec)
    elif isinstance(routes_cfg, list):
        items.extend(x for x in routes_cfg if isinstance(x, dict))
    for spec in reversed(items):
        pat = str(spec.get("url") or spec.get("pattern") or "")
        if not pat:
            continue
        if "*" not in pat and pat.startswith("/"):
            pat = "**" + pat + "*"
        def handler(route, request, spec=spec):
            wanted = str(spec.get("method", "")).upper()
            if wanted and request.method.upper() != wanted:
                route.fallback()
                return
            status = int(spec.get("status", 200))
            headers = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
            if "json" in spec:
                body = json.dumps(spec["json"])
                headers.setdefault("content-type", "application/json; charset=utf-8")
            else:
                body = str(spec.get("body", spec.get("text", "")))
            route.fulfill(status=status, headers=headers, body=body)
        context.route(pat, handler)

def main():
    out = {
        "engine": {},
        "page_load": [],
        "blank": [],
        "broken_images": [],
        "console_and_hydration": [],
        "network_errors": [],
        "external_network": [],
        "layout_and_overflow": [],
        "interactions": [],
        "reload_persistence": [],
        "local_requests": 0,
    }
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=[
                "--disable-background-networking", "--disable-component-update",
                "--disable-sync", "--no-first-run",
            ])
        except Exception as exc:
            out["fatal"] = short(exc, 500)
            print(json.dumps(out))
            return
        try:
            out["engine"] = {"browser": "chromium", "version": browser.version}
            def check_one_route(rel_route):
                url = route_url(rel_route)
                context = browser.new_context(
                    viewport={"width": VIEWPORTS[0]["width"], "height": VIEWPORTS[0]["height"]},
                    service_workers="block",
                    device_scale_factor=1,
                )
                context.set_default_timeout(TIMEOUT_MS)
                blocked_urls = set()

                def blocker(route, request):
                    rurl = request.url
                    if is_loopback(rurl):
                        if urlsplit(rurl).scheme in ("http", "https"):
                            out["local_requests"] += 1
                        route.continue_()
                        return
                    method = request.method.upper()
                    if method in ("GET", "HEAD", "OPTIONS") and host_allowed(rurl):
                        route.continue_()
                        return
                    blocked_urls.add(rurl)
                    out["external_network"].append("%s %s %s" % (rel_route, method, short(rurl, 160)))
                    route.abort()

                context.route("**/*", blocker)
                try:
                    def ws_handler(ws):
                        if is_loopback(ws.url):
                            ws.connect_to_server()
                        else:
                            out["external_network"].append("%s WEBSOCKET %s" % (rel_route, short(ws.url, 160)))
                            ws.close(code=1008, reason="blocked")
                    context.route_web_socket("**/*", ws_handler)
                except Exception:
                    pass
                register_mock_routes(context, SPEC.get("routes"))
                page = context.new_page()

                def attach_sinks(sink_console, sink_net):
                    def on_console(msg):
                        text = msg.text
                        low = text.lower()
                        if any(ign in text for ign in IGNORE_CONSOLE):
                            return
                        if msg.type == "error":
                            sink_console.append("%s console.error: %s" % (rel_route, short(text, 200)))
                        elif msg.type == "warning" and any(m in low for m in HYDRATION_MARKERS):
                            sink_console.append("%s hydration warning: %s" % (rel_route, short(text, 200)))
                    def on_pageerr(exc):
                        sink_console.append("%s pageerror: %s" % (rel_route, short(exc, 200)))
                    def on_failed(req):
                        if req.url in blocked_urls:
                            return
                        if is_loopback(req.url) or host_allowed(req.url):
                            sink_net.append("%s %s %s: %s" % (rel_route, req.method, short(req.url, 140), short(req.failure or "failed", 100)))
                    def on_resp(resp):
                        if resp.status >= 400 and resp.status not in IGNORE_STATUS:
                            if is_loopback(resp.url) or host_allowed(resp.url):
                                sink_net.append("%s %s %s -> HTTP %d" % (rel_route, resp.request.method, short(resp.url, 140), resp.status))
                    page.on("console", on_console)
                    page.on("pageerror", on_pageerr)
                    page.on("requestfailed", on_failed)
                    page.on("response", on_resp)

                c_errs, n_errs = [], []
                attach_sinks(c_errs, n_errs)
                loaded = False
                try:
                    resp = page.goto(url, wait_until="load", timeout=TIMEOUT_MS)
                    if SETTLE_MS > 0:
                        page.wait_for_timeout(SETTLE_MS)
                    if resp is not None and resp.status >= 400 and resp.status not in IGNORE_STATUS:
                        out["page_load"].append("%s -> HTTP %d" % (rel_route, resp.status))
                    else:
                        loaded = True
                except Exception as exc:
                    out["page_load"].append("%s: %s" % (rel_route, short(exc, 200)))

                if loaded:
                    for idx, vp in enumerate(VIEWPORTS):
                        if idx > 0:
                            page.set_viewport_size({"width": vp["width"], "height": vp["height"]})
                            if SETTLE_MS > 0:
                                page.wait_for_timeout(min(SETTLE_MS, 150))
                        m = page.evaluate(METRICS_JS, TOL)
                        if idx == 0:
                            if m["has_next_error"] or any(mk in m["text_sample"] for mk in NEXT_MARKERS):
                                out["page_load"].append("%s rendered Next.js error page" % rel_route)
                            if m["blank"]:
                                out["blank"].append("%s is blank (no visible text/media)" % rel_route)
                            for bad_img in m["broken_images"]:
                                out["broken_images"].append("%s broken img: %s" % (rel_route, short(bad_img, 160)))
                        vp_lbl = "%s@%dx%d" % (rel_route, vp["width"], vp["height"])
                        if m["overflow_px"] > TOL:
                            names = ", ".join(o["element"] for o in m["offenders"])
                            out["layout_and_overflow"].append("%s overflow=%gpx [%s]" % (vp_lbl, m["overflow_px"], names))
                        if m["clipped"]:
                            names = ", ".join("%s(r=%d>vw=%d)" % (c["element"], c["right"], c["vw"]) for c in m["clipped"])
                            out["layout_and_overflow"].append("%s clipped interactive control [%s]" % (vp_lbl, names))

                    # Optional spec interactions for this route
                    for sc in (SPEC.get("interactions") or []):
                        sc_page = sc.get("page") or sc.get("route") or ROUTES[0]
                        if sc_page.lstrip("/") != rel_route.lstrip("/"):
                            continue
                        for act in (sc.get("actions") or []):
                            try:
                                run_action(page, act)
                            except Exception as exc:
                                out["interactions"].append("%s: %s" % (sc.get("name", "interaction"), short(exc, 200)))
                                break

                    if DO_RELOAD:
                        try:
                            page.wait_for_timeout(max(200, SETTLE_MS))
                            rresp = page.reload(wait_until="load", timeout=TIMEOUT_MS)
                            if SETTLE_MS > 0:
                                page.wait_for_timeout(SETTLE_MS)
                            if rresp is not None and rresp.status >= 400 and rresp.status not in IGNORE_STATUS:
                                out["reload_persistence"].append("%s reload -> HTTP %d" % (rel_route, rresp.status))
                            rm = page.evaluate(METRICS_JS, TOL)
                            if rm["blank"]:
                                out["reload_persistence"].append("%s blank after reload" % rel_route)
                            if rm["has_next_error"] or any(mk in rm["text_sample"] for mk in NEXT_MARKERS):
                                out["reload_persistence"].append("%s Next.js error after reload" % rel_route)
                            for sc in (SPEC.get("interactions") or []):
                                sc_page = sc.get("page") or sc.get("route") or ROUTES[0]
                                if sc_page.lstrip("/") != rel_route.lstrip("/"):
                                    continue
                                for act in (sc.get("after_reload") or []):
                                    try:
                                        run_action(page, act)
                                    except Exception as exc:
                                        out["reload_persistence"].append("%s after_reload: %s" % (sc.get("name", "interaction"), short(exc, 200)))
                                        break
                        except Exception as exc:
                            out["reload_persistence"].append("%s reload failed: %s" % (rel_route, short(exc, 200)))

                out["console_and_hydration"].extend(c_errs)
                out["network_errors"].extend(n_errs)
                context.close()

            for r in ROUTES:
                check_one_route(r)
        finally:
            browser.close()
    print(json.dumps(out))

try:
    main()
except Exception as exc:
    print(json.dumps({"fatal": short(exc, 500)}))
'''


def _run_browser(base_url, routes, viewports, allow_read_hosts, ignore_console, ignore_status,
                 reload_check, spec, python_bin, browsers_path, timeout_ms, settle_ms, overflow_tol):
    job = {
        "base_url": base_url,
        "routes": routes,
        "viewports": viewports,
        "allow_read_hosts": allow_read_hosts,
        "ignore_console": ignore_console,
        "ignore_status": ignore_status,
        "reload": reload_check,
        "spec": spec,
        "timeout_ms": timeout_ms,
        "settle_ms": settle_ms,
        "overflow_tol": overflow_tol,
        "next_error_markers": list(NEXT_ERROR_MARKERS),
        "hydration_markers": list(HYDRATION_MARKERS),
    }
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    if browsers_path:
        env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
    kwargs = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    total_timeout = max(30, min(300, len(routes) * (timeout_ms / 1000.0) * (2 if reload_check else 1) + 20))
    proc = subprocess.Popen([python_bin, "-B", "-c", _BROWSER_SCRIPT], **kwargs)
    try:
        stdout, stderr = proc.communicate(input=json.dumps(job), timeout=total_timeout)
    except subprocess.TimeoutExpired:
        _stop_process(proc)
        raise RuntimeError("browser check timed out after %.0fs" % total_timeout)
    if proc.returncode != 0:
        raise RuntimeError("Playwright exited %d: %s" % (proc.returncode, _short(stderr or stdout, 400)))
    lines = [ln for ln in (stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("Playwright returned no output: %s" % _short(stderr, 300))
    data = json.loads(lines[-1])
    if data.get("fatal"):
        raise RuntimeError("Playwright failed: %s" % data["fatal"])
    return data


def _format_browser_results(data, reload_check, has_spec):
    out = []
    specs = [
        ("page_load", "page_load", "all route(s) loaded cleanly"),
        ("blank", "blank", "all route(s) rendered visible content"),
        ("broken_images", "broken_images", "no broken <img> elements"),
        ("console_and_hydration", "console_and_hydration", "no console errors, page errors, or hydration mismatches"),
        ("network_errors", "network_errors", "no failed requests or HTTP >= 400 responses"),
        ("external_network", "external_network", "no unexpected external requests (%d local served)" % data.get("local_requests", 0)),
        ("layout_and_overflow", "layout_and_overflow", "no horizontal overflow or clipped interactive controls"),
    ]
    for name, key, ok_msg in specs:
        items = list(dict.fromkeys(data.get(key) or []))
        if items:
            more = " (+%d more)" % (len(items) - 5) if len(items) > 5 else ""
            out.append(_result(name, "fail", "; ".join(items[:5]) + more))
        else:
            out.append(_result(name, "pass", ok_msg))
    if has_spec:
        items = data.get("interactions") or []
        out.append(_result("interactions", "fail" if items else "pass", "; ".join(items[:5]) if items else "spec interactions passed"))
    if reload_check:
        items = data.get("reload_persistence") or []
        out.append(_result("reload_persistence", "fail" if items else "pass", "; ".join(items[:5]) if items else "reload check passed"))
    return out


def register(sub):
    p = sub.add_parser("web", help="smoke-check Next.js/dev server (--url) or static HTML+JS site")
    p.add_argument("paths", nargs="*", help="static HTML files/dirs (default: scan repo)")
    p.add_argument("--url", help="loopback server URL (http://127.0.0.1:PORT or http://localhost:PORT)")
    p.add_argument("--routes", nargs="+", default=None, help="routes to open with --url (default: /)")
    p.add_argument("--start", dest="start_cmd", help="command to start local server before --url check")
    p.add_argument("--start-timeout", type=int, default=30, help="seconds to wait for --start server")
    p.add_argument("--browser", action="store_true", help="run real Playwright Chromium checks")
    p.add_argument("--reload", action="store_true", help="reload each route and verify persistence/zero errors")
    p.add_argument("--allow-read-host", action="append", default=[], metavar="GLOB",
                   help="allow read-only GET/HEAD/OPTIONS to external host glob (e.g. '*.digitaloceanspaces.com')")
    p.add_argument("--viewport", action="append", default=[], metavar="WxH",
                   help="viewport(s), repeatable (default: 1280x800 and 390x844)")
    p.add_argument("--overflow-tol", type=float, default=1.0, help="horizontal overflow tolerance in px")
    p.add_argument("--ignore-console", action="append", default=[], metavar="SUBSTR")
    p.add_argument("--ignore-status", action="append", type=int, default=[], metavar="CODE")
    p.add_argument("--spec", type=Path, help="optional JSON spec with routes mocks and interactions")
    p.add_argument("--python", dest="playwright_python", help="Playwright Python interpreter")
    p.add_argument("--browsers-path", help="PLAYWRIGHT_BROWSERS_PATH override")
    p.add_argument("--timeout-ms", type=int, default=15000)
    p.add_argument("--settle-ms", type=int, default=300)
    p.add_argument("--json", action="store_true")


def _emit(args, verdict, checks, ms, extra=None):
    report = {"verdict": verdict, "checks": checks, "ms": round(ms, 1)}
    if extra:
        report.update(extra)
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=1))
    else:
        for c in checks:
            print("%-4s %-22s %s" % (c["status"].upper(), c["name"], c["detail"]))
        print("%s in %.0f ms" % (verdict.upper(), ms))


def main(args):
    t0 = time.perf_counter()
    root = Path(os.path.abspath(args.repo)).resolve()
    checks = []
    if not root.is_dir():
        _emit(args, "error", [_result("root", "fail", "not a directory: %s" % root)], (time.perf_counter() - t0) * 1000)
        return 2
    try:
        viewports = [_parse_viewport(v) for v in args.viewport] if args.viewport else list(DEFAULT_VIEWPORTS)
    except ValueError as exc:
        _emit(args, "error", [_result("config", "fail", str(exc))], (time.perf_counter() - t0) * 1000)
        return 2

    spec = {}
    if args.spec:
        try:
            spec = json.loads(args.spec.read_text(encoding="utf-8"))
            if not isinstance(spec, dict):
                raise ValueError("spec must be a JSON object")
        except Exception as exc:
            _emit(args, "error", [_result("spec", "fail", str(exc))], (time.perf_counter() - t0) * 1000)
            return 2

    if args.url:
        if not _is_loopback_url(args.url):
            _emit(args, "error", [_result("loopback_only", "fail", "refusing non-loopback URL: %s (only 127.0.0.1 / localhost / ::1 allowed)" % args.url)],
                  (time.perf_counter() - t0) * 1000)
            return 2
        py_bin, pw_ver = _select_python(args.playwright_python)
        if not py_bin:
            _emit(args, "error", [_result("playwright", "fail", "Playwright not found; install with `pip install playwright && playwright install chromium` or set SV_WEB_PYTHON")],
                  (time.perf_counter() - t0) * 1000)
            return 2
        routes = args.routes or ["/"]
        proc = None
        try:
            if args.start_cmd:
                proc = _start_custom_server(args.start_cmd, root, args.url, args.start_timeout)
            data = _run_browser(
                args.url, routes, viewports, args.allow_read_host, args.ignore_console,
                args.ignore_status, args.reload, spec, py_bin, args.browsers_path,
                args.timeout_ms, args.settle_ms, args.overflow_tol,
            )
            checks.append(_result("engine", "pass", "chromium %s via playwright %s" % (data.get("engine", {}).get("version", "?"), pw_ver)))
            checks.extend(_format_browser_results(data, args.reload, bool(spec.get("interactions"))))
        except Exception as exc:
            _emit(args, "error", [_result("browser", "fail", str(exc))], (time.perf_counter() - t0) * 1000)
            return 2
        finally:
            _stop_process(proc)
        verdict = "fail" if any(c["status"] == "fail" for c in checks) else "pass"
        _emit(args, verdict, checks, (time.perf_counter() - t0) * 1000, {"url": args.url, "routes": routes})
        return 1 if verdict == "fail" else 0

    # Static mode (with optional --browser)
    pages, path_errors, live_paths, skipped_non_html = _collect_pages(root, args.paths)
    if live_paths:
        _emit(args, "error", [_result("loopback_only", "fail", "use --url for loopback servers; live URLs rejected: %s" % ", ".join(live_paths[:3]))],
              (time.perf_counter() - t0) * 1000)
        return 2
    if path_errors:
        checks.append(_result("input_paths", "fail", "; ".join(path_errors[:6])))
    else:
        note = " (skipped non-HTML: %s)" % ", ".join(skipped_non_html[:3]) if skipped_non_html else ""
        checks.append(_result("input_paths", "pass", "%d HTML page(s)%s" % (len(pages), note)))

    if not pages:
        checks.append(_result("static_local_links", "skip", "no HTML pages found"))
    else:
        broken, checked = _scan_links(root, pages)
        if broken:
            more = " (+%d more)" % (len(broken) - 8) if len(broken) > 8 else ""
            checks.append(_result("static_local_links", "fail", "%d broken: %s%s" % (len(broken), "; ".join(broken[:8]), more)))
        else:
            checks.append(_result("static_local_links", "pass", "%d local ref(s) across %d page(s)" % (checked, len(pages))))

    if args.browser:
        if not pages:
            checks.append(_result("browser", "skip", "no HTML pages to open"))
        else:
            py_bin, pw_ver = _select_python(args.playwright_python)
            if not py_bin:
                _emit(args, "error", checks + [_result("playwright", "fail", "Playwright not found; install with `pip install playwright && playwright install chromium` or set SV_WEB_PYTHON")],
                      (time.perf_counter() - t0) * 1000)
                return 2
            server, base_url = _start_static_server(root)
            try:
                routes = args.routes or ["/" + p for p in pages]
                data = _run_browser(
                    base_url, routes, viewports, args.allow_read_host, args.ignore_console,
                    args.ignore_status, args.reload, spec, py_bin, args.browsers_path,
                    args.timeout_ms, args.settle_ms, args.overflow_tol,
                )
                checks.append(_result("engine", "pass", "chromium %s via playwright %s" % (data.get("engine", {}).get("version", "?"), pw_ver)))
                checks.extend(_format_browser_results(data, args.reload, bool(spec.get("interactions"))))
            except Exception as exc:
                _emit(args, "error", checks + [_result("browser", "fail", str(exc))], (time.perf_counter() - t0) * 1000)
                return 2
            finally:
                server.shutdown()
                server.server_close()

    verdict = "fail" if any(c["status"] == "fail" for c in checks) else "pass"
    _emit(args, verdict, checks, (time.perf_counter() - t0) * 1000)
    return 1 if verdict == "fail" else 0
