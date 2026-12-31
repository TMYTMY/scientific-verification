# Web smoke verification (references/web.md)

Stateless real-Chromium smoke verifier for **Next.js / React / Tailwind / SPA dev servers** and **static HTML+JS sites**. Zero config required.

## Next.js / local app server (e.g. `TGC-web-v2`)
Start your server (`npm run dev` or `npm run build && npm run start`), then run:
```bash
python <skill>/harness/run.py web \
  --url http://127.0.0.1:3000 \
  --routes / /market \
  --allow-read-host '*.digitaloceanspaces.com' \
  --allow-read-host 'api-uat.cardstation.app' \
  --reload
```
Or pass `--start "npm run start"` to auto-start and tear down the server.

## Static HTML + JS sites
```bash
python <skill>/harness/run.py web . --browser
```
Passing mixed paths (e.g. `index.html app.js styles.css`) safely skips non-HTML assets and falls back to scanning HTML pages under the repo root.

## What real Chromium checks
1. `page_load`: HTTP `< 400` and no Next.js error overlay (`#__next_error__`, client-side exception, unhandled runtime error, 404 page).
2. `blank`: visible text or visible non-zero media.
3. `broken_images`: visible `<img>` with `naturalWidth === 0` (catches dead CDN / relative image links).
4. `console_and_hydration`: zero `console.error`, uncaught `pageerror`, or React 19 hydration mismatches.
5. `network_errors`: zero failed requests or HTTP `>= 400` (including `/_next/static/*` and `/api/*` XHR/fetch; pass `--ignore-status 401` if unauthenticated 401 is expected).
6. `external_network`: loopback HTTP + loopback WebSockets (Next.js HMR) are allowed. External `GET/HEAD/OPTIONS` require `--allow-read-host GLOB`. External `POST/PUT/PATCH/DELETE` and external WebSockets are **always** aborted and failed.
7. `layout_and_overflow`: checks `1280x800` and `390x844` (override with `--viewport WxH`) for horizontal overflow **and** clipped interactive controls hidden behind `overflow-x: hidden`.
8. `reload_persistence` (`--reload`): reloads each route and re-verifies no blank screen, errors, or lost state (`after_reload` in `--spec`).

## Optional `--spec spec.json`
```json
{
  "routes": [{"url": "**/api/board*", "status": 200, "json": {"items": []}}],
  "interactions": [{
    "name": "search persists",
    "route": "/market",
    "actions": [{"action": "fill", "selector": "#q", "value": "charizard"}, {"action": "click", "selector": "#apply"}],
    "after_reload": [{"action": "expect_text", "selector": "#result", "text": "charizard"}]
  }]
}
```
Actions: `click`, `fill`, `select`, `press`, `wait`, `expect_text`, `expect_value`, `expect_visible`, `expect_hidden`, `expect_count`, `expect_url`, `expect_js`.

## Limits
Only loopback URLs (`127.0.0.1`, `localhost`, `::1`) are accepted. Non-decidable aesthetics and real production auth/payments require human review. Prefer `next build && next start` over `next dev` before merging.
