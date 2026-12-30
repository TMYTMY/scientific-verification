# Web verification (references/task-web.md)

`harness/task_web.py` checks a static or browser-rendered web deliverable with a Python 3.8+ standard-library
static pass and an optional real Playwright pass. Import it and call:

```python
import task_web
results = task_web.run(root, paths, config)
```

`root` is a `pathlib.Path` to the site root. `paths` is a list of relative page/directory paths (globs allowed);
`[]` scans every HTML file under `root`, skipping `.git`, `node_modules`, caches and virtualenvs. `config` is the
`web` subsection of your task config (a dict; `None` is `{}`). Every result is
`{"name": str, "status": "pass"|"fail"|"warn"|"skip", "detail": str}` with lowercase statuses. Bad inputs return a
`root`, `config`, `input_paths` or `harness_error` failure instead of raising.

## Static pass (always runs, stdlib only)

- `no_live_url` fails when any path is `http(s)://`/`//`, or `config` supplies a live `url`, `base_url`,
  `live_url`, `target_url`, `page_url` or `origin`. Only relative local paths are ever opened.
- `input_paths` fails for missing paths, non-HTML files, absolute/`~` paths, `..` escapes, or a glob with no hits.
- `static_local_links` parses HTML with `html.parser` and checks local `href`, `src`, `srcset`, `poster`,
  `action`, `data`, `cite`, `background`, `manifest` and SVG `href`/`xlink:href`. It ignores external schemes,
  protocol-relative URLs, `#`/`#/` router links, template placeholders and `data`/`javascript`/`mailto` values.
  It resolves query strings, percent-encoding, root-relative paths, `<base href>`, directory links
  (`index.html`/`index.htm` required) and anchors against parsed `id`/`a name` values. Broken names include the
  source page, attribute and reason (`not found`, `escapes root`, `directory has no index.html`,
  `missing anchor`). Set `config.check_anchors = False` to check files only. If no HTML page is found the check
  is `skip`.

## Optional real Playwright pass

Browser checks are disabled unless `config.playwright` is enabled (a dict, `True`, or a truthy interpreter path),
or `interactions`/`api_fixtures`/`fixtures` are configured. A disabled or unavailable optional browser returns one
`browser_checks` `skip` result; `playwright.required = True` turns unavailability into `fail`.

```python
config = {
    "playwright": {
        "enabled": True,
        "python": "/path/to/venv/bin/python",
        "browsers_path": "/path/to/ms-playwright",
        "browser": "chromium",
        "timeout_ms": 15000,
        "settle_ms": 200,
        "headless": True,
        "viewports": [{"name": "mobile", "width": 390, "height": 844}],
        "console_error_ignore": ["ResizeObserver"],
    },
    "overflow_tolerance_px": 1,
    "interactions": [...],
    "api_fixtures": [...],
}
```

Top-level aliases: `viewport`/`viewports`/`mobile`, `overflow`/`check_overflow`, `blank`/`check_blank`,
`console`/`console_errors`/`check_console`, `overflow_tolerance_px`, `console_error_ignore`,
`playwright_python`/`playwright_browsers_path`. `playwright.env` adds subprocess environment variables. The
harness starts a loopback-only HTTP server on `127.0.0.1` with an ephemeral port and launches the real browser
through `python -B -c <runner>`; it is stdlib-only itself. A context-wide route aborts every non-loopback
request, WebSocket routing closes all sockets, service workers are blocked, and live navigation URLs are
rejected before launch.

Browser results (only when the browser starts):

- `browser_engine`: browser version, Playwright version and interpreter.
- `browser_page_load`: every selected page opened without a load error.
- `browser_blank`: fails when a page has no visible text and no visible media.
- `browser_mobile_overflow`: at each viewport, fails when
  `max(html.scrollWidth, body.scrollWidth) - clientWidth` exceeds the tolerance; lists offending elements.
- `browser_console_errors`: fails on `console.error`, uncaught exceptions, failed local resources, or local HTTP
  4xx/5xx document/script/style/image/font/media responses (XHR/fetch responses are covered by API fixtures).
- `browser_external_network`: fails when any external HTTP(S)/WebSocket request was attempted (and blocked);
  otherwise passes and reports how many loopback requests were served.
- `browser_interactions` and `browser_api_fixtures`: `skip` when none are configured, otherwise pass/fail with
  per-scenario failure detail.

## Interactions

Each entry is `{"name": str, "page": "index.html", "actions": [...]}`. Actions are dicts with `action` (alias
`type`), `selector` (alias `target`/`locator`), `value`/`text`, optional `timeout_ms`. Supported actions:
`click`, `dblclick`, `fill`, `type`, `press` (`key`), `select`, `check`, `uncheck`, `hover`, `focus`,
`wait` (`ms` or selector), `wait_for`, `wait_for_url`, `goto` (`page`/`path`/`url`), `reload`, and assertions
`expect_text` (`exact` optional), `expect_value`, `expect_visible`, `expect_hidden`, `expect_attached`,
`expect_count`, `expect_attribute` (`name`), `expect_url`, `expect_js` (`expression`, optional `expected`).
Assertions poll until timeout.

```python
{"name": "counter clicks", "page": "index.html", "actions": [
    {"action": "click", "selector": "#inc"},
    {"action": "expect_text", "selector": "#count", "text": "1"}]}
```

## API fixtures

`routes` (or `fixtures`/`api` inside a scenario) intercepts requests before any network. A route dict takes a
Playwright URL glob `url` (also `pattern`/`glob`; a plain `/api/x` becomes `**/api/x*`), optional `method`
(mismatch falls through), `status` (default 200), `headers`, `content_type`, `delay_ms`, `abort`, `required`, and
one body form: `json` (JSON-encoded), `body` (string or JSON-encoded value), or `text`. A mapping
`{"**/api/x": {"status": 200, "json": {...}}}` is accepted too. If a scenario has `request`, it runs
`fetch()` from the page: `url`/`path`, `method`, `headers`, `json`, `form` or `body`, plus `expect`
`status`, `json` (exact), `json_contains` (subset), `text`, `text_contains`, `headers_contains`, or top-level
`expect_status`/`expect_json`/`expect_json_contains`. Set `require_routes: True` or route `required: True` to fail
when a fixture is never hit. Top-level `fixtures` or dict-form `api_fixtures` register global routes for every
page; scenario-form `api_fixtures` is a list.

```python
"api_fixtures": [{
    "name": "hello renders", "page": "index.html",
    "routes": [{"url": "**/api/hello", "method": "GET", "status": 200, "json": {"message": "hi"}}],
    "actions": [{"action": "click", "selector": "#load"},
                {"action": "expect_text", "selector": "#result", "text": "hi"}]}]
```

## Tests and limits

Run `python harness/test_task_web.py -v`. Tests cover result shape, static good/bad links, live-URL rejection,
missing paths, optional/required browser handling, and real-browser good/bad sites when a Playwright interpreter is
found (`SV_TASK_WEB_PLAYWRIGHT_PYTHON` or `sys.executable`). See [runtime tests](task.md).
Static link rules are heuristics, not a full HTML parser; aesthetics, visual layout, real backends, auth and
cross-browser rendering are non-decidable or out of scope.
