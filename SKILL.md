---
name: scientific-verification
description: "Use when a code or data deliverable must be proven correct before it is called done: falsify, lock, replay. Skip: ad-hoc SQL."
version: 3.12.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, falsifiability, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v3.12.0

Prove code/data/reports correct via falsifiable experiments, invariants, determinism. Pillars: **falsify first, orthogonal redundancy, invariants, hermetic replay**. Machine checks: [harness/](./harness/README.md) (run, never re-type).

## The harness (run; never re-implement)

`<skill>` = dir of this file; run from project dir; Python 3.8+, stdlib only. `sv-gate` auto-snapshots; `lock` + `check` still required (run `git commit` in its own call).

| When | Command |
|---|---|
| Before touch | `python <skill>/harness/run.py snapshot` — `BASE`/`PRE_STATUS`/`PRE_HASHES`, scratch exclude, manifest (`--force`, `--rebase-pre`, `--tier3`) |
| After Gate 0A | `python <skill>/harness/run.py lock <files...>` — `LOCK` digest (`--tier3` if pure Tier 3) |
| Delivery & heal | `python <skill>/harness/run.py check` — `LOCK`, `PRE_HASHES`, blast radius, scans, manifest; `--base` == `BASE` |

Exit `0` pass, `1` fail, `2` usage/env (`--json`). Done: `check` exit `0`, or every hit + reason in Task Card Evidence; unexplained = not done. **Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk, metric definitions, HITL decisions, regex heuristics. No harness: [references/manual-fallback.md](./references/manual-fallback.md), write `"anti-cheat scans not run"`.

## Load routing

- **Code** → [coding.md](./references/coding.md); **data** → [data.md](./references/data.md); **mixed** (DAG/ETL, SQL/export) → **both**.
- **Tier 3** → nothing extra; **heal failed** → [self-healing.md](./references/self-healing.md); **Windows/PS 5.1** → [windows.md](./references/windows.md).
- **Conventions**: approved (`Approved-by != TODO`), tracked, clean template → `[template:name]` (`check` fails on edit); `*-conventions` override defaults; keep generic (no company data/paths).

## When to Use

- Any coding/data/mixed deliverable about to be "done" (features, fixes, refactors, scripts, reports, SQL, sheets, DAG/ETL); "prove it"/"reconcile it"; doubt about an edge case or number.
- **Skip**: formatting, translation, chit-chat, no-code discussion, ad-hoc queries, exploratory SQL.

## Step 1: classify every claim

- **Decidable** (compile/types, exit codes, schema, counts, sums, `diff = 0`, state): **machine 100%**; never human eyes.
- **Semi-decidable** (perf, benchmarks, metric defs, causality): machine evidence; pre-set threshold or escalate.
- **Non-decidable** (aesthetics, strategy, priority, trade-offs): **human only**; never claim machine-verified.

## Step 2: tier and start rule

### Axis 1: depth (by blast radius)

| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money, auth, DB migrations, core algos, external financial/data reports, prod writes | all 4 gates (0A + 0B) + oracle/random `N >= 200` |
| **Tier 2** | Features, bugfixes, internal APIs, routine reports/pipelines | 0A Red→Green + lock + regression + `check`; **Gate 1 or 2 (one)**; 0B only on core logic/calc change or stub (1 mutant); data: 6 traps |
| **Tier 3** | Styling, copy config, probes | build + lint + smoke (`LOCK=N/A` if no 0A file); probes labelled `"probe, did not pass the delivery gate"` |

Scoped tiering needs `.agents/verification-templates/tier1-scope.md`: [scoped-tiering.md](./references/scoped-tiering.md).

### Axis 2: start rule (traceability & reversibility)

- External source (`SPEC`, issue, failing test, user words, template) + reversible → **proceed, zero approvals**.
- Acceptance **invented** (new metric/def, ambiguous TZ/dedup/exclusion) → draft Card, **ask all at once**, save approved card in `.agents/verification-templates/<task-type>.md` (`Approved-by`, `TODO` until approved).
- Irreversible/prod/external send → verify locally, dry-run confirmation **before** write/send.

## The four gates

### Gate 0: falsifiability + non-invasive lock (0A → impl → 0B)

A test that always passes proves nothing: prove failure first; lock non-invasively.

**Gate 0A (before impl):**
1. `run.py snapshot` (`BASE`/`PRE_STATUS`/`PRE_HASHES`, scratch exclude, manifest). **Never reset, stash-push, revert, or clean pre-existing work.**
2. Write required Gate 0/1/2 acceptance per tier in one pass; prove pre-lock behaviour — [coding.md](./references/coding.md) / [data.md](./references/data.md).
3. `run.py lock <files & fixtures...>` (raw-byte `--no-filters` hash, no WIP commit; relocks log `old → new`).
4. Never weaken assertions, delete cases, or add skips; weak at 0B → log `"old → new + reason"`, strengthen, re-lock, kill mutant.

**Gate 0B (after green — T1 always; T2 only on core logic/calc change or stub: 1 mutant):**
Record `PRE` (`--no-filters` hash) → mutate 1 core line (`>` → `>=`, invert condition, drop SQL `WHERE`; Python: `python -B`) → confirm **FAIL** → **revert by edit/backup only** (**never** `git checkout`/`git restore`), hash `== PRE`, re-run green, verify `LOCK` via `check`.

### Gate 1: orthogonal redundancy

**Two independent mechanisms**: ✅ oracle vs optimised impl, static+dynamic, API vs real DB/FS, two granularities. ❌ same test/SQL twice, mocking SUT, copying impl, prior output, formal-only. ⚠️ **Common-source bias**: `>= 1` path must differ in source, granularity, or mechanism.

### Gate 2: invariants and properties

Relation over whole domain (`∀x ∈ D`), never one sample: **Algebraic** (`f(f(x))=f(x)`), **Metamorphic** (`f(shuffle(x))=f(x)`), **History/refactor** (`f_new(x)=f_old(x)`). Detail: [coding.md](./references/coding.md), [data.md](./references/data.md).

### Gate 3: hermetic replayability

- Freeze `SEED`, clock + TZ, input snapshot (concrete date/hash; `CURRENT_DATE`/`now()` forbidden).
- **One replay entry point**: native command preferred; wrappers (`sys.exit(1)`) in `.agents/scratch/` on T2/3 (`snapshot` excludes `**/.agents/scratch/` via `.git/info/exclude`, never `.gitignore`/templates); T1 verifiers tracked (`tests/verify_<task>.py`) or appendix.
- **Cross-platform shell law**: one copy-pasteable command (`exit 0` = PASS); rules: [windows.md](./references/windows.md). Run for real.

## Task Card (locked, pasted in delivery)

Tier 1: full. Tier 2/3: 3-line short.
**Tier 1:**
```markdown
Goal: <input/output/scope/dates/TZ/boundaries>
Tier: <1|2|3> | Start: <proceed / approved (template) / confirm before write>
Scope (tier1-scope.md only): T1=<paths+why> | T2=<paths> | T3=<paths>
Acceptance (source: [SPEC#x] [Issue#n] [user] [template:name]):
1. [0A] <Red→Green/baseline/pos+neg controls>
2. [1] <path A vs path B + tolerance>
3. [2] <idempotence/conservation/metamorphic/state/diff=0>
4. [0B] <broken line PASS→FAIL; hash == PRE after edit-revert>
5. [Domain] <coding: regression + diff/status | data: 6 traps (both if mixed)>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<n> | LOCK=<digest> <files> (N/A Tier 3)
Evidence: <check exit 0 or hits+reasons; stdout/exit/metrics; [read]/[computed]/[estimated ± error]; N=, seed=>
Replay: <one cross-platform command, 0 interactive args>
```

**Tier 2/3 — 3-line short:**
```markdown
Goal: <spec> | Tier: <2|3> | Start: <proceed / approved>
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<n> | LOCK=<digest> <files> (N/A pure Tier 3)
Evidence: <check exit 0 or hit+reason; stdout/metrics; provenance tags> | Replay: <one command>
```

## Procedure

1. `snapshot` → load ref + `*-conventions` → tier/start → Task Card.
2. Write required Gate 0/1/2 acceptance per tier → prove 0A → `run.py lock <files>` (`lock --tier3` for pure Tier 3).
3. Implement → static gate → Gates 1–2 per tier → regression → 0B if required → Gate 3 replay → `check` exit 0 or every hit + reason in Evidence (else not done).
4. **Bounded self-healing (max 3 rounds)**: [self-healing.md](./references/self-healing.md). On fail: falsifiable hypothesis → edit impl only (never `LOCK`, except 0A step 4 strengthening) → re-run all gates. **Circuit-breakers** (4-part report: Hypothesis / Experiments / Verbatim Evidence + repro / Root cause & options): same signature twice or 2 worse rounds; exclusive reqs; prod write/delete/API break; round 3 red.
5. **Three-layer delivery (no trailing question)**: Conclusion (`X` done) → Evidence (Task Card) → replay command.

## HITL boundary (hand back to human)

Ask **all at once** only for: **Non-decidable** (taste, strategy, priority, thresholds, trade-offs); **No external acceptance source** (new metric/def; save in templates with `Approved-by`); **Irreversible external effects** (emails, sharing, webhooks, publish, protected-branch merge); **Destructive/prod** (deletes, live config, prod writes); **Self-healing circuit-break** (4-part report). Everything else decidable + reversible: verify, execute, report.
