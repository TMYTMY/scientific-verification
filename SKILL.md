---
name: scientific-verification
description: "Use when a coding (feature, bugfix, refactor, performance, script, API/UI) or data deliverable (report, SQL, sheet, dashboard, reconciliation, DAG/ETL) must be proven correct: falsify first and lock acceptance by hash, orthogonal redundancy, invariants, hermetic replay; ship anything machine-decidable without a human in the loop."
version: 3.8.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.8.0

Prove code, data, and reports correct via falsifiable experiments, mathematical invariants, and machine determinism. Four pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. Shared rules and judgement calls live here; machine-decidable checks live in [harness/](./harness/README.md) (run, never re-type).

## The harness (run it; do not re-implement it)

`<skill>` = directory holding this file. Run from project directory; Python 3.8+, stdlib only.

| When | Command | Checks / records |
|---|---|---|
| Before touching anything | `python <skill>/harness/run.py snapshot` | `BASE`, `PRE_STATUS`, `PRE_HASHES`, scratch exclude, manifest state; refuses to overwrite (`--force` is logged and fails `check`; `--rebase-pre` after a human edited during a wait) |
| After Gate 0A pre-lock proof | `python <skill>/harness/run.py lock <acceptance files...>` | `LOCK` digest for Task Card; auto-adds `conftest.py` / runner config |
| Before delivery & after each self-heal round | `python <skill>/harness/run.py check` | `LOCK` (missing = fail unless `--tier3`), `PRE_HASHES`, blast radius, anti-cheat scans, manifest/templates; `--base` must equal snapshot `BASE` |

Exit `0` = pass, `1` = fail, `2` = usage/env error (`--json` for JSON). Fix or explain every hit one by one. **Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk/doubt escalation, metric definitions, HITL decisions. Benchmarks: [BACKTEST.md](./harness/BACKTEST.md). Without the harness, follow [references/manual-fallback.md](./references/manual-fallback.md) and write `"anti-cheat scans not run"` in the report.

## Load routing (read this first)

| Task type | Extra detail to load |
|---|---|
| **Pure code** (features, bugfixes, refactors, perf, API, UI, CLI, scripts) | [references/coding.md](./references/coding.md) |
| **Pure data** (reports, sheets, dashboards, SQL, reconciliation, metric audits) | [references/data.md](./references/data.md) |
| **Mixed** (DAG/ETL/pipelines, export/reconciliation scripts, report generators, SQL builders) | **read both** ([coding.md](./references/coding.md) + [data.md](./references/data.md)) |
| **Tier 3** (pure styling, copy config, throwaway probes) | nothing extra |

**Org / project conventions (read first):**
- Search `.agents/verification-templates/` for a matching template with `Approved-by != TODO` that was already tracked and clean before the task; if found, use as `[template:name]` without asking (`run.py check` fails if any template changes in-task).
- Load any installed `*-conventions` skill (timezone, table names, architecture, terminology); it overrides generic defaults here.
- Keep this file and `references/` generic: never write company data, real cases, or internal paths into them (distilled cases belong in project templates).

## When to Use

- Any coding, data, or mixed deliverable about to be called "done"
- User asks to "prove it", "reconcile it", or how you know counts/code are right
- Any uncertainty about an edge case, number, or definition from a real run
- **Skip for**: pure formatting, translation, chit-chat, no-code architecture discussion

## Step 1: classify every claim into one of three types

| Type | Examples | Verification & owner |
|---|---|---|
| **Decidable** | Compile/types, exit codes, schema, row counts, sums, `diff = 0`, DB/file/DOM state, zero leaks | **machine verifies 100%**; never push to human eyes |
| **Semi-decidable** | Perf trade-offs, benchmark distributions, metric definitions, causal attribution | machine outputs quantitative evidence; pass pre-set threshold or escalate |
| **Non-decidable** | UI aesthetics, business strategy, priority, breaking-change trade-offs, risk appetite | **human only**; never claim a machine verified it |

Never claim machine verification for a non-decidable claim, and never push a decidable claim to human eyes.

## Step 2: set the tier (how deep) and the start rule (whether to ask)

Two independent axes; do not conflate them.

### Axis 1: verification depth (by blast radius)

| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money flow, auth, DB migrations, core algos, external financial/data reports, prod writes | all 4 gates (0A + 0B mandatory) + random/oracle sampling `N >= 200` |
| **Tier 2** | Normal features, bugfixes, internal APIs, routine analysis reports, internal pipelines | gates 0A, 0B (spot `>= 1`; `>= 1`/new or refactored fn or req when 0A used stub/`PASS` baseline), 1, 3 + `>= 1` invariant + domain checklist |
| **Tier 3** | Pure UI styling, copy config, one-off diagnostic probes | build + lint + smoke (`LOCK=N/A` if no 0A file); label probes `"probe, did not pass the delivery gate"` |

#### Path-scoped tiering (one diff, several tiers)

**Default: one task, one tier** (every changed file takes the highest tier reached in the task). Lifted only when `.agents/verification-templates/tier1-scope.md` is git-tracked, `Approved-by != TODO`, and clean vs `HEAD` (staged & unstaged — checked against `HEAD`, never `BASE`, by `run.py snapshot`/`check` so dirty trees cannot self-approve; `check` fails if edited in-task).

With an approved manifest, tier each changed file by its highest applicable rule:
- **Tier 1** if old/new path sits under a manifest prefix (`run.py check` lists direct hits), manifest code calls/depends on it or reads what it writes (directly or transitively), or Tier 1 by nature (manifest only adds scope; report gaps).
- **Escalate on doubt** to Tier 1: dynamic imports, reflection, config dispatch, shared tables/queues, generated code, or a walk stopped early.
- **Otherwise**: Tier 2 or Tier 3 per Axis 1.

Human owns the manifest (propose changes, never edit in-task). Static gate, full regression, and `run.py check` (`LOCK=N/A` only when whole diff is Tier 3) cover the whole diff. Walk & worked example: [references/scoped-tiering.md](./references/scoped-tiering.md).

### Axis 2: start rule (by traceability and reversibility)

| Situation | Action |
|---|---|
| Acceptance traces to external source (`SPEC`, schema, issue, failing test, user's words, approved template) **and** locally reversible | **proceed with zero approvals** |
| Acceptance must be **invented** (new metric/def, ambiguous TZ/dedup/exclusion, conflicting spec readings) | draft Task Card, **ask all at once**; store approved card in `.agents/verification-templates/<task-type>.md` with `Approved-by: <human/date>` (`TODO` until approved) and reuse |
| Irreversible / prod / external send | verify locally as normal, then present dry-run/draft confirmation **before** actual write/send |

**Two-layer Goodhart guard**: external-source traceability + Gate 0A falsification + Gate 0B mutation closes both weak-pre-lock tests and post-lock edits.

## The four scientific gates

### Gate 0: falsifiability and non-invasive lock (0A before impl, 0B after green)

A test that always passes carries zero information: the verifier must first prove it can report failure, and locking must not smear git history, touch user work, or trip hooks.

**Gate 0A (before implementation):**
1. Run `python <skill>/harness/run.py snapshot` (`BASE`, `PRE_STATUS`, `PRE_HASHES`, scratch exclude, manifest). **Never reset, stash-push, revert, or clean pre-existing work.**
2. Write all Gate 0/1/2 acceptance tests or audit scripts/SQL in one pass and prove pre-lock behaviour by task type:
   - **Bugfix**: repro exits `!= 0` before touching impl for target bug reason (not syntax/import/package error; add minimal stub signature first only if fix adds a new imported symbol/param/exception).
   - **New code feature**: add minimal stubs/signatures so imports/types resolve, run once for clean collection + semantic Red (a failure raised by the acceptance's own assertion or expected-exception check, never a collection/import/syntax/fixture error; e.g. pytest `Failed: DID NOT RAISE` counts, `ModuleNotFoundError` does not); prove 0B sensitivity across `>= 1` core line per new fn/req even on Tier 2 (standalone verifiers run positive+negative controls up front).
   - **Refactor / performance**: **in-place** (same path/signature) → equivalence/oracle tests **PASS** on existing code; a speed-up acceptance is the Red part (old impl for the A/B comparison comes from `git show BASE:<file>` into `.agents/scratch/`, never copied into the test) (+ 0B `>= 1` mutation/refactored fn); **structural** (move/rename/signature change without re-exports) → lock pre-edit golden fixture or resolve `old_path → new_path` via `importlib` inside locked test.
   - **Other shapes**: removal/deprecation → Red = acceptance asserting the removal (import/endpoint/flag gone); dependency upgrade → in-place refactor; bugfix + refactor → prove each part by its own row; flaky bug → Red via fixed seed or an N-run loop with the observed failure rate.
   - **Data / audit verifier**: `>= 1` invalid **positive control** injected into the verifier's own input (the output it audits, not the DAG's upstream input) fails; the bug repro against the old DAG is a separate Red; known-good historical **negative control** raises 0 false alarms. Lock verifier, frozen `--input-snapshot`, and pre-change `--baseline`; execute query/DAG live (never static post-change output).
3. Run `python <skill>/harness/run.py lock <acceptance files & frozen fixtures...>` (raw-byte hash = `git hash-object --no-filters`, no WIP commit; later locks log `old → new`).
4. Never weaken assertions, delete cases, or add skips; if acceptance is wrong or weak at 0B, log `"old hash → new hash + reason"`, strengthen it, re-lock, and prove the stronger test kills the surviving 0B mutant (0A Red cannot be re-run once impl is fixed).

**Gate 0B (after green — mandatory Tier 1; Tier 2 `>= 1` core branch, or `>= 1`/new or refactored fn/req when 0A used stub/`PASS` baseline):**
Run only once impl is complete and green. Record raw-byte `PRE` (`git hash-object --no-filters <impl file>` or SHA-256) → mutate 1 core logic line (`>` → `>=`, invert condition, drop SQL `WHERE` exclusion; for Python set `PYTHONDONTWRITEBYTECODE=1` / `python -B` or clear `__pycache__`, see [references/coding.md](./references/coding.md)) and confirm immediate **FAIL** → **revert by edit/backup only** (**never** `git checkout` / `git restore`), verify raw-byte hash `== PRE`, re-run green, and verify `LOCK` via `run.py check`.

### Gate 1: orthogonal redundancy

Cross-check logic/numbers via **two independent mechanisms**:
- ✅ Optimised impl vs brute-force oracle; static+dynamic checks; API vs real DB/FS state; two queries from different sources/granularities
- ❌ Running same test/SQL twice (proves stability, not correctness); mocking the SUT; copying impl into test; unverified prior output; formal-only checks (`HTTP 200`, non-empty output, 0 exceptions without structure/invariants)
- ⚠️ **Common-source bias**: shared broken intermediate table or buggy helper proves nothing; `>= 1` path must differ in source, granularity, or mechanism.

### Gate 2: invariants and properties

Single samples are easy to hit by luck or hardcode; verify domain-wide relations `∀x ∈ D`:

- **Algebraic**: idempotence `f(f(x)) = f(x)`, reversibility `decode(encode(x)) = x`, conservation (total = sum of parts; resource leak `Δ = 0`)
- **Metamorphic** (when no reference answer exists): `f(shuffle(x)) = f(x)`; tightening filter shrinks result `|f(S, P∧Q)| <= |f(S, P)|`
- **History / refactor**: frozen inputs `f_new(x) = f_old(x)`; out-of-scope history/modules `diff = 0`

Domain detail: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

### Gate 3: hermetic replayability

- Freeze `SEED`, mocked clock + timezone, locked input snapshot (concrete date/hash; `CURRENT_DATE`, `now()`, floating values forbidden).
- **One replay entry point (no worktree pollution)**: prefer native single commands (`pytest tests/test_x.py`, `npm test`, `cargo test`). Multi-step wrappers (`sys.exit(1)` on fail) go in `.agents/scratch/` on Tier 2/3 (`run.py snapshot` adds `**/.agents/scratch/` to `.git/info/exclude` — never `.gitignore`, never exclude `.agents/verification-templates/`); promote Tier 1 verifiers to tracked repo assets (`tests/verify_<task>.py`) or report appendix.
- **Cross-platform shell law**: one copy-pasteable command (`exit 0` = PASS). Never use `&&` (absent in PowerShell 5.1) or Bash-only `VAR=x cmd`; use active `python`/`python3`; quote `@...` args (PowerShell 5.1 splatting); in PowerShell 5.1 set `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` once per session before UTF-8 pipes (session setup, not part of the replay command); run for real.

## Task Card (locked at start, pasted into every delivery)

```markdown
Goal: <machine-readable spec: input / output / scope / concrete dates / TZ / boundaries>
Tier: <1|2|3> | Start: <proceed / approved (template path) / awaiting confirmation before write>
Scope (only with approved tier1-scope.md): T1=<paths + why> | T2=<paths> | T3=<paths>
Acceptance (source in brackets [SPEC#x] [Issue#n] [user's words] [template:name]):
1. [Gate 0A falsification] <Red→Green, baseline, or positive/negative control>
2. [Gate 1 orthogonal] <path A vs path B + pre-set tolerance>
3. [Gate 2 invariant] <idempotence / conservation / metamorphic / state machine / diff=0 / continuity>
4. [Gate 0B mutation] <broken line, test PASS→FAIL, hash == PRE after edit-revert>
5. [Domain check] <coding: regression + diff/status vs BASE/PRE_STATUS | data: 6 traps (both if mixed)>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<dirty count (PRE_HASHES ok)> | LOCK=<digest> <files> (100% ok; N/A pure Tier 3)
Evidence: <`run.py check` verdict + every hit explained; real stdout, exit code, metrics; [read]/[computed]/[estimated ± error]; N=, seed=>
Replay: <single cross-platform command, 0 interactive args (fixed paths/flags allowed)>
```

Examples: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

## Procedure (autonomous loop with bounded self-healing)

1. `python <skill>/harness/run.py snapshot` → load ref + `*-conventions` → set tier & start rule → write Task Card.
2. Write all Gate 0/1/2 acceptance in one pass → prove 0A pre-lock behaviour → `python <skill>/harness/run.py lock <files>` (`N/A` only on pure Tier 3).
3. Implement → static gate → Gates 1–2 → regression → Gate 0B + Gate 3 replay → `python <skill>/harness/run.py check` exits 0 or every hit explained.
4. **Bounded self-healing (max 3 rounds)**:
   - On failure (suspect broken verifier/env first on implausible all-red runs): falsifiable root-cause hypothesis → edit impl only (never `LOCK`, except a Gate 0A step 4 strengthening with `old → new LOCK`) → re-run all gates in full.
   - Track lexicographic `V_t = (S_t, −E_t)` across `S_t` (`1=static/compile`, `2=Gate 0/unit`, `3=oracle/invariant`, `4=regression`, `5=Gate 0B/replay/check`) vs high-water `V* = max` of earlier rounds (round 1 has no `V*`: it only sets it), with `Sig_t = (target check/file, error type, digest)` anchored on immutable acceptance at `S ∈ {2,3}` and failing rule/test/mutant/scan at `S ∈ {1,4,5}`; `seen_sigs` holds the sigs of earlier rounds that ended at stage `S*`.
   - Per round, first match wins: (a) strictly beats `V*` (`S_t > S*`, or `S_t == S*` & `E_t < E*`) → `stall = 0`; (b) `S_t == S*` and `Sig_t ∈ seen_sigs` → circuit-breaker (1); (c) `S_t == S*`, `E_t == E*` and `Sig_t ∉ seen_sigs` (same stage and count, different error) → `stall = 0`; (d) anything else, including every stage drop `S_t < S*` and every return to `S*` with `E_t > E*`, whatever its sig → `stall += 1`.
   - **Circuit-breakers** (stop immediately with 4-part report: Hypothesis / Experiments + commands / Verbatim Evidence + minimal repro / Root cause & options): (1) `stall >= 2` or rule (b); (2) provably mutually exclusive requirements/limits; (3) fix requires prod write, file deletion, or public API break; (4) round 3 ends still red.
5. **Three-layer delivery (no trailing question)**: Conclusion (`X` done) → Evidence (Task Card) → one-command replay.

## Where to hand back to a human (HITL boundary)

Ask a human only in these five cases and **ask everything at once**:
1. **Non-decidable**: taste, business strategy, priority, business thresholds, breaking-change trade-offs
2. **No external acceptance source**: new metric/def (save in `.agents/verification-templates/` with `Approved-by`)
3. **Irreversible external effects**: emails/messages, file sharing, webhooks, publish, protected-branch merge
4. **Destructive / production**: deleting files, live service config edits, prod table writes
5. **Self-healing circuit-break**: four-part report for human decision

Everything else decidable and locally reversible: verify, execute, and report evidence.
