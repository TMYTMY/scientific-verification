---
name: scientific-verification
description: "Use when a Coding（feature, bugfix, refactor, performance, script, API/UI）or data deliverable（report, SQL, sheet, dashboard, reconciliation, DAG/ETL）must be proven correct: falsify first and lock acceptance by hash, orthogonal redundancy, invariants, hermetic replay; ship anything machine-decidable without a human in the loop."
version: 3.4.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.4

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
  same task type **whose approver field is not `TODO`**. If one exists, use it as the acceptance source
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
| **Tier 1** | Money flow, auth, DB migrations, core algorithms, external financial/data reports, production writes | all four gates + Mutation Check mandatory + random/oracle sampling `N >= 200` |
| **Tier 2** | Normal features, bugfixes, internal APIs, routine analysis reports, internal pipelines | gates 0, 1, 3 + at least one core invariant + the domain checklist |
| **Tier 3** | Pure UI styling, copy config, one-off diagnostic probes | build + lint + smoke check; probe results must be labelled "probe, did not pass the delivery gate" |

### Axis 2: start rule (by traceability of acceptance and reversibility)

| Situation | What to do |
|---|---|
| Every acceptance criterion **traces to an external source** (`SPEC`, schema, issue, failing test, the user's own words, an approved template) **and** the work is locally reversible | **proceed with zero approvals**; do not ask "shall I do it?" |
| Acceptance criteria must be **invented** (new metric, new definition, ambiguous timezone/dedup/exclusion rules, two mutually exclusive readings of a spec) | draft a Task Card and **ask everything in one go**; after approval store it in the **current project workspace** at `.agents/verification-templates/<task-type>.md` and reuse it for later tasks of that type without asking again |
| Irreversible / production / external send | do the work and local verification as normal, but produce a dry-run/draft confirmation **before the actual write or send** |

> **Guard against two layers of Goodhart**: if the party being verified writes its own acceptance, it will write
> acceptance that just barely passes. Content-hash locking only closes layer two ("edited it after locking"), not
> layer one ("wrote a weak test, then locked it"). Only **external-source traceability + positive/negative controls +
> Mutation Check** closes both layers.

## The four scientific gates

### Gate 0: falsifiability and non-invasive acceptance lock (0A locks before implementation, 0B mutates after green)

A test that always passes carries zero information. The verifier must first prove it can report failure, and the lock
must not **smear git history, delete the user's uncommitted work, or trip pre-commit hooks**:

- **Gate 0A (before implementation: write all acceptance, prove it fails, lock)**:
  1. **Worktree baseline snapshot**: record `PRE_STATUS` (`git status --porcelain`). If the worktree is clean, set
     `BASE` to `git rev-parse --short HEAD`; if it already holds uncommitted changes, take a side-effect-free snapshot
     with `git stash create` and use that hash as `BASE` (fall back to `HEAD` when it returns an empty string).
     **Never revert or clean anything that existed before you started** (`BASE=N/A` outside git).
  2. **Write every acceptance file at once**: the tests or audit scripts/SQL needed by Gate 0 (reproduction,
     positive/negative controls), Gate 1 (oracle, cross-layer state, two-path queries) and Gate 2 (invariants, boundary
     matrix), all in one pass:
     - **Bugfix**: the reproduction test must run `exit != 0` **before** touching the implementation, and the failure
       reason must match the target bug (not a syntax error or a missing package).
     - **New feature / data**: feeding at least one knowingly invalid sample (positive control) must fail; feeding a
       known-good sample (negative control) must raise zero false alarms.
  3. **Non-invasive content fingerprint lock (no WIP commit)**: hash every acceptance file and the baseline snapshot and
     record them as the Task Card's `LOCK`:
     - With git: `git hash-object <acceptance file...>`
     - Without git: `python -c "import hashlib,sys;[print(hashlib.sha256(open(f,'rb').read()).hexdigest()[:16],f) for f in sys.argv[1:]]" <acceptance file...>`
  4. During implementation and debugging, **never** weaken an assertion, delete a case, or add a skip. If the acceptance
     file itself turns out to be wrong, the delivery report must state "old hash → new hash + reason", re-run the
     controls, and re-lock through 0A.

- **Gate 0B (after everything is green: mutation sensitivity — mandatory on Tier 1, at least one spot on Tier 2)**:
  1. Run it only once the implementation is complete and every test passes for real (mutating a half-finished Red state
     proves nothing).
  2. Before breaking anything, record `PRE` with `git hash-object <impl file>` (or SHA-256).
  3. Temporarily break one line of core logic (`>` → `>=`, invert a condition, delete a SQL `WHERE` exclusion); confirm
     the tests turn **FAIL (Red)** immediately.
  4. **Mandatory revert verification**: restore the file, re-run the hash and require `== PRE` (stop and fix otherwise —
     never ship with a mutation still in place), re-run to confirm the suite is green again, and finally re-verify the
     acceptance fingerprints match the opening `LOCK` **100%**.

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

- **Freeze environment and inputs**: fixed random `SEED`, injected/mocked system clock including timezone, locked input
  snapshot (with concrete date or file hash); `CURRENT_DATE`, `now()` and other floating values are forbidden.
- **One replay entry point (never pollute the repo worktree)**:
  - **Prefer the project's own single command**: if an existing command already covers the acceptance
    (`pytest tests/test_x.py`, `npm test`, `cargo test`), use it and put `seed` and fixed parameters into the test file
    or existing config such as `conftest.py`.
  - **Multi-step wrapper**: if several steps must be chained (tests + types + benchmark, or a two-path reconciliation),
    wrap them in one cross-platform entry script (e.g. Python, `sys.exit(1)` on any non-zero step). Placement by tier:
    - **Tier 2/3**: throwaway verification scripts and temporary snapshots go in `.agents/scratch/`; never drop them into
      the repo's `scripts/` and dirty `git status`.
    - **Tier 1**: the verification script may not live only in scratch (a new machine or a cleanup loses it). Promote it
      to a real repo asset (e.g. `tests/verify_<task>.py`, intentionally listed in `git status`), or paste the complete
      script into the PR description / delivery report appendix.
  - **Scratch one-time setup (do not edit the repo `.gitignore`)**: before first use, add `.agents/scratch/` to the
    machine-local `.git/info/exclude`, otherwise `git status --short` reports `?? .agents/scratch/...` itself and the
    blast-radius check never passes:
    ```bash
    python -c "import subprocess,pathlib;p=pathlib.Path(subprocess.check_output(['git','rev-parse','--git-path','info/exclude'],text=True,encoding='utf-8').strip());t=p.read_text(encoding='utf-8',errors='replace') if p.exists() else '';p.parent.mkdir(parents=True,exist_ok=True);'.agents/scratch/' in t.splitlines() or p.write_text(t+('' if t.endswith('\n') or not t else '\n')+'.agents/scratch/\n',encoding='utf-8')"
    ```
    Verify: `git check-ignore -q .agents/scratch/x` must exit 0. Note: do **not** exclude
    `.agents/verification-templates/` — approved templates must be committed for the long run. Skip this step outside git.
    The command pins `encoding='utf-8'`; without it, a Traditional-Chinese Windows host (`cp950`) raises
    `UnicodeDecodeError` on any character outside Big5.
- **Cross-platform shell law**: delivery must include **one** copy-pasteable replay command, with `exit 0` as the only
  PASS signal. Never chain with `&&`/`;` on the command line (Windows PowerShell 5.1 has no `&&`, and `;` runs the next
  step after an error), and never use Bash-only prefixes like `VAR=x cmd`. The command must be run for real in the shell
  that will actually run it.

## Task Card (locked at start, pasted into every delivery)

```markdown
Goal: <one machine-readable spec: input / output / scope / concrete dates / timezone / boundary conditions>
Tier: <1|2|3> | Start: <proceed / approved (template path) / awaiting confirmation before write>
Acceptance (each with its source [SPEC#x] [Issue#n] [user's words] [template:name]):
1. [Gate 0A falsification] <Red→Green record, or positive/negative control>
2. [Gate 1 orthogonal] <path A vs path B + pre-set tolerance>
3. [Gate 2 invariant] <idempotence / conservation / metamorphic / state machine / diff=0 / continuity>
4. [Gate 0B mutation] <which line was broken, test flipped PASS→FAIL, hash == PRE after revert>
5. [Domain check] <coding: regression suite + git diff/status | data: granularity / NULL / timezone / partitions (list both for mixed work)>
Lock: BASE=<commit|stash hash|N/A> | PRE_STATUS=<dirty file count> | LOCK=<hash> <acceptance file> (re-verified 100% at delivery)
Evidence: <real stdout excerpt, exit code, key metrics; tag numbers [read]/[computed]/[estimated ± error]; sampling as N=, seed=>
Replay: <single zero-argument cross-platform command>
```

Acceptance "good vs bad" examples: coding in [references/coding.md](./references/coding.md); data and mixed-task
skeletons in [references/data.md](./references/data.md).

## Procedure (autonomous loop with bounded self-healing)

1. **Route, card and worktree snapshot**: classify the task (load the matching reference and any `*-conventions` skill) →
   set the tier → proceed or ask everything at once per the start rule → record `PRE_STATUS` and `BASE` (`git stash
   create` when the worktree is dirty), confirm `.agents/scratch/` is excluded → write the Task Card.
2. **Pass Gate 0A and lock**: write every Gate 0/1/2 acceptance test or audit file in one pass → run the Red or the
   controls for real → record the `LOCK` fingerprint.
3. **Implement, pass Gates 1–3 and Gate 0B**: finish the implementation → run Gates 1–3 + the domain checklist to green →
   run the Gate 0B mutation check (record `PRE` → break → confirm FAIL → revert → require `== PRE` → re-run green) →
   re-verify the `LOCK` fingerprint is unchanged.
4. **Bounded self-healing (max 3 rounds, progress vector so it stops crying wolf)**:
   - On any gate failure — "analyse the error → form a falsifiable root-cause hypothesis → change the implementation only
     (never touch a locked acceptance file) → **re-run every gate in full**" (so fixing A cannot break B).
   - Measure convergence with the lexicographic progress vector `V_t = (stage S_t, −failures E_t, fingerprint Sig_t)`,
     where `S_t`: `1 = static/compile` → `2 = gate 0/unit` → `3 = oracle/invariant` → `4 = regression`. Any
     `S_t > S_{t-1}` counts as real progress and resets the stall counter; inside one stage with `E_t = 1`, compare the
     fingerprint `Sig_t = (file, line/step, error type)` instead.
   - **Three circuit-breakers** (any one stops the loop and hands back to a human; never blind-retry and burn tokens):
     1. **Same-stage stall or oscillation**: within one stage `S_t`, failures did not fall for two consecutive rounds
        (`E_t >= E_{t-1}` with `E_t > 1`); or a single test/script (`E_t = 1`) is stuck on the same fingerprint for two
        rounds; or `Sig_A ↔ Sig_B` is ping-ponging
     2. **Logical incompatibility**: two requirements, or a requirement and a system limit, are provably unsolvable
     3. **Out-of-bounds risk**: the fix would require a production write, deleting files, or a public API breaking change
   - **Four-part circuit-break report**:
     1. **Hypothesis**: where you believed the root cause was
     2. **Experiments**: which options were tried and the exact commands
     3. **Evidence**: the real failure message verbatim + the minimal reproduction input
     4. **Root cause and options**: the most likely underlying blocker (spec conflict / environment limit /
        architectural bottleneck) + viable options for a human to choose
5. **Three-layer delivery with no trailing question**: fixed output — **Conclusion (X is done) → Evidence (the full Task
   Card) → one-command replay**. Never end with "want me to...?" filler.

## Where to hand back to a human (HITL boundary)

Over-gating costs as much as under-verifying. Ask a human only in these five cases, and **ask everything at once**:

1. **Non-decidable decisions**: taste, business strategy, priority, business thresholds, breaking-change trade-offs
2. **No external source for acceptance**: first definition of a new metric/definition (store it in
   `.agents/verification-templates/` once approved)
3. **Irreversible external effects**: sending messages/email, sharing files, firing external webhooks, publishing
   packages, merging into a protected main branch (draft/PR first)
4. **Destructive / production**: deleting files, changing live service config, writing production tables
5. **Self-healing circuit-break**: submit the four-part report for a human decision

Everything else that is decidable and locally reversible: verify it yourself, do it, then report the evidence.

## Common pitfalls

- **Two-layer Goodhart**: weak tests written before locking (blocked by source traceability + mutation); assertions
  quietly edited after locking (blocked by `LOCK` content-hash comparison).
- **Mutating at the wrong moment**: mutating a half-finished Red state fails both before and after the break, so it
  carries zero information; the other half of this trap is forgetting to revert, which ships deliberately broken code.
  Hence the 0A/0B split, and the `PRE` hash check after reverting.
- **The verifier itself is broken**: on all-red or an implausibly high error rate, suspect the verifier's logic or the
  test environment (false positives) before touching the implementation — this is why Gate 0 mandates controls.
- **Formal gate ≠ semantic gate**: HTTP 200, non-empty file, no exception thrown — none of that passes a gate (an empty
  `{}` or a blank log passes too). Verify concrete content structure and invariants.
- **Always-true mocks**: mocking the code under test is verifying your own mock. Mock only the outermost uncontrollable
  boundary (external network, system clock, third-party paid API).
- **Circular self-proof**: running the same query twice, copying implementation logic as the expected value, using an
  unverified previous output as baseline — all of these verify "consistently wrong".
- **Solving the wrong problem**: four green gates on a misread business goal is still wrong. The goal must be one precise
  machine-readable sentence; resolve ambiguity before starting.
- **Sampling ≠ global proof**: random tests must state `N=` and `seed=`; never present a sampling pass as "proven
  exhaustively".
- **Circuit-breaking on a scalar failure count**: a single-test run has `E_t ≡ 1`, and stage advancement (compile error →
  type errors → assertion errors) makes the count grow; a scalar test fires HITL by mistake. Use the stage + fingerprint
  progress vector.
- **Wounding a dirty repo**: running `git checkout --` or `git clean` just to leave `git status` tidy destroys the user's
  uncommitted work irreversibly. Record `PRE_STATUS` + a `BASE` snapshot at the start and touch only your own files.
- **Non-portable or repo-polluting replay**: a command that does not run in the current shell means no reproducibility;
  leaving unrelated temp scripts in the repo for acceptance breaks the blast radius; a Tier 1 verification script left
  only in scratch cannot be re-run later.

## Verification (proof this skill is working)

- Every formal delivery has a complete Task Card with a source on every acceptance line
- Gate 0A has evidence (Red or controls) and the `LOCK` fingerprint is identical before and after implementation (or the
  re-lock reason is stated)
- Gate 0B has evidence: the mutation flipped a test from PASS to FAIL, and the implementation hash equals `PRE` after reverting
- At least one verification is an orthogonal two-path check with no common-source bias
- Every delivered number is tagged `[read]` / `[computed]` / `[estimated ± error]`
- Failures triggered the bounded self-healing loop (`<= 3` rounds), and a circuit-break ships the four-part report
- Delivery follows conclusion → evidence → command, the repo holds no leftover verification junk, and there is no
  trailing filler question
