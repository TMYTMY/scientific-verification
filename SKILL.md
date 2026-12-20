---
name: scientific-verification
description: "Use when a code or data deliverable must be proven correct before it is called done: falsify, lock, replay. Skip: 即時查數／探索性 SQL."
version: 3.11.1
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, falsifiability, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.11.1

Prove code/data/reports correct via falsifiable experiments, invariants, and determinism. Pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. Machine-decidable checks in [harness/](./harness/README.md) (run, never re-type).

## The harness (run it; never re-implement)

`<skill>` = dir of this file; run from project dir; Python 3.8+, stdlib only. `sv-gate` plugin snapshots automatically; `lock` + `check` still required before commit.

| When | Command |
|---|---|
| Before touch | `python <skill>/harness/run.py snapshot` — `BASE`/`PRE_STATUS`/`PRE_HASHES`, scratch exclude, manifest; refuses overwrite (`--force`, `--rebase-pre`) |
| After Gate 0A proof | `python <skill>/harness/run.py lock <files...>` — `LOCK` digest |
| Before delivery & each self-heal round | `python <skill>/harness/run.py check` — `LOCK` (missing = fail unless `--tier3`), `PRE_HASHES`, blast radius, scans, manifest; `--base` must equal `BASE` |

Exit `0` pass, `1` fail, `2` usage/env (`--json`). Done: `check` exit `0`, or every hit + reason in Task Card Evidence; unexplained = not done. **Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk, metric definitions, HITL decisions, regex heuristics. No harness: [references/manual-fallback.md](./references/manual-fallback.md), write `"anti-cheat scans not run"`.

## Load routing

- **Pure code** → [coding.md](./references/coding.md); **pure data** → [data.md](./references/data.md); **mixed** (DAG/ETL, export/SQL generators) → **both**.
- **Tier 3** → nothing extra; **self-healing round failed** → [self-healing.md](./references/self-healing.md); **Windows / PowerShell 5.1** → [windows.md](./references/windows.md).
- **Conventions**: approved (`Approved-by != TODO`), tracked, clean template entry → `[template:name]` (`check` fails on in-task change); `*-conventions` skills override defaults; keep files generic (no company data/real cases/internal paths).

## When to Use

- Any coding/data/mixed deliverable about to be "done" (features, bugfixes, refactors, scripts, reports, SQL, sheets, DAG/ETL); "prove it" / "reconcile it"; doubt about an edge case or number.
- **Skip for**: pure formatting, translation, chit-chat, no-code architecture discussion, instant ad-hoc data queries, exploratory SQL.

## Step 1: classify every claim

- **Decidable** (compile/types, exit codes, schema, counts, sums, `diff = 0`, state): **machine 100%**; never human eyes.
- **Semi-decidable** (perf, benchmarks, metric definitions, causality): machine evidence; pre-set threshold or escalate.
- **Non-decidable** (aesthetics, strategy, priority, trade-offs): **human only**; never claim machine-verified.

## Step 2: tier and start rule

### Axis 1: verification depth (by blast radius)

| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money flow, auth, DB migrations, core algos, external financial/data reports, prod writes | all 4 gates (0A + 0B mandatory) + random/oracle sampling `N >= 200` |
| **Tier 2** | Features, bugfixes, internal APIs, routine reports/pipelines | 0A Red→Green + lock + regression + `check`; **Gate 1 or Gate 2 (one)**; 0B only if a core condition/calculation changed or 0A used a stub (1 mutation); data: 6 traps |
| **Tier 3** | Styling, copy config, probes | build + lint + smoke (`LOCK=N/A` if no 0A file); probes labelled `"probe, did not pass the delivery gate"` |

Scoped tiering needs `.agents/verification-templates/tier1-scope.md`: [scoped-tiering.md](./references/scoped-tiering.md).

### Axis 2: start rule (by traceability and reversibility)

- External source (`SPEC`, issue, failing test, user's words, template) + locally reversible → **proceed, zero approvals**.
- Acceptance **invented** (new metric/def, ambiguous TZ/dedup/exclusion, conflicting readings) → draft Task Card, **ask all at once**, store approved card in `.agents/verification-templates/<task-type>.md` (`Approved-by`, `TODO` until approved), reuse.
- Irreversible/prod/external send → verify locally, dry-run confirmation **before** write/send.

## The four gates

### Gate 0: falsifiability + non-invasive lock (0A → impl → 0B)

A test that always passes proves nothing: prove the verifier can fail; lock non-invasively.

**Gate 0A (before implementation):**
1. `run.py snapshot` (`BASE`/`PRE_STATUS`/`PRE_HASHES`, scratch exclude, manifest). **Never reset, stash-push, revert, or clean pre-existing work.**
2. Write all Gate 0/1/2 acceptance tests/audit SQL in one pass; prove pre-lock behaviour by task type — detail: [coding.md](./references/coding.md) / [data.md](./references/data.md).
3. `run.py lock <acceptance files & frozen fixtures...>` (raw-byte `--no-filters` hash, no WIP commit; later locks log `old → new`).
4. Never weaken assertions, delete cases, or add skips; weak at 0B → log `"old hash → new hash + reason"`, strengthen, re-lock, prove it kills the mutant.

**Gate 0B (after green — Tier 1 always; Tier 2 only if a core condition/calculation changed or 0A used a stub: 1 mutation):**
Record raw-byte `PRE` (`--no-filters` hash) → mutate 1 core logic line (`>` → `>=`, invert condition, drop SQL `WHERE` exclusion; Python: `python -B`) → immediate **FAIL** → **revert by edit/backup only** (**never** `git checkout` / `git restore`), hash `== PRE`, re-run green, verify `LOCK` via `check`.

### Gate 1: orthogonal redundancy

Cross-check via **two independent mechanisms**: ✅ oracle vs optimised impl, static+dynamic, API vs real DB/FS, two granularities. ❌ same test/SQL twice, mocking SUT, copying impl, prior output, formal-only checks. ⚠️ **Common-source bias**: shared broken table/helper proves nothing; `>= 1` path must differ in source, granularity, or mechanism.

### Gate 2: invariants and properties

Verify a relation over the whole domain (`∀x ∈ D`), never one sample: **Algebraic** (`f(f(x)) = f(x)`), **Metamorphic** (`f(shuffle(x)) = f(x)`), **History / refactor** (`f_new(x) = f_old(x)`). Detail: [coding.md](./references/coding.md) and [data.md](./references/data.md).

### Gate 3: hermetic replayability

- Freeze `SEED`, clock + timezone, locked input snapshot (concrete date/hash; `CURRENT_DATE`/`now()` forbidden).
- **One replay entry point**: native command preferred; wrappers (`sys.exit(1)`) in `.agents/scratch/` on Tier 2/3 (`snapshot` adds `**/.agents/scratch/` to `.git/info/exclude`, never `.gitignore`/templates); Tier 1 verifiers tracked (`tests/verify_<task>.py`) or appendix.
- **Cross-platform shell law**: one copy-pasteable command (`exit 0` = PASS); rules: [windows.md](./references/windows.md). Run for real.

## Task Card (locked, pasted in every delivery)

Tier 1: full. Tier 2/3: 3-line short (cells: Tier, Lock, Evidence, Replay).
**Tier 1:**
```markdown
Goal: <spec: input/output/scope/dates/TZ/boundaries>
Tier: <1|2|3> | Start: <proceed / approved (template) / confirm before write>
Scope (tier1-scope.md only): T1=<paths+why> | T2=<paths> | T3=<paths>
Acceptance (source: [SPEC#x] [Issue#n] [user] [template:name]):
1. [Gate 0A falsification] <Red→Green/baseline/pos+neg controls>
2. [Gate 1 orthogonal] <path A vs path B + pre-set tolerance>
3. [Gate 2 invariant] <idempotence/conservation/metamorphic/state machine/diff=0>
4. [Gate 0B mutation] <broken line PASS→FAIL; hash == PRE after edit-revert>
5. [Domain check] <coding: regression + diff/status vs BASE/PRE_STATUS; data: 6 traps (both if mixed)>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<dirty count> | LOCK=<digest> <files> (100% ok; N/A Tier 3)
Evidence: <check exit 0 or every hit + reason; stdout/exit/metrics; [read]/[computed]/[estimated ± error]; N=, seed=>
Replay: <single cross-platform command, 0 interactive args>
```

**Tier 2/3 — 3-line short:**
```markdown
Goal: <spec> | Tier: <2|3> | Start: <proceed / approved>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<dirty count> | LOCK=<digest> <files> (100% ok; N/A pure Tier 3)
Evidence: <check exit 0 or hit + reason; stdout/metrics; [read]/[computed]/[estimated ± error]> | Replay: <one command>
```

## Procedure

1. `snapshot` → load ref + `*-conventions` → tier/start → Task Card.
2. Write all Gate 0/1/2 acceptance in one pass → prove 0A pre-lock behaviour → `run.py lock <files>` (`N/A` only on pure Tier 3).
3. Implement → static gate → Gates 1–2 as tiered → regression → 0B if required → Gate 3 replay → `check` exit 0 or every hit + reason in Task Card Evidence (else not done).
4. **Bounded self-healing (max 3 rounds)**: rules in [self-healing.md](./references/self-healing.md). On failure: falsifiable root-cause hypothesis → edit impl only (never `LOCK`, except Gate 0A step 4 strengthening with `old → new LOCK`) → re-run all gates. **Circuit-breakers** (4-part report: Hypothesis / Experiments / Verbatim Evidence + minimal repro / Root cause & options): same failure signature twice or 2 consecutive worse rounds; exclusive requirements; prod write/file delete/API break needed; round 3 red.
5. **Three-layer delivery (no trailing question)**: Conclusion (`X` done) → Evidence (Task Card) → one-command replay.

## HITL boundary (hand back to a human)

Ask a human in these five cases, **all at once**: **Non-decidable** (taste, strategy, priority, thresholds, trade-offs); **No external acceptance source** (new metric/def; save in templates with `Approved-by`); **Irreversible external effects** (emails, sharing, webhooks, publish, protected-branch merge); **Destructive/production** (delete files, live config, prod writes); **Self-healing circuit-break** (4-part report). Everything else decidable + reversible: verify, execute, report.
