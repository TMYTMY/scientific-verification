---
name: scientific-verification
description: "Use when a coding (feature, bugfix, refactor, performance, script, API/UI) or data deliverable (report, SQL, sheet, dashboard, reconciliation, DAG/ETL) must be proven correct: falsify first and lock acceptance by hash, orthogonal redundancy, invariants, hermetic replay; ship anything machine-decidable without a human in the loop."
version: 3.5.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.5.0

Prove that code, data and reports are correct with falsifiable experiments, mathematical invariants and machine
determinism — instead of "eyeball review" and "should be fine".
Four pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. This file holds the shared rules;
domain detail is loaded on demand per the table below.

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
| **Tier 2** | Normal features, bugfixes, internal APIs, routine analysis reports, internal pipelines | gates 0A, 0B (spot-check `>= 1` core branch), 1, 3 + at least one core invariant + the domain checklist |
| **Tier 3** | Pure UI styling, copy config, one-off diagnostic probes | build + lint + smoke check; probe results must be labelled "probe, did not pass the delivery gate" |

#### Path-scoped tiering (one diff, several tiers)

**Default: one task, one tier.** Every changed file carries the highest tier any file in the task reaches: one
money-path file makes the report file changed beside it Tier 1 too.

A project lifts that default with a human-approved manifest, `.agents/verification-templates/tier1-scope.md` (one
path prefix per line, `Approved-by` not `TODO`). A manifest that is missing, untracked, still `TODO`, or changed
against `BASE` leaves the default in force.

With an approved manifest, tier each changed file on its own and give it the highest tier that applies:

- **Tier 1** when its old or its new path sits under a manifest prefix; or code under a manifest prefix calls it or
  reads what it writes, directly or through other files; or the file fits the Tier 1 row above by its own nature.
  The manifest only adds Tier 1 scope: an unlisted money path is still Tier 1, and the gap goes in the report.
- **Escalate on doubt**: a file the dependency walk cannot rule out is Tier 1 (dynamic imports, reflection,
  config-driven dispatch, shared tables or queues, generated code, a walk stopped early).
- Every other file takes Tier 2 or Tier 3 from the table above.

The manifest belongs to the human: it stays identical to `BASE` through every task, and a change to it goes to the
human as a proposal. Static checks, the full regression run, the anti-cheat scans, the blast-radius check and `LOCK`
cover the whole diff at every tier. The walk, its evidence and a worked example:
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
  1. **Worktree baseline snapshot**: record `PRE_STATUS` (`git status --porcelain -uall`, so untracked subdirectories
     are expanded). If clean, set `BASE` to `git rev-parse --short HEAD`; if dirty, take a side-effect-free snapshot
     with `git stash create` and use that hash as `BASE` (when only untracked files exist and there are no tracked
     changes, `git stash create` returns an empty string — fall back to `HEAD`). **Never revert or clean anything that
     existed before you started** (`BASE=N/A` outside git).
  2. **Write every acceptance file at once**: write Gate 0 (reproduction, controls), Gate 1 (oracle, cross-layer state,
     two-path queries) and Gate 2 (invariants, boundary matrix) tests or audit scripts/SQL in one pass, then verify
     pre-lock behaviour by task type:
     - **Bugfix**: the reproduction test must run `exit != 0` **before** touching the implementation, failing for the
       target bug reason (not syntax, import or missing-package errors).
     - **New code feature**: add minimal target stubs/signatures so imports and types resolve, then run once to confirm
       clean collection and semantic Red (`AssertionError` / `NotImplementedError`); sensitivity is proven at 0B.
     - **Refactor / performance**: run equivalence / oracle tests against the existing code before editing; they must
       **PASS** to establish a valid baseline (sensitivity is proven at 0B).
     - **Data / audit verifier**: feeding at least one knowingly invalid sample (**positive control**) must fail; feeding
       a known-good historical sample (**negative control**) must raise zero false alarms.
  3. **Non-invasive content fingerprint lock (no WIP commit)**: hash every acceptance file and the baseline snapshot and
     record them as the Task Card's `LOCK`:
     - With git: `git hash-object <acceptance file...>`
     - Without git: `python -c "import hashlib,sys;[print(hashlib.sha256(open(f,'rb').read()).hexdigest()[:16],f) for f in sys.argv[1:]]" <acceptance file...>`
  4. During implementation and debugging, **never** weaken an assertion, delete a case, or add a skip. If an acceptance
     file itself turns out to be wrong (or too weak at 0B), state `"old hash → new hash + reason"` in the delivery
     report, re-run 0A, and re-lock.

- **Gate 0B (after everything is green: mutation sensitivity — mandatory on Tier 1, `>= 1` spot on Tier 2)**:
  1. Run only once the implementation is complete and every test passes for real (mutating a Red state proves nothing).
  2. Before breaking anything, record `PRE` with `git hash-object <impl file>` (or SHA-256).
  3. Temporarily break one line of core logic (`>` → `>=`, invert a condition, delete a SQL `WHERE` exclusion); confirm
     the tests turn **FAIL (Red)** immediately.
  4. **Mandatory revert verification (never `git checkout` / `git restore`)**: undo that exact 1-line edit via editor or
     backup (**never** run `git checkout` or `git restore`, which wipes uncommitted implementation and pre-existing user
     edits), re-hash and require `== PRE` (stop and fix otherwise), re-run to confirm green, and re-verify `LOCK` **100%**.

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
  - **Scratch one-time setup (do not edit repo `.gitignore`)**: add `.agents/scratch/` to `.git/info/exclude` (pins
    `encoding='utf-8'` so Windows `cp950` hosts never raise `UnicodeDecodeError`):
    ```bash
    python -c "import subprocess,pathlib;p=pathlib.Path(subprocess.check_output(['git','rev-parse','--git-path','info/exclude'],text=True,encoding='utf-8').strip());t=p.read_text(encoding='utf-8',errors='replace') if p.exists() else '';p.parent.mkdir(parents=True,exist_ok=True);'.agents/scratch/' in t.splitlines() or p.write_text(t+('' if t.endswith('\n') or not t else '\n')+'.agents/scratch/\n',encoding='utf-8')"
    ```
    Verify `git check-ignore -q .agents/scratch/x` exits 0. Do **not** exclude `.agents/verification-templates/`
    (approved templates belong in git). Skip outside git.
- **Cross-platform shell law**: ship **one** copy-pasteable replay command (`exit 0` = PASS). Never chain with `&&`/`;`
  (PowerShell 5.1 lacks `&&`; `;` ignores errors) or Bash-only `VAR=x cmd`. Run it for real in the active shell.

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
Lock: BASE=<commit|stash hash|N/A> | PRE_STATUS=<dirty file count> | LOCK=<hash> <acceptance file> (re-verified 100%)
Evidence: <real stdout excerpt, exit code, key metrics; tag numbers [read]/[computed]/[estimated ± error]; sampling as N=, seed=>
Replay: <single zero-argument cross-platform command>
```

Examples & skeletons: [references/coding.md](./references/coding.md) and [references/data.md](./references/data.md).

## Procedure (autonomous loop with bounded self-healing)

1. **Route, card and worktree snapshot**: load matching reference + any `*-conventions` skill → set tier (per file
   when a `tier1-scope.md` manifest is approved) & start rule →
   record `PRE_STATUS` (`git status --porcelain -uall`) and `BASE` (`git stash create` when dirty), confirm
   `.agents/scratch/` is excluded → write Task Card.
2. **Pass Gate 0A and lock**: write every Gate 0/1/2 acceptance test or audit file in one pass → prove 0A pre-lock
   behaviour for real → record `LOCK`.
3. **Implement, pass Gates 1–3 and Gate 0B**: implement → pass Gates 1–3 + domain checklist → run Gate 0B (`PRE` →
   break → confirm FAIL → edit-revert `== PRE` → re-run green) → re-verify `LOCK` 100%.
4. **Bounded self-healing (max 3 rounds, progress-vector circuit-breaker)**:
   - On failure: analyse error → falsifiable root-cause hypothesis → edit implementation only (never `LOCK`, unless a
     Gate 0B mutant survives on non-dead code and triggers transparent `old LOCK → new LOCK` test strengthening) →
     **re-run every gate in full**.
   - Track lexicographic progress vector `V_t = (stage S_t, −failures E_t, fingerprint Sig_t)` across `S_t`
     (`1 = static/compile` → `2 = gate 0/unit` → `3 = oracle/invariant` → `4 = regression`) against high-water stage
     `S* = max_{k < t} S_k`: only `S_t > S*` unlocks a stage and resets the stall counter, while `S_t < S*` counts
     against stagnation (blocking `S=3 → S=1 → S=3` build-break reset loops). At `E_t = 1`, anchor
     `Sig_t = (locked test/step, error type, assertion digest)` on the immutable acceptance file.
   - **Three circuit-breakers** (any one stops immediately with a four-part report: Hypothesis / Experiments + commands /
     Verbatim Evidence + minimal repro / Root cause & options):
     1. **Same-stage stall or oscillation**: without beating `S*`, `E_t >= E_{t-1}` for 2 consecutive rounds (`E_t > 1`);
        or `E_t = 1` stalls on the same `Sig_t` for 2 rounds; or `Sig_A ↔ Sig_B` ping-pongs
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
- **Wrong-time mutation or botched revert**: mutating while Red carries 0 bits; forgetting to revert ships broken code;
  reverting via `git checkout` wipes uncommitted work and user edits. Mutate after green, revert by edit, verify `== PRE`.
- **Broken verifier**: on implausible all-red runs, suspect verifier/environment false positives before editing code.
- **Formal ≠ semantic gate**: HTTP 200, non-empty output, or zero exceptions prove nothing; verify structure and invariants.
- **Always-true mocks & circular proof**: never mock the SUT, run the same query twice, or copy implementation into tests.
- **Wrong goal / overclaimed sampling**: state the goal in one precise sentence; always report `N=` and `seed=`.
- **Scalar stall counter**: scalar `E_t` misfires on `E_t ≡ 1` and stage unlocks; use `V_t` with high-water `S*`.
- **Self-assigned scope**: an agent that draws its own Tier 1 boundary draws a narrow one. The boundary is the approved
  manifest plus everything Tier 1 code depends on, and doubt escalates.
- **Wounding a dirty repo or polluting replay**: never run `git checkout --`/`git clean` on `PRE_STATUS` user files, leave
  stray temp scripts in the worktree, or leave Tier 1 verifiers only in scratch.

## Verification (proof this skill is working)

- Every formal delivery includes a complete Task Card with traced sources and `BASE` / `PRE_STATUS` / `LOCK`
- A scoped delivery lists every changed file's tier with the search that placed it, and the manifest equals `BASE`
- Gate 0A (pre-lock check) and Gate 0B (post-green PASS→FAIL mutation + `hash == PRE` edit-revert) both have real
  evidence, and `LOCK` matches 100% before and after (or re-lock reason is stated)
- Pre-existing `PRE_STATUS` user files are intact, zero verification junk remains, and numbers carry `[read]`/`[computed]`/`[estimated ± error]`
- At least one check is an orthogonal two-path verification without common-source bias
- Self-healing stays `<= 3` rounds via high-water progress vector, and delivery follows conclusion → evidence → command with no trailing question
