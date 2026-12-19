---
name: scientific-verification
description: "Use when a code or data deliverable must be proven correct before it is called done: falsify, lock, replay."
version: 3.10.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.10.0

Prove code, data, and reports correct via falsifiable experiments, invariants, and determinism. Four pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. Shared rules here; machine-decidable checks in [harness/](./harness/README.md) (run, never re-type).

## The harness (run it; do not re-implement it)

`<skill>` = directory holding this file. Run from project directory; Python 3.8+, stdlib only.

| When | Command | Checks |
|---|---|---|
| Before touching anything | `python <skill>/harness/run.py snapshot` | `BASE`, `PRE_STATUS`, `PRE_HASHES`, scratch exclude, manifest state; refuses to overwrite (`--force` logs the discarded LOCK in `lock_history`; `--rebase-pre` after a human edited during a wait) |
| After Gate 0A pre-lock proof | `python <skill>/harness/run.py lock <acceptance files...>` | `LOCK` digest for Task Card; auto-adds `conftest.py` / runner config |
| Before delivery & after each self-heal round | `python <skill>/harness/run.py check` | `LOCK` (missing = fail unless `--tier3`), `PRE_HASHES`, blast radius, anti-cheat scans, manifest/templates; `--base` must equal snapshot `BASE` |

Exit `0` = pass, `1` = fail, `2` = usage/env error (`--json` for JSON). Done means `run.py check` exits `0`, or every remaining hit is listed one by one with its reason in the Task Card Evidence line; unexplained = not done. **Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk, metric definitions, HITL decisions, regex heuristics. Benchmarks: [BACKTEST.md](./harness/BACKTEST.md). Without the harness, follow [references/manual-fallback.md](./references/manual-fallback.md) and write `"anti-cheat scans not run"` in the report.

## Load routing (read this first)

| Task type | Extra detail to load |
|---|---|
| **Pure code** (features, bugfixes, refactors, perf, API, UI, CLI, scripts) | [references/coding.md](./references/coding.md) |
| **Pure data** (reports, sheets, dashboards, SQL, reconciliation, metric audits) | [references/data.md](./references/data.md) |
| **Mixed** (DAG/ETL/pipelines, export/reconciliation scripts, report generators, SQL builders) | **read both** ([coding.md](./references/coding.md) + [data.md](./references/data.md)) |
| **Tier 3** (pure styling, copy config, throwaway probes) | nothing extra |
| **A self-healing round failed** | [references/self-healing.md](./references/self-healing.md) |

**Org / project conventions (read first):**
- Use a matching `.agents/verification-templates/` entry with `Approved-by != TODO`, tracked and clean before the task, as `[template:name]` without asking (`run.py check` fails if any template changes in-task).
- Load any installed `*-conventions` skill (timezone, table names, architecture, terminology); it overrides generic defaults.
- Keep this file and `references/` generic: no company data, real cases, or internal paths (those belong in project templates).

## When to Use

- Any coding, data, or mixed deliverable about to be called "done": features, bugfixes, refactors, perf, scripts, API/UI, reports, SQL, sheets, dashboards, reconciliations, DAG/ETL
- User asks to "prove it", "reconcile it", or how you know counts/code are right
- Any uncertainty about an edge case, number, or definition from a real run
- **Skip for**: pure formatting, translation, chit-chat, no-code architecture discussion

## Degrees of freedom

- **LOW freedom** (follow exactly, no substitution): harness snapshot/lock/check, Gate 0A proof, Gate 0B edit-revert, LOCK rules, HITL boundary, Tier 1.
- **HIGH freedom** (judgement; state the choice in the Task Card): the Gate 1 independent path, the Gate 2 invariants, the root-cause hypothesis while self-healing.

## Step 1: classify every claim into one of three types

| Type | Examples | Verification & owner |
|---|---|---|
| **Decidable** | Compile/types, exit codes, schema, row counts, sums, `diff = 0`, DB/file/DOM state, zero leaks | **machine verifies 100%**; never push to human eyes |
| **Semi-decidable** | Perf trade-offs, benchmark distributions, metric definitions, causal attribution | machine outputs quantitative evidence; pass pre-set threshold or escalate |
| **Non-decidable** | UI aesthetics, business strategy, priority, breaking-change trade-offs, risk appetite | **human only**; never claim a machine verified it |

Never claim machine verification for a non-decidable claim, nor push a decidable one to human eyes.

## Step 2: set the tier and the start rule

Two independent axes; do not conflate them.

### Axis 1: verification depth (by blast radius)

| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money flow, auth, DB migrations, core algos, external financial/data reports, prod writes | all 4 gates (0A + 0B mandatory) + random/oracle sampling `N >= 200` |
| **Tier 2** | Normal features, bugfixes, internal APIs, routine analysis reports, internal pipelines | gates 0A, 0B (spot `>= 1`; `>= 1`/new or refactored fn or req when 0A used stub/`PASS` baseline), 1, 3 + `>= 1` invariant + domain checklist |
| **Tier 3** | Pure UI styling, copy config, one-off diagnostic probes | build + lint + smoke (`LOCK=N/A` if no 0A file); label probes `"probe, did not pass the delivery gate"` |

#### Path-scoped tiering (one diff, several tiers)

**Default: one task, one tier** (every changed file takes the highest tier reached in the task). Lifted only when `.agents/verification-templates/tier1-scope.md` is git-tracked, `Approved-by != TODO`, and clean vs `HEAD` (staged & unstaged; `run.py snapshot`/`check` compare against `HEAD`, never `BASE`, so dirty trees cannot self-approve, and `check` fails if edited in-task).

With an approved manifest, tier each changed file by its highest rule; per-file rules, the human-owned manifest, and the walk: [references/scoped-tiering.md](./references/scoped-tiering.md).

### Axis 2: start rule (by traceability and reversibility)

| Situation | Action |
|---|---|
| Acceptance traces to external source (`SPEC`, schema, issue, failing test, user's words, approved template) **and** locally reversible | **proceed with zero approvals** |
| Acceptance must be **invented** (new metric/def, ambiguous TZ/dedup/exclusion, conflicting readings) | draft Task Card, **ask all at once**; store the approved card in `.agents/verification-templates/<task-type>.md` with `Approved-by: <human/date>` (`TODO` until approved) and reuse |
| Irreversible / prod / external send | verify locally, then present a dry-run/draft confirmation **before** the write/send |

**Two-layer Goodhart guard**: external-source traceability + Gate 0A falsification + Gate 0B mutation close weak-pre-lock tests and post-lock edits.

## The four scientific gates

### Gate 0: falsifiability and non-invasive lock (0A before impl, 0B after green)

A test that always passes carries zero information: prove first that the verifier can report failure, and lock without smearing git history, touching user work, or tripping hooks.

**Gate 0A (before implementation):**
1. Run `python <skill>/harness/run.py snapshot` (`BASE`, `PRE_STATUS`, `PRE_HASHES`, scratch exclude, manifest). **Never reset, stash-push, revert, or clean pre-existing work.**
2. Write all Gate 0/1/2 acceptance tests or audit scripts/SQL in one pass and prove pre-lock behaviour by task type (detail: [coding.md](./references/coding.md) / [data.md](./references/data.md)):
   - **Bugfix**: repro is red for the target bug reason before impl.
   - **New code feature**: stub imports/types, then red from the acceptance's own assertion (never a collection/import error).
   - **Refactor / performance**: in-place → equivalence/oracle PASS on old code, speed-up acceptance is the Red; structural → pre-edit golden fixture or `old_path → new_path` inside the locked test.
   - **Other shapes**: removal → Red asserts the removal; upgrade → in-place refactor; bugfix + refactor → one row each; flaky → fixed seed or N-run loop.
   - **Data / audit verifier**: injected invalid positive control fails, known-good historical negative control stays at 0 alarms; lock verifier + `--input-snapshot` + `--baseline`, run live.
3. Run `python <skill>/harness/run.py lock <acceptance files & frozen fixtures...>` (raw-byte hash = `git hash-object --no-filters`, no WIP commit; later locks log `old → new`).
4. Never weaken assertions, delete cases, or add skips; if acceptance is weak at 0B, log `"old hash → new hash + reason"`, strengthen, re-lock, and prove the stronger test kills the surviving 0B mutant (0A Red cannot re-run once impl is fixed).

**Gate 0B (after green — mandatory Tier 1; Tier 2 `>= 1` core branch, or `>= 1`/new or refactored fn/req when 0A used stub/`PASS` baseline):**
Run only once impl is green. Record raw-byte `PRE` (`git hash-object --no-filters <impl file>` or SHA-256) → mutate 1 core logic line (`>` → `>=`, invert condition, drop SQL `WHERE` exclusion; for Python set `PYTHONDONTWRITEBYTECODE=1` / `python -B` or clear `__pycache__`, see [references/coding.md](./references/coding.md)) → confirm immediate **FAIL** → **revert by edit/backup only** (**never** `git checkout` / `git restore`), hash `== PRE`, re-run green, verify `LOCK` via `run.py check`.

### Gate 1: orthogonal redundancy

Cross-check logic/numbers via **two independent mechanisms**:
- ✅ Optimised impl vs brute-force oracle, static+dynamic checks, API vs real DB/FS state, two sources/granularities
- ❌ Same test/SQL twice (stability, not correctness); mocking the SUT; copying impl into test; unverified prior output; formal-only checks (`HTTP 200`, non-empty output, 0 exceptions without structure/invariants)
- ⚠️ **Common-source bias**: a shared broken table or buggy helper proves nothing; `>= 1` path must differ in source, granularity, or mechanism.

### Gate 2: invariants and properties

Verify a relation over the whole domain (`∀x ∈ D`), never a single sample: **Algebraic** (`f(f(x)) = f(x)`), **Metamorphic** (`f(shuffle(x)) = f(x)`), **History / refactor** (`f_new(x) = f_old(x)`). Domain detail: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

### Gate 3: hermetic replayability

- Freeze `SEED`, clock + timezone, locked input snapshot (concrete date/hash; `CURRENT_DATE`, `now()`, floating values forbidden).
- **One replay entry point (no worktree pollution)**: prefer a native single command (`pytest tests/test_x.py`, `npm test`, `cargo test`); multi-step wrappers (`sys.exit(1)` on fail) go in `.agents/scratch/` on Tier 2/3 (`run.py snapshot` adds `**/.agents/scratch/` to `.git/info/exclude`, never `.gitignore`, never exclude `.agents/verification-templates/`), and Tier 1 verifiers become tracked repo assets (`tests/verify_<task>.py`) or a report appendix.
- **Cross-platform shell law**: one copy-pasteable command (`exit 0` = PASS); no `&&` (absent in PowerShell 5.1) and no Bash-only `VAR=x cmd`; active `python`/`python3`; quote `@...` args (PowerShell 5.1 splatting); in PowerShell 5.1 set `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` once per session before UTF-8 pipes (not part of the replay command); run for real.

## Task Card (locked at start, pasted into every delivery)

```markdown
Goal: <spec: input / output / scope / concrete dates / TZ / boundaries>
Tier: <1|2|3> | Start: <proceed / approved (template path) / awaiting confirmation before write>
Scope (approved tier1-scope.md only): T1=<paths + why> | T2=<paths> | T3=<paths>
Acceptance (brackets = source: [SPEC#x] [Issue#n] [user's words] [template:name]):
1. [Gate 0A falsification] <Red→Green, baseline, or positive/negative control>
2. [Gate 1 orthogonal] <path A vs path B + pre-set tolerance>
3. [Gate 2 invariant] <idempotence / conservation / metamorphic / state machine / diff=0 / continuity>
4. [Gate 0B mutation] <broken line, test PASS→FAIL, hash == PRE after edit-revert>
5. [Domain check] <coding: regression + diff/status vs BASE/PRE_STATUS | data: 6 traps (both if mixed)>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<dirty count (PRE_HASHES ok)> | LOCK=<digest> <files> (100% ok; N/A pure Tier 3)
Evidence: <`run.py check`: exit 0 or every remaining hit listed with its reason; real stdout, exit code, metrics; [read]/[computed]/[estimated ± error]; N=, seed=>
Replay: <single cross-platform command, 0 interactive args (fixed paths/flags allowed)>
```

## Procedure (autonomous loop with bounded self-healing)

1. `python <skill>/harness/run.py snapshot` → load ref + `*-conventions` → set tier & start rule → write Task Card.
2. Write all Gate 0/1/2 acceptance in one pass → prove 0A pre-lock behaviour → `python <skill>/harness/run.py lock <files>` (`N/A` only on pure Tier 3).
3. Implement → static gate → Gates 1–2 → regression → Gate 0B + Gate 3 replay → `python <skill>/harness/run.py check` exits 0 or lists every remaining hit with its reason in the Task Card Evidence (unexplained = not done).
4. **Bounded self-healing (max 3 rounds)**:
   - On failure (check verifier/env first on implausible all-red runs): falsifiable root-cause hypothesis → edit impl only (never `LOCK`, except a Gate 0A step 4 strengthening with `old → new LOCK`) → re-run all gates.
   - Round scoring (`V_t`, `V*`, `Sig_t`, `seen_sigs`, rules (a)-(d)): [references/self-healing.md](./references/self-healing.md).
   - **Circuit-breakers** (stop with 4-part report: Hypothesis / Experiments + commands / Verbatim Evidence + minimal repro / Root cause & options): (1) `stall >= 2` or rule (b); (2) provably mutually exclusive requirements/limits; (3) fix requires prod write, file deletion, or public API break; (4) round 3 still red.
5. **Three-layer delivery (no trailing question)**: Conclusion (`X` done) → Evidence (Task Card) → one-command replay.

## Where to hand back to a human (HITL boundary)

Ask a human only in these five cases and **ask everything at once**: **Non-decidable** (taste, strategy, priority, business thresholds, breaking-change trade-offs); **No external acceptance source** (new metric/def; save in `.agents/verification-templates/` with `Approved-by`); **Irreversible external effects** (emails, file sharing, webhooks, publish, protected-branch merge); **Destructive / production** (deleting files, live service config edits, prod table writes); **Self-healing circuit-break** (four-part report for human decision). Everything else decidable and locally reversible: verify, execute, and report evidence.
