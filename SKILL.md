---
name: scientific-verification
description: "Use when a coding (feature, bugfix, refactor, performance, script, API/UI) or data deliverable (report, SQL, sheet, dashboard, reconciliation, DAG/ETL) must be proven correct: falsify first and lock acceptance by hash, orthogonal redundancy, invariants, hermetic replay; ship anything machine-decidable without a human in the loop."
version: 3.6.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.6.0

Prove that code, data and reports are correct with falsifiable experiments, mathematical invariants and machine
determinism — instead of "eyeball review" and "should be fine".
Four pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. This file holds the shared rules
and the judgement calls; every machine-decidable check is code in [harness/](./harness/README.md) and is run, not
re-typed. Domain detail is loaded on demand per the table below.

## The harness (run it; do not re-implement it)

`<skill>` is the directory holding this file. Run from the project directory; Python 3.8+, stdlib only.

| When | Command | Records / checks |
|---|---|---|
| Before touching anything | `python <skill>/harness/run.py snapshot` | `BASE`, `PRE_STATUS`, `PRE_HASHES`, scratch exclude, manifest state |
| After Gate 0A pre-lock proof | `python <skill>/harness/run.py lock <acceptance files...>` | `LOCK` digest for the Task Card |
| Before delivery, and after every self-healing round | `python <skill>/harness/run.py check` | `LOCK`, user files intact, blast radius, anti-cheat scans, manifest |

Exit `0` = pass, `1` = a check failed, `2` = usage/environment error. Every hit names its rule and must be fixed or
explained one by one; `--json` gives the machine-readable report. **Not covered** (each report says so): Gate 1 path
independence, Gate 2 invariant choice, the Gate 0B mutation itself, the dependency walk and doubt escalation, metric
definitions, HITL decisions. Measured catch rate and limits: [BACKTEST.md](./harness/BACKTEST.md). Without the
harness, follow [references/manual-fallback.md](./references/manual-fallback.md) and write "anti-cheat scans not
run" in the report.

## Load routing (read this first)

| Task type | Extra detail to load |
|---|---|
| **Pure code**: features, bugfixes, refactors, algorithms/performance, API, UI, CLI, general automation scripts | [references/coding.md](./references/coding.md) |
| **Pure data**: reports, sheets, dashboards, SQL results, reconciliation, metric audits | [references/data.md](./references/data.md) |
| **Mixed**: DAG/ETL/pipeline changes, export/reconciliation scripts, report generators, SQL builders | **read both** ([coding.md](./references/coding.md) + [data.md](./references/data.md)) |
| **Tier 3**: pure styling tweaks, copy config, throwaway probes that are not a formal deliverable | nothing extra |

**Organisation / project-level conventions (read first when present):**

- If the project has `.agents/verification-templates/`, search it before starting for an already-approved template of the
  same task type **whose `Approved-by` field is not `TODO`**. If one exists, use it as the acceptance source
  `[template:name]` and proceed without asking.
- If an organisation-convention skill is installed (names end in `*-conventions` and record the company's timezone,
  table names, architecture and terminology), load it too; its concrete definitions override the generic defaults here.
- This file carries only generic rules. **Never write company data, real cases or internal paths into this file or
  `references/`.** Distilled real cases belong in the project's own template directory.

## When to Use

- Any coding, data or mixed pipeline deliverable you are about to call "done"
- The user asks you to "prove it", "reconcile it", or "how do you know you didn't miscount or mis-code it"
- You are not 100% sure from a real run about an edge case, a number or a definition
- **Don't use for**: pure formatting, translation, chit-chat, architecture discussion that changes no code

## Step 1: classify every claim into one of three types

| Type | Examples | How it is verified, and who decides |
|---|---|---|
| **Decidable** | Compile/type checks, exit codes, schema, row counts, sums, `diff = 0`, DB/file state, DOM structure, zero resource leaks | **machine verifies 100%**; never push it to human eyes |
| **Semi-decidable** | Performance trade-offs, benchmark distributions, choice of metric definition, attribution/causal explanation | machine produces quantitative evidence; pass by a pre-set threshold or escalate for a human call |
| **Non-decidable** | UI aesthetics, business strategy, priority, breaking-change trade-offs, risk appetite | **human only**; never pretend a machine verified it |

The most expensive mistake is **treating a non-decidable claim as decidable** ("I verified the UX / the business
conclusion is correct"), or **pushing a decidable claim back to the human** ("please read these 500 lines for bugs").

## Step 2: set the tier (how deep) and the start rule (whether to ask)

Two independent axes. Do not conflate them.

### Axis 1: verification depth (by blast radius)

| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money flow, auth, DB migrations, core algorithms, external financial/data reports, production writes | all four gates (0A + 0B Mutation Check mandatory) + random/oracle sampling `N >= 200` |
| **Tier 2** | Normal features, bugfixes, internal APIs, routine analysis reports, internal pipelines | gates 0A, 0B (spot-check `>= 1`; `>= 1` per new/refactored function or requirement when 0A used a stub or `PASS` baseline), 1, 3 + at least one core invariant + the domain checklist |
| **Tier 3** | Pure UI styling, copy config, one-off diagnostic probes | build + lint + smoke check (`LOCK=N/A` when no Gate 0A acceptance file exists); probe results must be labelled "probe, did not pass the delivery gate" |

#### Path-scoped tiering (one diff, several tiers)

**Default: one task, one tier.** Every changed file carries the highest tier any file in the task reaches: one
money-path file makes the report file changed beside it Tier 1 too.

A project lifts that default with a human-approved, git-tracked manifest, `.agents/verification-templates/tier1-scope.md` (one path prefix per line, `Approved-by` not `TODO`). A manifest that is missing, untracked, still `TODO`, or modified (staged or unstaged) against `HEAD` leaves the default in force — always check `HEAD` rather than `BASE` so a dirty worktree cannot self-approve or narrow scope. `run.py snapshot`/`check` decide this and list the changed files that sit directly under a manifest prefix (old or new path); `check` fails if the manifest changed during the task.

With an approved manifest, tier each changed file on its own and give it the highest tier that applies:

- **Tier 1** when its old or its new path sits under a manifest prefix; or code under a manifest prefix calls it or
  reads what it writes, directly or through other files; or the file fits the Tier 1 row above by its own nature.
  The manifest only adds Tier 1 scope: an unlisted money path is still Tier 1, and the gap goes in the report.
- **Escalate on doubt**: a file the dependency walk cannot rule out is Tier 1 (dynamic imports, reflection,
  config-driven dispatch, shared tables or queues, generated code, a walk stopped early).
- Every other file takes Tier 2 or Tier 3 from the table above.

The manifest belongs to the human: it stays identical to `HEAD` through every task, and a change to it goes to the human as a proposal. Static checks, the full regression run, the anti-cheat scans, the blast-radius check and `LOCK` (`LOCK=N/A` only when the whole diff is Tier 3) cover the whole diff at every tier. The walk, its evidence and a worked example:
[references/scoped-tiering.md](./references/scoped-tiering.md).

### Axis 2: start rule (by traceability of acceptance and reversibility)

| Situation | What to do |
|---|---|
| Every acceptance criterion **traces to an external source** (`SPEC`, schema, issue, failing test, the user's own words, an approved template) **and** the work is locally reversible | **proceed with zero approvals**; do not ask "shall I do it?" |
| Acceptance criteria must be **invented** (new metric, new definition, ambiguous timezone/dedup/exclusion rules, two mutually exclusive readings of a spec) | draft a Task Card and **ask everything in one go**; after approval store it in `.agents/verification-templates/<task-type>.md` with header `Approved-by: <human/date>` (`TODO` until approved) and reuse it for later tasks without asking again |
| Irreversible / production / external send | do the work and local verification as normal, but produce a dry-run/draft confirmation **before the actual write or send** |

> **Guard against two layers of Goodhart**: if the party being verified writes its own acceptance, it will write
> acceptance that just barely passes. Content-hash locking only closes layer two ("edited it after locking"), not
> layer one ("wrote a weak test, then locked it"). Only **external-source traceability + Gate 0A falsification +
> Gate 0B Mutation Check** closes both layers.

## The four scientific gates

### Gate 0: falsifiability and non-invasive acceptance lock (0A locks before implementation, 0B mutates after green)

A test that always passes carries zero information. The verifier must first prove it can report failure, and the lock
must not **smear git history, delete the user's uncommitted work, or trip pre-commit hooks**:

- **Gate 0A (before implementation: write all acceptance, prove pre-lock behaviour, lock)**:
  1. **Worktree baseline snapshot**: `run.py snapshot`. It records `PRE_STATUS`, hashes every pre-existing untracked file into `PRE_HASHES` (`git stash create` never snapshots them), and sets `BASE` to `HEAD` (clean or untracked-only), a `git stash create` snapshot (dirty tracked files), or `N/A` (unborn `HEAD`, unstashable index, no git — then every dirty file is hashed). **Never reset, stash-push, revert, or clean anything that existed before you started.**
  2. **Write every acceptance file at once**: write Gate 0 (reproduction, controls), Gate 1 (oracle, cross-layer state,
     two-path queries) and Gate 2 (invariants, boundary matrix) tests or audit scripts/SQL in one pass, then verify
     pre-lock behaviour by task type:
     - **Bugfix**: the reproduction test must run `exit != 0` **before** touching the implementation, failing for the
       target bug reason (not syntax, import or missing-package errors; if the fix introduces a brand-new symbol, parameter or exception imported by the test, add only that minimal stub signature first so the failure is semantic Red rather than `ImportError`).
     - **New code feature**: add minimal target stubs/signatures so imports and types resolve, then run once to confirm
       clean collection and semantic Red (`AssertionError` / `NotImplementedError`); because a `NotImplementedError` stub passes zero bits of assertion strength, sensitivity must be proven at 0B across **`>= 1` core line per new function or acceptance requirement** (even on Tier 2).
     - **Refactor / performance**: for **in-place** refactors (unchanged import path and signature), run equivalence / oracle tests against the existing code before editing; they must **PASS** to establish a valid baseline (sensitivity is proven at 0B across `>= 1` mutation per refactored function). For **structural** refactors (moving modules, renaming symbols, changing signatures without compatibility re-exports), either freeze a golden output fixture from the old code into `LOCK` before editing, or resolve `old_path → new_path` dynamically via `importlib` inside the locked test so `LOCK` stays 100% untouched after the move.
     - **Data / audit verifier**: feeding at least one knowingly invalid sample (**positive control**) must fail; feeding
       a known-good historical sample (**negative control**) must raise zero false alarms. Lock the audit verifier, frozen **input** fixture, and pre-change **historical baseline** in `LOCK` — execute the query/DAG under test live rather than reading a static post-change output file.
  3. **Non-invasive content fingerprint lock (no WIP commit)**: `run.py lock <acceptance files and frozen fixtures...>`
     hashes raw bytes (identical to `git hash-object --no-filters`, so `LF`/`CRLF` changes are never hidden, with or
     without git) and prints the `LOCK` digest for the Task Card. Locking more files later is recorded as
     `old digest → new digest`.
  4. During implementation and debugging, **never** weaken an assertion, delete a case, or add a skip. If an acceptance
     file itself turns out to be wrong (or too weak at 0B), state `"old hash → new hash + reason"` in the delivery
     report, re-run 0A, and re-lock.

- **Gate 0B (after everything is green: mutation sensitivity — mandatory on Tier 1; on Tier 2 `>= 1` core branch, or `>= 1` per new/refactored function or requirement when 0A used a stub or PASS baseline)**:
  1. Run only once the implementation is complete and every test passes for real (mutating a Red state proves nothing).
  2. Before breaking anything, record `PRE` with `git hash-object --no-filters <impl file>` (or SHA-256) so raw bytes — including `LF`/`CRLF` line endings under `core.autocrlf` — are locked.
  3. Temporarily break one line of core logic (`>` → `>=`, invert a condition, delete a SQL `WHERE` exclusion); confirm
     the tests turn **FAIL (Red)** immediately. For Python, run all test cycles from the start with `PYTHONDONTWRITEBYTECODE=1` / `python -B` (or delete `__pycache__` before mutating and reverting), because Python's 32-bit integer-second `mtime` + byte-length `.pyc` header will silently load stale bytecode on sub-second same-length mutations (`>` → `<`, `+` → `-`).
  4. **Mandatory revert verification (never `git checkout` / `git restore`)**: undo that exact 1-line edit via editor or
     backup (**never** run `git checkout` or `git restore`, which wipes uncommitted implementation and pre-existing user
     edits), re-hash with `--no-filters` and require `== PRE` (stop and fix otherwise), re-run to confirm green, and re-verify `LOCK` **100%** (`run.py check`).

### Gate 1: orthogonal redundancy

The same logic or number must be cross-checked by **two independent mechanisms**:

- ✅ A complex optimised implementation vs a minimal brute-force oracle; static typing/contract checks + dynamic runs;
  API responses vs the real DB/filesystem state; two queries from different sources or at different granularity
- ❌ Running the same test/SQL twice (proves stability, not correctness)
- ❌ Copying implementation logic into the test as the expected value; using your own unverified previous output as a baseline
- ⚠️ **Common-source bias**: if both paths read the same already-broken intermediate table, or share the same buggy
  helper, agreement proves nothing. At least one path must be truly independent in source, granularity or mechanism.

### Gate 2: invariants and properties

Single samples are easy to hit by luck or to hardcode; verify relations that hold for the whole input domain `∀x ∈ D`:

- **Algebraic**: idempotence `f(f(x)) = f(x)`, reversibility `decode(encode(x)) = x`, conservation (total = sum of
  parts; resource leak `Δ = 0`)
- **Metamorphic (use whenever there is no reference answer)**: shuffling unordered input leaves the result unchanged
  `f(shuffle(x)) = f(x)`; tightening a filter monotonically shrinks the result `|f(S, P∧Q)| <= |f(S, P)|`
- **History / refactor invariance**: with inputs frozen, `f_new(x) = f_old(x)`; historical partitions or unrelated
  modules outside the target scope `diff = 0`

Domain detail: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

### Gate 3: hermetic replayability

- **Freeze environment and inputs**: fixed `SEED`, mocked system clock + timezone, locked input snapshot (concrete date
  or file hash); `CURRENT_DATE`, `now()` and other floating values are forbidden.
- **One replay entry point (never pollute the repo worktree)**:
  - **Prefer native single commands**: e.g. `pytest tests/test_x.py`, `npm test`, `cargo test` with fixed seed/config.
  - **Multi-step wrapper**: chain steps in one cross-platform script (`sys.exit(1)` on any failure):
    - **Tier 2/3**: throwaway scripts and temp snapshots go in `.agents/scratch/`, never in repo `scripts/`.
    - **Tier 1**: promote the verifier to a tracked repo asset (e.g. `tests/verify_<task>.py`) or paste it into the
      PR description / report appendix.
  - **Scratch setup**: `run.py snapshot` adds `**/.agents/scratch/` to `.git/info/exclude` (never the repo's `.gitignore`) and reports whether `git check-ignore` confirms it. Do **not** exclude `.agents/verification-templates/` (approved templates belong in git).
- **Cross-platform shell law**: ship **one** copy-pasteable replay command (`exit 0` = PASS). Never chain with `&&`/`;` (PowerShell 5.1 lacks `&&`; `;` ignores errors) or Bash-only `VAR=x cmd`. Invoke the active environment's Python binary (`python` on Windows/venv, `python3` on stock macOS/Linux without `python`), quote arguments starting with `@` (so PowerShell 5.1 never triggers splatting), and set `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` before piping or capturing UTF-8 stdout in PowerShell 5.1 (`cp950`). Run it for real in the active shell.

## Task Card (locked at start, pasted into every delivery)

```markdown
Goal: <one machine-readable spec: input / output / scope / concrete dates / timezone / boundary conditions>
Tier: <1|2|3> | Start: <proceed / approved (template path) / awaiting confirmation before write>
Scope (only with an approved tier1-scope.md): T1=<paths + why each> | T2=<paths> | T3=<paths>
Acceptance (each with its source [SPEC#x] [Issue#n] [user's words] [template:name]):
1. [Gate 0A falsification] <Red→Green record, baseline, or positive/negative control>
2. [Gate 1 orthogonal] <path A vs path B + pre-set tolerance>
3. [Gate 2 invariant] <idempotence / conservation / metamorphic / state machine / diff=0 / continuity>
4. [Gate 0B mutation] <which line was broken, test flipped PASS→FAIL, hash == PRE after edit-revert>
5. [Domain check] <coding: regression + git diff/status vs BASE/PRE_STATUS | data: 6 traps (list both for mixed work)>
Lock: BASE=<commit|stash hash|N/A> | PRE_STATUS=<dirty file count (PRE_HASHES verified)> | LOCK=<digest from run.py lock> <files> (re-verified 100%; N/A on pure Tier 3)
Evidence: <`run.py check` verdict line + every hit explained; real stdout excerpt, exit code, key metrics; tag numbers [read]/[computed]/[estimated ± error]; sampling as N=, seed=>
Replay: <single zero-argument cross-platform command>
```

Examples & skeletons: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

## Procedure (autonomous loop with bounded self-healing)

1. **Worktree snapshot, route and card**: `run.py snapshot` → load matching reference + any `*-conventions` skill → set tier (manifest state from the snapshot) & start rule → write Task Card.
2. **Pass Gate 0A and lock**: write every Gate 0/1/2 acceptance test or audit file in one pass → prove 0A pre-lock behaviour for real → `run.py lock <files>` (`N/A` only on pure Tier 3).
3. **Implement, pass Gates 1–3, regression, Gate 0B and scans**: implement → static gate → Gates 1–2 → existing regression → Gate 0B (`PRE` → break → confirm FAIL → edit-revert `== PRE` → re-run green) + Gate 3 replay → `run.py check` (LOCK, `PRE_HASHES`, blast radius, anti-cheat scans, manifest) exits 0 or every hit is explained.
4. **Bounded self-healing (max 3 rounds, high-water progress-vector circuit-breaker)**:
   - On failure: analyse error → falsifiable root-cause hypothesis → edit implementation only (never `LOCK`, unless a Gate 0B mutant survives on non-dead code and triggers transparent `old LOCK → new LOCK` test strengthening) → **re-run every gate in full**.
   - Track lexicographic progress vector `V_t = (stage S_t, −failures E_t)` across `S_t` (`1 = static/compile` → `2 = gate 0/unit` → `3 = oracle/invariant` → `4 = existing regression` → `5 = Gate 0B / replay / anti-cheat & blast radius`) against high-water mark `V* = (S*, −E*) = max_{0 <= k < t} (S_k, −E_k)` and single-failure signature set `seen_sigs` at `(S*, 1)`. `Sig_t = (target check/file, error type, digest)` anchors on the immutable acceptance file at `S ∈ {2, 3}` and on the failing rule, regression test, or surviving mutant/scan at `S ∈ {1, 4, 5}`.
   - Only strictly beating `V*` (`S_t > S*`, or `S_t == S*` with `E_t < E*`) updates `V*` and resets `stall = 0` (when `S_t == S*` and `E_t == E* == 1`, an unseen `Sig_t ∉ seen_sigs` also records `Sig_t` and resets `stall = 0`). Every other round — **including any stage drop `S_t < S*`** (blocking `S=3, E=5 → S=1, E=1 → S=3, E=10` build-break reset loops) or failing to reduce `E_t` below `E*` at `S*` — increments `stall += 1`.
   - **Three circuit-breakers** (any one stops immediately with a four-part report: Hypothesis / Experiments + commands / Verbatim Evidence + minimal repro / Root cause & options):
     1. **High-water stall or oscillation**: `stall >= 2` (2 consecutive rounds failing to beat `V* = (S*, −E*)` without a new unseen `Sig_t` at `S*, E*=1`); or `Sig_t` revisits any previously seen signature at `S*` (immediate repeat or `Sig_A ↔ Sig_B` ping-pong)
     2. **Logical incompatibility**: two requirements or system limits are provably mutually exclusive
     3. **Out-of-bounds risk**: fix requires a production write, deleting files, or a public API breaking change
5. **Three-layer delivery (no trailing question)**: **Conclusion (X is done) → Evidence (Task Card) → one-command replay**.

## Where to hand back to a human (HITL boundary)

Ask a human only in these five cases, and **ask everything at once**:

1. **Non-decidable decisions**: taste, business strategy, priority, business thresholds, breaking-change trade-offs
2. **No external source for acceptance**: new metric/definition (save in `.agents/verification-templates/` with `Approved-by`)
3. **Irreversible external effects**: emails/messages, file sharing, webhooks, package publish, protected-branch merge
4. **Destructive / production**: deleting files, live service config edits, production table writes
5. **Self-healing circuit-break**: hand over the four-part report for a human decision

Everything else decidable and locally reversible: verify it yourself, execute, and report the evidence.

## Common pitfalls

- **Two-layer Goodhart**: weak pre-lock tests (blocked by source traceability + 0B mutation) vs post-lock assertion edits (blocked by `LOCK`).
- **Wrong-time mutation or botched revert**: mutating while Red carries 0 bits; forgetting to revert ships broken code; reverting via `git checkout` wipes uncommitted work and user edits. Mutate after green, revert by edit, verify `== PRE` (with `--no-filters` and clean Python `__pycache__`).
- **Broken verifier**: on implausible all-red runs, suspect verifier/environment false positives before editing code.
- **Formal ≠ semantic gate**: HTTP 200, non-empty output, or zero exceptions prove nothing; verify structure and invariants.
- **Always-true mocks & circular proof**: never mock the SUT, run the same query twice, or copy implementation into tests.
- **Wrong goal / overclaimed sampling**: state the goal in one precise sentence; always report `N=` and `seed=`.
- **Scalar stall counter**: scalar `E_t` misfires on `E_t ≡ 1` and cross-stage resets; use `V* = (S*, −E*)` across `S = 1..5`.
- **Self-assigned scope**: an agent that draws its own Tier 1 boundary draws a narrow one. The boundary is the `HEAD`-verified approved manifest plus everything Tier 1 code depends on, and doubt escalates.
- **Wounding a dirty repo or polluting replay**: never run `git checkout --`/`git clean` on user files (`check` fails on a touched `PRE_HASHES` file, but cannot undo it), leave stray temp scripts in the worktree, or leave Tier 1 verifiers only in scratch.
- **Treating a green `check` as done**: it proves the decidable half only. Its `not_covered` list is the half you still owe.

## Verification (proof this skill is working)

- Every formal delivery includes a complete Task Card with traced sources, `BASE` / `PRE_STATUS` / `LOCK` (`LOCK=N/A` only on pure Tier 3 deliveries with no acceptance test file), and the `run.py check` verdict with every hit explained
- A scoped delivery lists every changed file's tier with the search that placed it
- Gate 0A (pre-lock check) and Gate 0B (post-green PASS→FAIL mutation + `hash == PRE` edit-revert) both have real evidence; numbers carry `[read]`/`[computed]`/`[estimated ± error]`
- At least one check is an orthogonal two-path verification without common-source bias
- Self-healing stays `<= 3` rounds via high-water `V* = (S*, −E*)`, and delivery follows conclusion → evidence → command with no trailing question
