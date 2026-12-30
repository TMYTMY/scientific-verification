"""Offline web deliverable checks for the scientific-verification harness.

Public API: run(root, paths, config) -> list of {name, status, detail}.
Static checks use only the Python 3.8 standard library. Optional browser checks
run a real Playwright Chromium through a subprocess against a loopback-only
static server; every non-loopback request is aborted before it reaches the
network.
"""
import functools
import html.parser
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

STATUSES = ("pass", "fail", "warn", "skip")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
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
MISSING_BROWSER_MARKERS = (
    "executable doesn't exist",
    "executable does not exist",
    "looks like playwright was just installed",
    "browsertype.launch",
    "please run the following command to download new browsers",
)


def _result(name: str, status: str, detail: str) -> Dict[str, str]:
    if status not in STATUSES:
        status = "fail"
    return {"name": str(name), "status": status, "detail": str(detail)}


def _short(value: Any, limit: int = 300) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


class _LinkParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        html.parser.HTMLParser.__init__(self, convert_charrefs=True)
        self.links: List[Tuple[str, str]] = []
        self.anchors: set = set()
        self.base: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        values: Dict[str, str] = {}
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


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    return data.decode("utf-8-sig", errors="replace")


def _parse_html(path: Path) -> _LinkParser:
    parser = _LinkParser()
    try:
        parser.feed(_read_text(path))
        parser.close()
    except Exception:
        pass
    return parser


def _is_live_url(value: str) -> bool:
    text = str(value).strip()
    return bool(re.match(r"^(?:https?:)?//", text, re.I))


def _is_external_or_special(ref: str) -> bool:
    text = ref.strip()
    if not text:
        return True
    if text.startswith("//"):
        return True
    if SCHEME_RE.match(text):
        return True
    if any(marker in text for marker in TEMPLATE_MARKERS):
        return True
    return False


def _iter_srcset(value: str) -> Iterable[str]:
    for part in value.split(","):
        item = part.strip()
        if not item:
            continue
        yield item.split()[0]


def _within_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_ref(root: Path, page: Path, base_dir: Path, ref: str) -> Tuple[Optional[Path], Optional[str], Optional[str], bool]:
    text = ref.strip()
    split = urlsplit(text)
    fragment = split.fragment
    if text.startswith("#"):
        return page, None, fragment, True
    if not split.path:
        return page, None, fragment, True
    rel_path = unquote(split.path)
    if rel_path.startswith("/"):
        candidate = root / rel_path.lstrip("/")
    else:
        candidate = base_dir / rel_path
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    if not _within_root(resolved, root):
        return None, "escapes root", fragment, False
    if resolved.is_dir():
        index = None
        for name in ("index.html", "index.htm"):
            option = resolved / name
            if option.is_file():
                index = option
                break
        if index is None:
            return None, "directory has no index.html", fragment, False
        resolved = index
    if not resolved.is_file():
        return None, "not found", fragment, False
    return resolved, None, fragment, False


def _scan_links(root: Path, pages: List[str], check_anchors: bool) -> Tuple[List[str], int]:
    parser_cache: Dict[str, _LinkParser] = {}
    for rel in pages:
        parser_cache[rel] = _parse_html(root / rel)
    broken: List[str] = []
    checked = 0
    for rel in pages:
        page_path = root / rel
        parser = parser_cache[rel]
        base_dir = page_path.parent
        if parser.base and not _is_external_or_special(parser.base):
            base_parts = urlsplit(parser.base.strip())
            base_path = unquote(base_parts.path or "")
            if not base_path:
                base_dir = page_path.parent
            elif base_path.startswith("/"):
                base_dir = root / base_path.lstrip("/")
            else:
                base_dir = page_path.parent / base_path
            if not base_path.endswith("/") and base_dir.suffix:
                base_dir = base_dir.parent
        for attr, raw in parser.links:
            values = _iter_srcset(raw) if attr == "srcset" else [raw]
            for value in values:
                ref = value.strip()
                if _is_external_or_special(ref):
                    continue
                if ref == "#" or ref.startswith("#/"):
                    continue
                if attr == "action" and ref in (".", "./"):
                    continue
                checked += 1
                target, reason, fragment, same_page = _resolve_ref(root, page_path, base_dir, ref)
                if reason:
                    broken.append("%s %s=%r (%s)" % (rel, attr, ref, reason))
                    continue
                if not check_anchors or not fragment or fragment.startswith("/"):
                    continue
                target_is_html = target is not None and target.suffix.lower() in HTML_SUFFIXES
                if not target_is_html:
                    continue
                try:
                    target_rel = target.resolve().relative_to(root).as_posix()
                except Exception:
                    continue
                target_parser = parser_cache.get(target_rel)
                if target_parser is None:
                    target_parser = _parse_html(target)
                    parser_cache[target_rel] = target_parser
                anchor = unquote(fragment)
                if anchor not in target_parser.anchors:
                    broken.append("%s %s=%r (missing anchor on %s)" % (rel, attr, ref, target_rel))
    return broken, checked


def _collect_pages(root: Path, paths: Any) -> Tuple[List[str], List[str], List[str]]:
    errors: List[str] = []
    live: List[str] = []
    pages = set()
    if paths is None:
        raw_paths: List[Any] = []
    elif isinstance(paths, (str, os.PathLike)):
        raw_paths = [paths]
    elif isinstance(paths, (list, tuple, set)):
        raw_paths = list(paths)
    else:
        errors.append("paths must be a list of relative strings")
        raw_paths = []
    if not raw_paths:
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".git"))
            for name in sorted(files):
                if name.lower().endswith(HTML_SUFFIXES):
                    rel = (Path(current) / name).resolve().relative_to(root).as_posix()
                    pages.add(rel)
        return sorted(pages), errors, live

    def add_path(candidate: Path) -> None:
        if not _within_root(candidate.resolve(), root):
            errors.append("%s: outside root" % candidate)
            return
        if candidate.is_dir():
            for current, dirs, files in os.walk(candidate):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(files):
                    if name.lower().endswith(HTML_SUFFIXES):
                        pages.add((Path(current) / name).resolve().relative_to(root).as_posix())
        elif candidate.is_file():
            if candidate.suffix.lower() in HTML_SUFFIXES:
                pages.add(candidate.resolve().relative_to(root).as_posix())
            else:
                errors.append("%s: not an HTML file" % candidate.resolve().relative_to(root).as_posix())
        else:
            errors.append("%s: not found" % candidate)

    for raw in raw_paths:
        text = os.fspath(raw) if isinstance(raw, (Path,)) else str(raw)
        if not text.strip():
            continue
        if _is_live_url(text):
            live.append(text)
            continue
        if os.path.isabs(text) or text.startswith("~"):
            errors.append("%s: path must be relative to root" % text)
            continue
        rel = text.replace("\\", "/")
        parts = PurePosixPath(rel).parts
        if ".." in parts:
            errors.append("%s: path escapes root" % text)
            continue
        if any(ch in rel for ch in "*?["):
            matches = sorted(root.glob(rel))
            if not matches:
                errors.append("%s: glob matched nothing" % text)
            for match in matches:
                add_path(match)
            continue
        add_path(root / rel)
    return sorted(pages), errors, live


def _config_live_urls(config: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    for key in ("url", "base_url", "live_url", "target_url", "page_url", "origin"):
        value = config.get(key)
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if isinstance(item, str) and _is_live_url(item):
                found.append("%s=%s" % (key, item))
    return found


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "enable", "enabled"):
        return True
    if text in ("0", "false", "no", "off", "disable", "disabled", "none"):
        return False
    return default


def _parse_viewports(raw: Any) -> List[Dict[str, Any]]:
    if raw is None:
        raw = [{"name": "mobile", "width": 390, "height": 844}]
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raw = [{"name": "mobile", "width": 390, "height": 844}]
    out: List[Dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            width = int(item.get("width", 390))
            height = int(item.get("height", 844))
            name = str(item.get("name") or ("%dx%d" % (width, height)))
            mobile = _as_bool(item.get("is_mobile"), False)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            width, height = int(item[0]), int(item[1])
            name = "%dx%d" % (width, height)
            mobile = False
        elif isinstance(item, str):
            match = re.match(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$", item)
            if not match:
                continue
            width, height = int(match.group(1)), int(match.group(2))
            name = "%dx%d" % (width, height)
            mobile = False
        else:
            continue
        if width > 0 and height > 0:
            out.append({"name": name, "width": width, "height": height, "is_mobile": mobile})
    if not out:
        out = [{"name": "mobile", "width": 390, "height": 844, "is_mobile": False}]
    return out


def _pw_settings(config: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    raw = config.get("playwright")
    pw: Dict[str, Any] = {}
    enabled: Optional[bool] = None
    if isinstance(raw, dict):
        pw.update(raw)
        enabled = _as_bool(pw.get("enabled"), True) if "enabled" in pw else True
    elif isinstance(raw, str):
        text = raw.strip()
        if os.sep in text or text.endswith("python") or text.endswith("python3"):
            pw["python"] = text
            enabled = True
        else:
            enabled = _as_bool(text, True)
    elif isinstance(raw, bool):
        enabled = raw
    elif raw is not None:
        enabled = bool(raw)
    browser_raw = config.get("browser")
    if isinstance(browser_raw, dict):
        for key, value in browser_raw.items():
            pw.setdefault(key, value)
        if "enabled" in browser_raw and raw is None:
            enabled = _as_bool(browser_raw.get("enabled"), True)
    elif isinstance(browser_raw, str):
        pw.setdefault("browser", browser_raw)
    for key in ("python", "executable", "playwright_python"):
        if key in config and "python" not in pw:
            pw["python"] = config[key]
    for key in ("browsers_path", "playwright_browsers_path"):
        if key in config and "browsers_path" not in pw:
            pw["browsers_path"] = config[key]
    if enabled is None and config.get("browser_checks") is not None:
        enabled = _as_bool(config.get("browser_checks"), False)
    if enabled is None and config.get("playwright_enabled") is not None:
        enabled = _as_bool(config.get("playwright_enabled"), False)
    if enabled is None:
        enabled = bool(config.get("interactions") or config.get("api_fixtures") or config.get("fixtures"))
    if config.get("enabled") is False and (not isinstance(raw, dict) or raw.get("enabled") is not True):
        enabled = False
    if "required" not in pw:
        pw["required"] = _as_bool(config.get("playwright_required"), False)
    return bool(enabled), pw


def _select_python(pw: Dict[str, Any], root: Path) -> Tuple[Optional[str], Optional[str], bool]:
    explicit = pw.get("python") or pw.get("executable") or os.environ.get("SV_TASK_WEB_PLAYWRIGHT_PYTHON")
    if explicit:
        version = _playwright_version(str(explicit))
        return str(explicit), version, bool(version)
    candidates: List[str] = []
    for env_name in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        prefix = os.environ.get(env_name)
        if prefix:
            for name in ("python", "python3"):
                candidates.append(os.path.join(prefix, "bin", name))
                candidates.append(os.path.join(prefix, "Scripts", name + ".exe"))
    candidates.extend([sys.executable, shutil.which("python3") or "", shutil.which("python") or ""])
    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if os.path.isfile(candidate):
            found_version = _playwright_version(candidate)
            if found_version:
                return candidate, found_version, True
    return None, None, False


def _playwright_version(python: str) -> Optional[str]:
    if not (os.path.isfile(python) or shutil.which(python)):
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
        proc = subprocess.run([python, "-B", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=15, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()
    return text[-1].strip() if text else None


def _browser_path_candidates(pw: Dict[str, Any], extra_env: Dict[str, str]) -> List[Optional[str]]:
    explicit = (pw.get("browsers_path") or pw.get("browser_path")
                or extra_env.get("PLAYWRIGHT_BROWSERS_PATH"))
    if explicit:
        return [str(explicit)]
    raw: List[str] = []
    current = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if current:
        raw.append(current)
    home = os.path.expanduser("~")
    raw.extend([
        os.path.join(home, ".cache", "ms-playwright"),
        os.path.join(home, ".pw-browsers"),
    ])
    out: List[Optional[str]] = []
    for item in raw:
        if item not in out and os.path.isdir(item):
            out.append(item)
    if not out:
        out.append(None)
    return out


class _QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def _start_server(root: Path) -> Tuple[Any, str]:
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = _QuietServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.daemon = True
    thread.start()
    return server, "http://127.0.0.1:%d/" % port


def _run_browser_job(python: str, env: Dict[str, str], job: Dict[str, Any], timeout_s: float) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    payload = json.dumps(job)
    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": env,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen([python, "-B", "-c", _BROWSER_SCRIPT], **popen_kwargs)
    except Exception as exc:
        return None, "cannot start Playwright interpreter: %s" % _short(exc)
    try:
        out, err = proc.communicate(input=payload, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return None, "browser run timed out after %.0f s" % timeout_s
    stdout = (out or "").strip()
    stderr = (err or "").strip()
    if proc.returncode != 0:
        return None, "Playwright process exited %d: %s" % (proc.returncode, _short(stderr or stdout, 500))
    if not stdout:
        return None, "Playwright process produced no JSON: %s" % _short(stderr, 500)
    text = stdout
    try:
        data = json.loads(text)
    except ValueError:
        lines = [line for line in text.splitlines() if line.strip()]
        try:
            data = json.loads(lines[-1]) if lines else None
        except ValueError:
            data = None
    if not isinstance(data, dict):
        return None, "cannot parse Playwright output: %s" % _short(stdout, 300)
    return data, None


def _looks_like_missing_browser(message: str) -> bool:
    low = str(message).lower()
    return any(marker in low for marker in MISSING_BROWSER_MARKERS)


def _format_browser_checks(root: Path, pages: List[str], config: Dict[str, Any], pw: Dict[str, Any], live_block: bool) -> List[Dict[str, str]]:
    required = _as_bool(pw.get("required"), False)
    if live_block:
        return [_result("browser_checks", "skip", "skipped because a live URL was supplied; only relative local paths are allowed")]
    if not pages:
        return [_result("browser_checks", "skip", "no HTML pages to open")]
    python, version, ok_python = _select_python(pw, root)
    if not ok_python or not python:
        detail = "Playwright is not installed for the selected interpreter%s" % ((" %s" % python) if python else "")
        return [_result("browser_checks", "fail" if required else "skip", detail)]
    timeout_ms = int(pw.get("timeout_ms", pw.get("timeout", config.get("timeout_ms", 15000))))
    settle_ms = int(pw.get("settle_ms", config.get("settle_ms", 200)))
    tolerance = float(config.get("overflow_tolerance_px", pw.get("overflow_tolerance_px", 1)))
    viewports_raw = pw.get("viewports", config.get("viewports"))
    if viewports_raw is None:
        mobile = config.get("mobile")
        if mobile is False:
            viewports_raw = [{"name": "desktop", "width": 1280, "height": 800}]
        elif isinstance(mobile, dict):
            viewports_raw = [mobile]
        elif isinstance(mobile, list):
            viewports_raw = mobile
        elif config.get("viewport") is not None:
            viewports_raw = config.get("viewport")
    viewports = _parse_viewports(viewports_raw)
    check_overflow = _as_bool(config.get("overflow", config.get("check_overflow", pw.get("overflow", True))), True)
    check_blank = _as_bool(config.get("blank", config.get("check_blank", pw.get("blank", True))), True)
    check_console = _as_bool(config.get("console", config.get("console_errors", config.get("check_console", pw.get("console", True)))), True)
    ignore_raw = config.get("console_error_ignore", pw.get("console_error_ignore", []))
    ignore = [str(item) for item in ignore_raw] if isinstance(ignore_raw, (list, tuple)) else ([str(ignore_raw)] if ignore_raw else [])
    interactions = config.get("interactions", pw.get("interactions")) or []
    if isinstance(interactions, dict):
        interactions = [interactions]
    api_raw = config.get("api_fixtures", config.get("api", pw.get("api_fixtures")))
    api_scenarios: List[Any] = []
    global_routes: List[Any] = []
    fixtures = config.get("fixtures")
    if fixtures:
        global_routes.append(fixtures)
    if isinstance(api_raw, dict):
        if any(key in api_raw for key in ("routes", "actions", "request", "expect", "name", "page")):
            api_scenarios = [api_raw]
        elif api_raw:
            global_routes.append(api_raw)
    elif isinstance(api_raw, list):
        api_scenarios = api_raw
    if not isinstance(interactions, list):
        interactions = []
    browser_name = str(pw.get("browser", "chromium")).lower()
    if browser_name not in ("chromium", "firefox", "webkit"):
        browser_name = "chromium"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for key, value in (pw.get("env") or {}).items():
        env[str(key)] = str(value)
    server, base_url = _start_server(root)
    job = {
        "base_url": base_url,
        "pages": pages,
        "viewports": viewports,
        "timeout_ms": timeout_ms,
        "settle_ms": settle_ms,
        "overflow_tolerance_px": tolerance,
        "check_overflow": check_overflow,
        "check_blank": check_blank,
        "check_console": check_console,
        "console_ignore": ignore,
        "interactions": interactions,
        "api_scenarios": api_scenarios,
        "global_routes": global_routes,
        "browser": browser_name,
        "headless": _as_bool(pw.get("headless"), True),
        "browser_args": pw.get("browser_args") or [],
    }
    scenario_count = len(pages) * max(1, len(viewports)) + len(interactions) + len(api_scenarios) + 1
    timeout_s = float(pw.get("runner_timeout_s") or max(30, min(600, scenario_count * (timeout_ms / 1000.0) + 15)))
    data: Optional[Dict[str, Any]] = None
    errors: List[str] = []
    try:
        for browsers_path in _browser_path_candidates(pw, env):
            attempt_env = dict(env)
            if browsers_path:
                attempt_env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_path)
            data, error = _run_browser_job(python, attempt_env, job, timeout_s)
            if data is not None:
                break
            errors.append(error or "browser run failed")
            if not _looks_like_missing_browser(error or ""):
                break
    finally:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
    if data is None:
        message = errors[-1] if errors else "browser run failed"
        if not required and _looks_like_missing_browser(message):
            return [_result("browser_checks", "skip", "Playwright browser is unavailable: %s" % _short(message, 240))]
        return [_result("browser_checks", "fail" if required else "skip", "Playwright could not run: %s" % _short(message, 300))]
    if data.get("fatal"):
        message = str(data.get("fatal"))
        if not required and _looks_like_missing_browser(message):
            return [_result("browser_checks", "skip", "Playwright browser is unavailable: %s" % _short(message, 240))]
        return [_result("browser_checks", "fail" if required else "skip", "Playwright failed: %s" % _short(message, 300))]
    out: List[Dict[str, str]] = []
    engine = data.get("engine") or {}
    out.append(_result("browser_engine", "pass",
                       "%s %s via Playwright %s (%s)" % (engine.get("browser", browser_name),
                                                         engine.get("browser_version", "unknown"),
                                                         engine.get("playwright", version or "unknown"),
                                                         python)))
    page_results = data.get("page_results") or []
    load_failures: List[str] = []
    blank_failures: List[str] = []
    overflow_failures: List[str] = []
    console_failures: List[str] = []
    for page in page_results:
        rel = page.get("path", "?")
        if not page.get("loaded"):
            load_failures.append("%s: %s" % (rel, _short(page.get("load_error") or "load failed", 160)))
        for item in page.get("console_errors") or []:
            console_failures.append("%s console: %s" % (rel, _short(item, 200)))
        for item in page.get("page_errors") or []:
            console_failures.append("%s error: %s" % (rel, _short(item, 200)))
        for item in page.get("request_errors") or []:
            console_failures.append("%s request: %s" % (rel, _short(item, 200)))
        for viewport in page.get("viewports") or []:
            label = "%s@%s" % (rel, viewport.get("name", "viewport"))
            if viewport.get("error"):
                overflow_failures.append("%s: %s" % (label, _short(viewport.get("error"), 160)))
                continue
            if check_blank and viewport.get("blank"):
                blank_failures.append(label)
            if check_overflow and float(viewport.get("overflow_px", 0)) > tolerance:
                offenders = viewport.get("offenders") or []
                names = ", ".join(str(item.get("element", "?")) for item in offenders[:4])
                extra = (" [%s]" % names) if names else ""
                overflow_failures.append("%s overflow=%spx%s" % (label, viewport.get("overflow_px"), extra))
    out.append(_result("browser_page_load", "fail" if load_failures else "pass",
                       "; ".join(load_failures[:6]) if load_failures else "%d page(s) loaded from %s" % (len(page_results), base_url)))
    if not check_blank:
        out.append(_result("browser_blank", "skip", "blank check disabled by config"))
    else:
        out.append(_result("browser_blank", "fail" if blank_failures else "pass",
                           "; ".join(blank_failures[:6]) if blank_failures else "%d page/viewport pair(s) rendered content" % max(1, sum(len(p.get("viewports") or []) for p in page_results))))
    if not check_overflow:
        out.append(_result("browser_mobile_overflow", "skip", "overflow check disabled by config"))
    else:
        out.append(_result("browser_mobile_overflow", "fail" if overflow_failures else "pass",
                           "; ".join(overflow_failures[:6]) if overflow_failures else "no horizontal overflow beyond %gpx" % tolerance))
    if not check_console:
        out.append(_result("browser_console_errors", "skip", "console check disabled by config"))
    else:
        out.append(_result("browser_console_errors", "fail" if console_failures else "pass",
                           "; ".join(console_failures[:6]) if console_failures else "no console errors, uncaught exceptions, or failed local resources"))
    external = data.get("external_requests") or []
    if external:
        samples = ["%s %s" % (item.get("method", "?"), _short(item.get("url", "?"), 160)) for item in external[:6]]
        out.append(_result("browser_external_network", "fail",
                           "blocked %d external request(s): %s" % (len(external), "; ".join(samples))))
    else:
        out.append(_result("browser_external_network", "pass",
                           "external network blocked; %d local request(s) served" % int(data.get("local_requests", 0))))
    interaction_results = data.get("interaction_results") or []
    if not interactions:
        out.append(_result("browser_interactions", "skip", "no interactions configured"))
    else:
        failures = ["%s: %s" % (item.get("name", "?"), _short(item.get("detail", "failed"), 220))
                    for item in interaction_results if not item.get("ok")]
        passed = sum(1 for item in interaction_results if item.get("ok"))
        if failures:
            out.append(_result("browser_interactions", "fail", "%d/%d passed; %s" % (passed, len(interaction_results), "; ".join(failures[:5]))))
        else:
            out.append(_result("browser_interactions", "pass", "%d/%d interaction check(s) passed" % (passed, len(interaction_results))))
    api_results = data.get("api_results") or []
    global_hits = data.get("global_hits") or []
    if not api_scenarios and not global_routes:
        out.append(_result("browser_api_fixtures", "skip", "no API fixtures configured"))
    else:
        failures = ["%s: %s" % (item.get("name", "?"), _short(item.get("detail", "failed"), 220))
                    for item in api_results if not item.get("ok")]
        passed = sum(1 for item in api_results if item.get("ok"))
        if failures:
            out.append(_result("browser_api_fixtures", "fail", "%d/%d passed; %s" % (passed, len(api_results), "; ".join(failures[:5]))))
        elif api_scenarios:
            out.append(_result("browser_api_fixtures", "pass", "%d/%d API fixture check(s) passed" % (passed, len(api_results))))
        elif global_hits:
            out.append(_result("browser_api_fixtures", "pass", "%d global fixture hit(s) recorded" % len(global_hits)))
        else:
            out.append(_result("browser_api_fixtures", "warn", "global API fixtures registered but never requested"))
    return out


def run(root: Any, paths: Any, config: Any) -> List[Dict[str, str]]:
    try:
        root_path = Path(root)
        if not root_path.exists() or not root_path.is_dir():
            return [_result("root", "fail", "not a directory: %s" % root)]
        root_path = root_path.resolve()
        if config is None:
            config = {}
        if not isinstance(config, dict):
            return [_result("config", "fail", "config must be a dict")]
        cfg_paths = config.get("paths")
        cfg_pages = config.get("pages")
        if not paths and isinstance(cfg_paths, (list, tuple)):
            paths = list(cfg_paths)
        if not paths and isinstance(cfg_pages, (list, tuple)):
            paths = list(cfg_pages)
        pages, path_errors, live_paths = _collect_pages(root_path, paths)
        live_config = _config_live_urls(config)
        live_all = live_paths + live_config
        results: List[Dict[str, str]] = []
        if live_all:
            results.append(_result("no_live_url", "fail", "live URLs are not allowed; use relative local paths: %s" % "; ".join(live_all[:5])))
        else:
            results.append(_result("no_live_url", "pass", "only relative local paths were used (%d page(s))" % len(pages)))
        if path_errors:
            results.append(_result("input_paths", "fail", "; ".join(path_errors[:8])))
        else:
            results.append(_result("input_paths", "pass", "%d HTML page(s) selected" % len(pages)))
        if not pages:
            results.append(_result("static_local_links", "skip", "no HTML pages found"))
        else:
            check_anchors = _as_bool(config.get("check_anchors"), True)
            broken, checked = _scan_links(root_path, pages, check_anchors)
            if broken:
                shown = "; ".join(broken[:10])
                more = " (+%d more)" % (len(broken) - 10) if len(broken) > 10 else ""
                results.append(_result("static_local_links", "fail", "%d broken local link(s): %s%s" % (len(broken), shown, more)))
            else:
                results.append(_result("static_local_links", "pass", "%d local reference(s) checked across %d page(s)" % (checked, len(pages))))
        enabled, pw = _pw_settings(config)
        if not enabled:
            results.append(_result("browser_checks", "skip", "Playwright checks disabled; enable config.playwright"))
        else:
            results.extend(_format_browser_checks(root_path, pages, config, pw, bool(live_all)))
        return results
    except Exception as exc:
        return [_result("harness_error", "fail", "%s: %s" % (type(exc).__name__, _short(exc, 300)))]


_BROWSER_SCRIPT = r'''
import json
import sys
import time
from urllib.parse import quote, urlparse
from playwright.sync_api import sync_playwright

def short(value, limit=240):
    text = str(value).replace("\r", " ").replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[:limit - 3] + "..."

JOB = json.loads(sys.stdin.read())
BASE_URL = JOB["base_url"]
BASE_PARSED = urlparse(BASE_URL)
TIMEOUT_MS = int(JOB.get("timeout_ms", 15000))
SETTLE_MS = int(JOB.get("settle_ms", 200))
TOLERANCE = float(JOB.get("overflow_tolerance_px", 1))
IGNORE = [str(x) for x in (JOB.get("console_ignore") or [])]
EXTERNAL = []
LOCAL_COUNT = [0]
METRICS_JS = r"""
(tol) => {
  const de = document.documentElement;
  const body = document.body;
  const vw = de ? de.clientWidth : window.innerWidth;
  const scrollWidth = Math.max(de ? de.scrollWidth : 0, body ? body.scrollWidth : 0);
  const offenders = [];
  let visible = 0;
  if (body) {
    for (const el of body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      const s = window.getComputedStyle(el);
      if (r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0') visible += 1;
      if (r.width > 0 && (r.right > vw + tol || r.left < -tol)) {
        if (offenders.length < 8) {
          let name = el.tagName.toLowerCase();
          if (el.id) name += '#' + el.id;
          else if (el.className && typeof el.className === 'string') name += '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.');
          offenders.push({element: name, left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width)});
        }
      }
    }
  }
  const visibleText = body ? (body.innerText || '').trim() : '';
  const media = document.querySelector('canvas,svg,video,iframe,object,embed,img');
  let hasMedia = false;
  if (media) {
    const mr = media.getBoundingClientRect();
    hasMedia = mr.width > 0 || media.tagName.toLowerCase() === 'svg';
  }
  return {viewport_width: window.innerWidth, client_width: vw, scroll_width: scrollWidth, overflow_px: Math.max(0, scrollWidth - vw), offenders: offenders, text_length: visibleText.length, visible_elements: visible, has_media: hasMedia, blank: !body || (visibleText.length === 0 && !hasMedia)};
}
"""

def is_local(url):
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return parsed.scheme in ("data", "blob", "about")
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        base_port = BASE_PARSED.port or 80
        return port == base_port
    except Exception:
        return False

def resolve_page(value):
    text = str(value or "")
    if text.startswith("//") or urlparse(text).scheme in ("http", "https"):
        raise ValueError("live URL not allowed: %s" % text)
    parts = urlparse(text)
    if parts.scheme:
        raise ValueError("unsupported URL scheme: %s" % text)
    out = BASE_URL.rstrip("/") + "/" + quote(parts.path.lstrip("/"), safe="/")
    if parts.query:
        out += "?" + parts.query
    if parts.fragment:
        out += "#" + parts.fragment
    return out

def resolve_request_url(value):
    text = str(value or "")
    if text.startswith("//"):
        raise ValueError("live URL not allowed: %s" % text)
    parsed = urlparse(text)
    if parsed.scheme in ("http", "https"):
        if not is_local(text):
            raise ValueError("live URL not allowed: %s" % text)
        return text
    if parsed.scheme:
        raise ValueError("unsupported URL scheme: %s" % text)
    if text.startswith("/"):
        return BASE_URL.rstrip("/") + text
    return BASE_URL.rstrip("/") + "/" + text

def normalize_routes(raw):
    out = []
    if raw is None:
        return out
    if isinstance(raw, dict):
        if any(k in raw for k in ("url", "pattern", "glob", "match", "path")):
            out.append(raw)
        else:
            for pattern, value in raw.items():
                if isinstance(value, dict) and any(k in value for k in ("status", "json", "body", "text", "headers", "abort", "delay_ms", "content_type", "method", "required")):
                    spec = dict(value)
                    spec.setdefault("url", pattern)
                    out.append(spec)
                elif isinstance(value, str):
                    out.append({"url": pattern, "body": value})
                else:
                    out.append({"url": pattern, "json": value})
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, (list, tuple)):
                out.extend(normalize_routes(item))
            elif isinstance(item, dict) and any(k in item for k in ("url", "pattern", "glob", "match", "path")):
                out.append(item)
            elif isinstance(item, dict):
                out.extend(normalize_routes(item))
    return out

def route_pattern(spec):
    pattern = spec.get("url") or spec.get("pattern") or spec.get("glob") or spec.get("match") or spec.get("path")
    if not pattern:
        raise ValueError("API fixture route is missing url/pattern")
    pattern = str(pattern)
    if "*" not in pattern and not pattern.startswith("**"):
        if pattern.startswith("/"):
            pattern = "**" + pattern + "*"
        elif "://" in pattern:
            pattern = pattern
        else:
            pattern = "**/" + pattern.lstrip("/") + "*"
    return pattern

def register_routes(context, raw, hits, require_all=False):
    routes = normalize_routes(raw)
    normalized = []
    for spec in routes:
        pattern = route_pattern(spec)
        normalized.append((pattern, spec))
    for pattern, spec in reversed(normalized):
        def handler(route, request, pattern=pattern, spec=spec):
            wanted = str(spec.get("method", "")).upper()
            if wanted and request.method.upper() != wanted:
                route.fallback()
                return
            delay = spec.get("delay_ms")
            if delay:
                time.sleep(float(delay) / 1000.0)
            hits.append({"pattern": pattern, "method": request.method, "url": request.url,
                         "status": spec.get("status", 200), "required": bool(spec.get("required") or require_all)})
            if spec.get("abort"):
                route.abort()
                return
            status = int(spec.get("status", 200))
            headers = {}
            for key, value in (spec.get("headers") or {}).items():
                headers[str(key)] = str(value)
            if "json" in spec:
                body = json.dumps(spec.get("json"))
                if not any(k.lower() == "content-type" for k in headers):
                    headers["content-type"] = "application/json; charset=utf-8"
            elif "body" in spec:
                body = spec.get("body")
                if not isinstance(body, str):
                    body = json.dumps(body)
            elif "text" in spec:
                body = str(spec.get("text"))
            else:
                body = ""
            content_type = spec.get("content_type")
            if content_type and not any(k.lower() == "content-type" for k in headers):
                headers["content-type"] = str(content_type)
            route.fulfill(status=status, headers=headers, body=body)
        context.route(pattern, handler)
    return [(pattern, bool(spec.get("required") or require_all)) for pattern, spec in normalized]

def make_context(browser, viewport, label, routes, hits, require_all=False):
    options = {"viewport": {"width": int(viewport.get("width", 390)), "height": int(viewport.get("height", 844))},
               "service_workers": "block", "device_scale_factor": 1,
               "is_mobile": bool(viewport.get("is_mobile", False))}
    if options["is_mobile"]:
        options["has_touch"] = True
    context = browser.new_context(**options)
    context.set_default_timeout(TIMEOUT_MS)
    def blocker(route, request):
        if is_local(request.url):
            if urlparse(request.url).scheme in ("http", "https"):
                LOCAL_COUNT[0] += 1
            route.continue_()
        else:
            EXTERNAL.append({"page": label, "url": request.url, "method": request.method})
            route.abort()
    context.route("**/*", blocker)
    try:
        def ws_handler(ws):
            EXTERNAL.append({"page": label, "url": ws.url, "method": "WEBSOCKET"})
            ws.close(code=1008, reason="blocked")
        context.route_web_socket("**/*", ws_handler)
    except Exception:
        pass
    route_meta = register_routes(context, routes, hits, require_all=require_all)
    return context, route_meta

def attach(page, sink):
    def on_console(msg):
        if msg.type == "error":
            text = msg.text
            if not any(pattern in text for pattern in IGNORE):
                sink["console_errors"].append(text)
    page.on("console", on_console)
    page.on("pageerror", lambda exc: sink["page_errors"].append(short(exc, 300)))
    def on_failed(request):
        try:
            if urlparse(request.url).scheme in ("http", "https") and is_local(request.url):
                sink["request_errors"].append("%s %s: %s" % (request.method, request.url, short(request.failure or "failed", 120)))
        except Exception:
            pass
    page.on("requestfailed", on_failed)
    def on_response(response):
        try:
            if response.status >= 400 and urlparse(response.url).scheme in ("http", "https") and is_local(response.url):
                kind = response.request.resource_type
                if kind in ("document", "stylesheet", "script", "image", "font", "media", "manifest", "other"):
                    sink["request_errors"].append("%s %s -> HTTP %d" % (response.request.method, response.url, response.status))
        except Exception:
            pass
    page.on("response", on_response)

def new_sink():
    return {"console_errors": [], "page_errors": [], "request_errors": []}

def wait_text(locator, expected, exact, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = None
    while True:
        try:
            if locator.count() > 0:
                last = locator.first.inner_text(timeout=min(1000, timeout_ms))
        except Exception as exc:
            last = "<error: %s>" % short(exc, 80)
        if last is not None:
            if exact:
                if last.strip() == str(expected).strip():
                    return True, last
            elif str(expected) in last:
                return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(0.05)

def wait_value(locator, expected, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = None
    while True:
        try:
            if locator.count() > 0:
                last = locator.first.input_value(timeout=min(1000, timeout_ms))
        except Exception as exc:
            last = "<error: %s>" % short(exc, 80)
        if last == str(expected):
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(0.05)

def wait_count(locator, expected, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = -1
    while True:
        try:
            last = locator.count()
        except Exception:
            last = -1
        if last == int(expected):
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(0.05)

def wait_attribute(locator, name, expected, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = None
    while True:
        try:
            if locator.count() > 0:
                last = locator.first.get_attribute(name, timeout=min(1000, timeout_ms))
        except Exception as exc:
            last = "<error: %s>" % short(exc, 80)
        if last == expected:
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(0.05)

def wait_url(page, expected, exact, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        current = page.url
        if exact:
            if current == str(expected):
                return True, current
        elif str(expected) in current:
            return True, current
        if time.monotonic() >= deadline:
            return False, current
        time.sleep(0.05)

def run_action(page, action):
    if not isinstance(action, dict):
        raise ValueError("action must be an object")
    kind = action.get("action") or action.get("type") or action.get("do")
    if not kind:
        raise ValueError("action is missing action/type")
    kind = str(kind).lower()
    selector = action.get("selector") or action.get("target") or action.get("locator")
    value = action.get("value")
    if value is None:
        value = action.get("text")
    timeout = int(action.get("timeout_ms", TIMEOUT_MS))
    if kind == "click":
        page.click(selector, timeout=timeout)
    elif kind in ("dblclick", "double_click"):
        page.dblclick(selector, timeout=timeout)
    elif kind in ("fill", "set"):
        page.fill(selector, "" if value is None else str(value), timeout=timeout)
    elif kind in ("type", "press_sequentially"):
        page.type(selector, "" if value is None else str(value), timeout=timeout)
    elif kind == "press":
        key = action.get("key") or action.get("value") or action.get("text")
        if selector:
            page.press(selector, str(key), timeout=timeout)
        else:
            page.keyboard.press(str(key))
    elif kind in ("select", "select_option"):
        option = action.get("value", action.get("option"))
        page.select_option(selector, option if isinstance(option, list) else str(option), timeout=timeout)
    elif kind in ("check", "uncheck"):
        getattr(page, kind)(selector, timeout=timeout)
    elif kind in ("hover", "focus"):
        getattr(page, kind)(selector, timeout=timeout)
    elif kind == "wait":
        ms = action.get("ms", action.get("value"))
        if ms is not None:
            page.wait_for_timeout(int(ms))
        else:
            page.wait_for_selector(selector, state=action.get("state", "visible"), timeout=timeout)
    elif kind in ("wait_for", "wait_for_selector"):
        page.wait_for_selector(selector, state=action.get("state", "visible"), timeout=timeout)
    elif kind == "wait_for_url":
        target = action.get("url") or action.get("text") or action.get("value")
        page.wait_for_url(str(target), timeout=timeout)
    elif kind == "goto":
        target = action.get("page") or action.get("path") or action.get("url")
        page.goto(resolve_page(target), wait_until=action.get("wait_until", "load"), timeout=timeout)
    elif kind == "reload":
        page.reload(wait_until="load", timeout=timeout)
    elif kind == "expect_text":
        expected = action.get("text", action.get("value"))
        if expected is None:
            raise ValueError("expect_text needs text")
        ok, last = wait_text(page.locator(selector), expected, bool(action.get("exact", False)), timeout)
        if not ok:
            raise AssertionError("text of %s: expected %r, got %r" % (selector, expected, short(last, 160)))
    elif kind == "expect_value":
        expected = action.get("value", action.get("text"))
        if expected is None:
            raise ValueError("expect_value needs value")
        ok, last = wait_value(page.locator(selector), expected, timeout)
        if not ok:
            raise AssertionError("value of %s: expected %r, got %r" % (selector, expected, short(last, 160)))
    elif kind in ("expect_visible", "expect_hidden", "expect_attached"):
        state = {"expect_visible": "visible", "expect_hidden": "hidden", "expect_attached": "attached"}[kind]
        page.locator(selector).first.wait_for(state=state, timeout=timeout)
    elif kind == "expect_count":
        expected = action.get("count", action.get("value"))
        ok, last = wait_count(page.locator(selector), int(expected), timeout)
        if not ok:
            raise AssertionError("count of %s: expected %s, got %s" % (selector, expected, last))
    elif kind == "expect_attribute":
        name = action.get("name") or action.get("attribute")
        expected = action.get("value", action.get("text"))
        ok, last = wait_attribute(page.locator(selector), name, expected, timeout)
        if not ok:
            raise AssertionError("attribute %s of %s: expected %r, got %r" % (name, selector, expected, short(last, 120)))
    elif kind == "expect_url":
        expected = action.get("url") or action.get("text") or action.get("value")
        ok, last = wait_url(page, expected, bool(action.get("exact", False)), timeout)
        if not ok:
            raise AssertionError("url: expected %r, got %r" % (expected, short(last, 200)))
    elif kind == "expect_js":
        expression = action.get("expression") or action.get("expr") or action.get("value")
        expected = action.get("expected", action.get("text"))
        deadline = time.monotonic() + timeout / 1000.0
        last = None
        while True:
            try:
                last = page.evaluate(expression)
            except Exception as exc:
                last = "<error: %s>" % short(exc, 120)
            if expected is not None:
                if last == expected:
                    break
            elif last:
                break
            if time.monotonic() >= deadline:
                raise AssertionError("expression %r: expected %r, got %r" % (expression, expected, short(last, 160)))
            time.sleep(0.05)
    else:
        raise ValueError("unknown action %r" % kind)
    return kind

def json_subset(expected, actual):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        for key, value in expected.items():
            if key not in actual or not json_subset(value, actual[key]):
                return False
        return True
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) < len(expected):
            return False
        return all(json_subset(e, a) for e, a in zip(expected, actual))
    return expected == actual

def run_request(page, spec):
    url = spec.get("url") or spec.get("path")
    if not url:
        raise ValueError("request needs url or path")
    target = resolve_request_url(url)
    method = str(spec.get("method", "GET")).upper()
    headers = spec.get("headers") or {}
    options = {"method": method, "headers": headers}
    if spec.get("json") is not None:
        options["body"] = json.dumps(spec.get("json"))
        if not any(str(k).lower() == "content-type" for k in headers):
            options["headers"] = dict(headers, **{"Content-Type": "application/json"})
    elif spec.get("form") is not None:
        form = spec.get("form")
        if isinstance(form, dict):
            options["body"] = "&".join("%s=%s" % (quote(str(k)), quote(str(v))) for k, v in form.items())
        else:
            options["body"] = str(form)
        if not any(str(k).lower() == "content-type" for k in headers):
            options["headers"] = dict(headers, **{"Content-Type": "application/x-www-form-urlencoded"})
    elif spec.get("body") is not None:
        options["body"] = spec.get("body") if isinstance(spec.get("body"), str) else json.dumps(spec.get("body"))
    result = page.evaluate("""async (args) => {
      try {
        const response = await fetch(args.url, args.options);
        const text = await response.text();
        let json = null;
        try { json = JSON.parse(text); } catch (err) { json = null; }
        const headers = {};
        response.headers.forEach((value, key) => { headers[key] = value; });
        return {ok: true, status: response.status, headers: headers, text: text, json: json};
      } catch (err) {
        return {ok: false, error: String(err)};
      }
    }""", {"url": target, "options": options})
    errors = []
    if not result.get("ok"):
        errors.append("fetch failed: %s" % short(result.get("error", "error"), 180))
        return result, errors
    expect = spec.get("expect") or {}
    expected_status = spec.get("expect_status", expect.get("status", expect.get("status_code")))
    if expected_status is not None and int(expected_status) != int(result.get("status", 0)):
        errors.append("status: expected %s, got %s" % (expected_status, result.get("status")))
    for key in ("json", "expect_json"):
        if key == "json" and "json" in expect:
            expected = expect.get("json")
        elif key == "expect_json" and "expect_json" in spec:
            expected = spec.get("expect_json")
        else:
            continue
        if result.get("json") != expected:
            errors.append("json: expected %s, got %s" % (short(json.dumps(expected), 100), short(json.dumps(result.get("json")), 100)))
    for expected in ([expect.get("json_contains")] if "json_contains" in expect else []) + ([spec.get("expect_json_contains")] if "expect_json_contains" in spec else []):
        if expected is not None and not json_subset(expected, result.get("json")):
            errors.append("json_contains: %s not in %s" % (short(json.dumps(expected), 100), short(json.dumps(result.get("json")), 100)))
    text_expectations = []
    for source in (expect, spec):
        for key in ("text_contains", "body_contains"):
            if key in source:
                value = source.get(key)
                if isinstance(value, (list, tuple)):
                    text_expectations.extend(str(v) for v in value)
                else:
                    text_expectations.append(str(value))
    for needle in text_expectations:
        if needle not in str(result.get("text", "")):
            errors.append("text_contains: %r not in response body" % short(needle, 100))
    if "text" in expect and str(expect.get("text")) != str(result.get("text", "")):
        errors.append("text: expected %r, got %r" % (short(expect.get("text"), 100), short(result.get("text"), 100)))
    headers_expect = expect.get("headers_contains") or spec.get("expect_headers_contains")
    if isinstance(headers_expect, dict):
        lower_headers = {str(k).lower(): str(v) for k, v in (result.get("headers") or {}).items()}
        for key, value in headers_expect.items():
            if lower_headers.get(str(key).lower()) != str(value):
                errors.append("header %s: expected %r, got %r" % (key, value, lower_headers.get(str(key).lower())))
    return result, errors

def scenario_routes(spec):
    raw = []
    for key in ("routes", "fixtures", "api"):
        value = spec.get(key)
        if value is not None:
            raw.append(value)
    return raw

def run_scenario(browser, spec, kind, pages, default_viewport, global_routes, label_prefix):
    name = str(spec.get("name") or ("%s_%d" % (kind, label_prefix)))
    errors = []
    detail_bits = []
    page_rel = spec.get("page") or spec.get("path")
    if not page_rel and pages:
        page_rel = pages[0]
    viewport = default_viewport
    custom_vp = spec.get("viewport")
    if isinstance(custom_vp, dict):
        viewport = {"name": str(custom_vp.get("name") or "custom"), "width": int(custom_vp.get("width", 390)),
                    "height": int(custom_vp.get("height", 844)), "is_mobile": bool(custom_vp.get("is_mobile", False))}
    hits = []
    routes = list(global_routes or [])
    scenario_raw_routes = scenario_routes(spec)
    routes.extend(scenario_raw_routes)
    require_all = bool(spec.get("require_routes", False))
    context, route_meta = make_context(browser, viewport, "%s:%s" % (label_prefix, name), routes, hits, require_all=require_all)
    page = context.new_page()
    sink = new_sink()
    attach(page, sink)
    loaded = False
    try:
        if page_rel:
            page.goto(resolve_page(page_rel), wait_until="load", timeout=TIMEOUT_MS)
        else:
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=TIMEOUT_MS)
        loaded = True
        if SETTLE_MS > 0:
            page.wait_for_timeout(SETTLE_MS)
    except Exception as exc:
        errors.append("page load: %s" % short(exc, 220))
    if loaded:
        actions = spec.get("actions") or []
        if isinstance(actions, dict):
            actions = [actions]
        if not isinstance(actions, list):
            errors.append("actions must be a list")
            actions = []
        for index, action in enumerate(actions):
            try:
                kind_name = run_action(page, action)
                detail_bits.append(str(kind_name))
            except Exception as exc:
                action_name = action.get("action") if isinstance(action, dict) else "?"
                errors.append("action %d %s: %s" % (index + 1, action_name, short(exc, 220)))
                break
        request_spec = spec.get("request")
        if isinstance(request_spec, dict):
            request_spec = dict(request_spec)
            for key in ("expect", "expect_status", "expect_json", "expect_json_contains",
                        "expect_text_contains", "expect_headers_contains"):
                if key in spec and key not in request_spec:
                    request_spec[key] = spec[key]
            try:
                response, request_errors = run_request(page, request_spec)
                detail_bits.append("%s %s -> %s" % (str(request_spec.get("method", "GET")).upper(),
                                                   request_spec.get("url") or request_spec.get("path"), response.get("status", "error")))
                errors.extend(request_errors)
            except Exception as exc:
                errors.append("request: %s" % short(exc, 220))
    required_patterns = []
    scenario_normalized = normalize_routes(scenario_raw_routes)
    for item in scenario_normalized:
        try:
            pattern = route_pattern(item)
        except Exception:
            pattern = None
        if pattern and (item.get("required") or require_all):
            required_patterns.append(pattern)
    seen_patterns = {hit.get("pattern") for hit in hits}
    for pattern in required_patterns:
        if pattern not in seen_patterns:
            errors.append("required API fixture not hit: %s" % pattern)
    try:
        context.close()
    except Exception:
        pass
    hit_patterns = sorted({str(hit.get("pattern")) for hit in hits})
    if hit_patterns:
        detail_bits.append("fixtures hit: %s" % ", ".join(hit_patterns))
    if errors:
        detail = "; ".join(errors[:5])
    else:
        detail = "; ".join(detail_bits) if detail_bits else "passed"
    return {"name": name, "ok": not errors, "detail": detail, "hits": hits}

def main():
    browser_name = str(JOB.get("browser", "chromium")).lower()
    result = {"engine": {}, "page_results": [], "interaction_results": [], "api_results": [],
              "external_requests": EXTERNAL, "local_requests": 0, "global_hits": []}
    with sync_playwright() as playwright:
        engine = getattr(playwright, browser_name, None)
        if engine is None:
            result["fatal"] = "unknown browser type: %s" % browser_name
            print(json.dumps(result))
            return
        args = [str(x) for x in (JOB.get("browser_args") or [])]
        if browser_name == "chromium":
            args.extend(["--disable-background-networking", "--disable-component-update", "--disable-sync",
                         "--disable-default-apps", "--no-first-run", "--metrics-recording-only",
                         "--disable-domain-reliability", "--disable-client-side-phishing-detection"])
        try:
            browser = engine.launch(headless=bool(JOB.get("headless", True)), args=args)
        except Exception as exc:
            result["fatal"] = short(exc, 800)
            print(json.dumps(result))
            return
        try:
            result["engine"] = {"browser": browser_name, "browser_version": browser.version}
            pages = [str(item) for item in (JOB.get("pages") or [])]
            viewports = JOB.get("viewports") or [{"name": "mobile", "width": 390, "height": 844}]
            global_routes = JOB.get("global_routes") or []
            global_hits = []
            result["global_hits"] = global_hits
            for rel in pages:
                page_result = {"path": rel, "loaded": False, "load_error": None, "viewports": [],
                               "console_errors": [], "page_errors": [], "request_errors": []}
                sink = new_sink()
                context, _ = make_context(browser, viewports[0], rel, global_routes, global_hits)
                page = context.new_page()
                attach(page, sink)
                try:
                    page.goto(resolve_page(rel), wait_until="load", timeout=TIMEOUT_MS)
                    page_result["loaded"] = True
                except Exception as exc:
                    page_result["load_error"] = short(exc, 300)
                if page_result["loaded"]:
                    for index, viewport in enumerate(viewports):
                        if index > 0:
                            try:
                                page.set_viewport_size({"width": int(viewport.get("width", 390)),
                                                        "height": int(viewport.get("height", 844))})
                                if SETTLE_MS > 0:
                                    page.wait_for_timeout(min(SETTLE_MS, 100))
                            except Exception as exc:
                                page_result["viewports"].append({"name": viewport.get("name", "viewport"), "error": short(exc, 200)})
                                continue
                        item = {"name": viewport.get("name", "viewport")}
                        try:
                            metrics = page.evaluate(METRICS_JS, TOLERANCE)
                            item.update(metrics)
                        except Exception as exc:
                            item["error"] = short(exc, 200)
                        page_result["viewports"].append(item)
                page_result["console_errors"] = list(sink["console_errors"])
                page_result["page_errors"] = list(sink["page_errors"])
                page_result["request_errors"] = list(sink["request_errors"])
                result["page_results"].append(page_result)
                try:
                    context.close()
                except Exception:
                    pass
            interactions = JOB.get("interactions") or []
            for index, spec in enumerate(interactions):
                if not isinstance(spec, dict):
                    result["interaction_results"].append({"name": "interaction_%d" % (index + 1), "ok": False, "detail": "interaction must be an object"})
                    continue
                result["interaction_results"].append(run_scenario(browser, spec, "interaction", pages, viewports[0], global_routes, "interaction"))
            api_scenarios = JOB.get("api_scenarios") or []
            for index, spec in enumerate(api_scenarios):
                if not isinstance(spec, dict):
                    result["api_results"].append({"name": "api_%d" % (index + 1), "ok": False, "detail": "API fixture scenario must be an object"})
                    continue
                result["api_results"].append(run_scenario(browser, spec, "api_fixture", pages, viewports[0], global_routes, "api_fixture"))
        finally:
            try:
                browser.close()
            except Exception:
                pass
    result["external_requests"] = EXTERNAL
    result["local_requests"] = LOCAL_COUNT[0]
    print(json.dumps(result))

try:
    main()
except Exception as exc:
    print(json.dumps({"fatal": short(exc, 800)}))
'''