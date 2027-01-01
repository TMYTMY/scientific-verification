# scientific-verification — Scientific Verification Gate

Prove that code, data and reports are correct with **falsifiable experiments, mathematical invariants and machine
determinism** — instead of "eyeball review" and "should be fine".

An agent skill (Hermes / Claude Code / Codex / Cursor compatible): a delivery gate for coding and data work.

## Version 5: fast stateless checks + Strict gate

`v5.0.0` replaces the heavy v4 task state machine with 5 stateless, zero-config commands (while keeping the full Strict `snapshot → lock → check` gate for high-risk work):

| Command | Purpose |
|---|---|
| `python harness/run.py web --url http://127.0.0.1:3000 --routes / /market --reload` | Real Chromium smoke check for **Next.js / local dev servers** (or `web . --browser` for static HTML+JS): catches error overlays, hydration mismatches, broken CDN images, `/api/*` 4xx/5xx, 390px overflow, clipped controls under `overflow-x: hidden`, and reload state loss |
| `python harness/run.py data --compare tableau.csv sql.csv --key date,ch --sum gmv --tol 0.01` | <1s Tableau vs SQL CSV diff (`--sql` for 20ms hazard lint; `--config` for formal contracts) |
| `python harness/run.py dag dags/foo.py` | <100ms stateless Airflow DAG AST check |
| `python harness/run.py scan [--base main]` | Stateless anti-cheat scan + high-risk path escalation (powers `sv-gate` `fast_repos`; pass `--base main` for full multi-commit branch audit) |
| `python harness/run.py learn --escaped --domain web --blindspot browser-only --guard <test>` | Escaped-bug ledger + hard-capped 15-lesson `.agents/lessons.md` + `--stats` review |

High-risk work (money, auth, DB migrations, CI workflows, external/financial reports) uses [references/strict.md](references/strict.md).

## The four pillars

1. **Falsify first** — assume the deliverable is wrong: prove the test or control fails before fixing (or lock a passing equivalence baseline before refactoring and prove mutation sensitivity after green), then lock acceptance by content hash
2. **Orthogonal redundancy** — compute the same thing through two independent sources, algorithms or tools; they must agree
3. **Invariants** — sums, row counts, `diff = 0`, schema, zero resource leaks: identities that hold at the boundaries
4. **Hermetic replay** — same input, same environment, same version: anyone re-running gets the same hash

## Classify every claim (the most expensive mistake)

| Type | Examples | Who decides |
|---|---|---|
| Decidable | compile/types, exit codes, schema, row counts, `diff = 0` | machine verifies 100%, never push it to human eyes |
| Semi-decidable | performance trade-offs, benchmark distributions, metric definitions | machine produces the numbers; pass a pre-set threshold or escalate |
| Non-decidable | UI aesthetics, business strategy, priority | human only — never pretend a machine verified it |

## Verification depth (by blast radius)

- **Tier 1** — money flow, auth, DB migrations, core algorithms, external financial/data reports: all four gates (0A +
  0B Mutation Check) + random/oracle sampling `N >= 200`
- **Tier 2** — normal features, bugfixes, internal APIs, routine analysis: 0A Red→Green + lock + regression +
  `check`; Gate 1 or Gate 2 (one); Gate 0B only when a core condition/calculation changed or 0A used a stub
  (1 mutation); data: the six traps checklist
- **Tier 3** — pure styling, copy config: build + lint + smoke check only

One diff can carry several tiers. With a human-approved, git-tracked `tier1-scope.md` manifest matching `HEAD`, each changed file is tiered on its own: manifest paths and everything they depend on are Tier 1, doubt escalates, the rest drops to Tier 2 or 3. Without the manifest the whole task takes its highest tier. See [references/scoped-tiering.md](./references/scoped-tiering.md).

## The four gates

| Gate | What it enforces |
|---|---|
| **0A — lock before implementation** | Snapshot dirty worktree (`PRE_STATUS`/`BASE`), write every Gate 0/1/2 check in one pass, prove pre-lock behaviour, fingerprint `LOCK` |
| **0B — mutation after green** | Break one line, watch a passing test go red, revert by edit, and prove the file hash `== PRE` |
| **1 — Orthogonal redundancy** | Two independent paths must agree; brute-force oracle; shared machine-readable schema contracts; real state over mocked state; watch common-source bias |
| **2 — Invariants** | Idempotence, reversibility, conservation, metamorphic properties, state-machine transitions, `diff = 0` on history |
| **3 — Hermetic replay** | Frozen seed/clock/input, one zero-argument replay command, no repo pollution, no leftover temp files |

## Quickstart (filled Task Cards)

**Tier 1 — full card:**
```markdown
Goal: POST /orders rejects qty <= 0 with 422; existing qty >= 1 behaviour unchanged. Timezone: UTC.
Tier: 1 | Start: proceed (source: issue #412)
Acceptance (source in brackets):
1. [0A] test_reject_zero_qty exits 1 before the fix (AssertionError: 201 != 422) [issue #412]
2. [1] handler returns 422 AND a direct DB query shows 0 rows inserted for that request [independent path: DB state, not the response]
3. [2] idempotent retry: same request twice leaves exactly 1 order (conservation, no duplicate)
4. [0B] mutation: `if qty < 1` -> `if qty < 0` flips test_reject_zero_qty from PASS to FAIL; hash == PRE after edit-revert
5. [domain] mypy --strict 0 errors; existing orders suite 212 passed; `run.py check` PASS: changed = orders.py + test_orders.py only, scan_added 0 hits, removed_assertion_lines=0
Lock: BASE=1a2b3c4 | PRE_STATUS=0 | LOCK=9f2c41ab0e7d test_orders.py (re-verified 100%)
Evidence: pytest exit 0, 213 passed; mutation run exit 1; DB row counts 0 then 1 [read]
Replay: python -m pytest tests/test_orders.py
```

**Tier 2/3 — 3-line short card:**
```markdown
Goal: POST /orders rejects qty <= 0 with 422 (UTC) | Tier: 2 | Start: proceed (issue #412)
Lock: BASE=1a2b3c4 | PRE_STATUS=0 | LOCK=9f2c41ab0e7d test_orders.py
Evidence: check exit 0; pytest 213 passed; DB rows 0 then 1 [read] | Replay: python -m pytest tests/test_orders.py
```

## The harness: decidable checks as exit codes

Everything a machine can decide is code in [harness/](./harness/README.md), not prose an agent has to retype:

```bash
python harness/run.py snapshot                 # BASE / PRE_STATUS / PRE_HASHES before any work
python harness/run.py lock tests/test_orders.py   # LOCK digest for the Task Card (--tier3 if pure Tier 3)
python harness/run.py check                    # LOCK, user files intact, anti-cheat scans, manifest -> exit 0/1/2
python harness/run.py selftest                 # does the harness still catch its locked defect corpus?
```

On the locked corpus (137 frozen cases: 96 planted defects, 41 clean controls) the harness catches 96/96 planted
defects with 0/41 false alarms. Details, limits and the speed numbers: [harness/BACKTEST.md](./harness/BACKTEST.md).
Judgement (Gate 1 independence, invariant choice, the Gate 0B
mutation itself, the dependency walk, HITL) stays in `SKILL.md`, and the harness says so in every report.

## When NOT to use (and what it costs)

- Exploration, spikes, throwaway prototypes, one-off scripts nobody depends on: the gates cost more than the artifact.
- Tier 1 is genuinely slower — all four gates plus mutation plus `N >= 200` sampling is roughly 2–3× the delivery time of
  "just ship it". That is the point for money flow and external reports; it is waste for a styling tweak.
- If acceptance criteria cannot be traced to an external source, **or** the work has irreversible external effects, the
  skill deliberately stops and asks instead of guessing.

## Repository layout

```
SKILL.md                Shared rules: claim types, tiering, the four gates, Task Card, self-healing, HITL boundary
harness/                Executable checks (run.py), locked defect corpus (mutants/), selftest, backtest, bench
install.py / install.sh Copy the skill + sv-gate plugin into $HERMES_HOME, verify and drift-check them
references/coding.md    Pure code: features, bugfixes, refactors, performance, API/UI, CLI, scripts
references/data.md      Pure data: reports, sheets, dashboards, SQL, reconciliation, metric audits
references/scoped-tiering.md   Several tiers in one diff: the manifest, the dependency walk, a worked example
references/manual-fallback.md  What to do by hand when the harness cannot run
references/windows.md          PowerShell 5.1 / cross-platform shell rules
references/self-healing.md     Bounded self-healing: 3 stop rules
CHANGELOG.md            What changed per version
hermes-plugin/sv-gate/  Optional Hermes plugin that enforces the harness: blocks `git commit` until `run.py check` passes
```

Mixed work (DAG/ETL/pipelines, export scripts, report generators) reads both references.

## Install

**Hermes Agent** — clone into the profile's skills directory:

```bash
git clone https://github.com/TMYTMY/scientific-verification.git ~/.hermes/skills/productivity/scientific-verification
cd ~/.hermes/skills/productivity/scientific-verification && ./install.sh   # skill already in place; installs the plugin
```

**Windows (no bash)** — the installer is a plain Python script (stdlib only, Python 3.8+); `install.sh` is a thin
wrapper around it:

```powershell
git clone https://github.com/TMYTMY/scientific-verification.git
cd scientific-verification
py -3 install.py           # copies skill + sv-gate plugin into %HERMES_HOME% (default %USERPROFILE%\.hermes)
py -3 install.py --check   # exit 1 on drift between the repo and the installed copy
py -3 install.py --dry-run # print what would change; writes nothing
```

**Other agents** — use `SKILL.md` as a rules file and attach the relevant `references/` file per task type. Keep the
`harness/` directory next to it (Python 3.8+, stdlib only); without it, follow `references/manual-fallback.md`.

**Install (repo → profile)** — this repo installs both halves, then runs the tests:

```bash
git clone https://github.com/TMYTMY/scientific-verification.git
cd scientific-verification && ./install.sh      # copies skill + sv-gate plugin into $HERMES_HOME
./install.sh --check                             # exit 1 on drift between the repo and the installed copy
./install.sh --dry-run                           # print what would change; writes nothing
```

**Enforcement (Hermes, optional)** — loading the skill does not make an agent run the harness. In practice the skill
was loaded 23 times and the harness ran on zero real deliveries. `hermes-plugin/sv-gate/` closes that gap with a
`pre_tool_call` hook: it auto-snapshots before edits, verifies staged/simulated index blobs via `--commit-set`, and
blocks `git commit` unless the task has a fresh snapshot (one snapshot covers one commit) and `run.py check` exits 0.
Pure Tier 3 changes use `run.py lock --tier3`; `[sv-skip: <reason>]` is the logged escape hatch. `install.sh` copies
it to `$HERMES_HOME/plugins/sv-gate/`; add `sv-gate` to `plugins.enabled`, reload the gateway. Details in its README.

## Design principles

- Generic rules only: no company data, no real internal cases, no internal paths
- Machine-decidable work goes to the machine; never fake verification of non-decidable work
- Every conclusion carries real evidence (stdout, row counts, logs, HTTP codes, hashes); no evidence means "unverified"
- Every command in this skill has been executed for real; the anti-cheat scanners carry a locked corpus of planted
  defects and clean controls, and `run.py selftest --meta` mutates the harness itself to prove that corpus can fail it

## License

MIT
