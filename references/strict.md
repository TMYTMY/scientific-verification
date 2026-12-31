# Strict verification (Tier 1 / high-risk per-commit CLI)

Use for money, auth, DB migrations, prod deploy, CI workflows, external financial/data reports, core algorithms, or uncertain blast radius. Resolve missing acceptance criteria before implementing; confirm before external or irreversible effects.

## Tiering & start rule
| Tier | Scope | Mandatory gates |
|---|---|---|
| **Tier 1** | Money, auth, migrations, core algos, external reports, prod writes | All 4 gates (0A + 0B) + oracle/random `N >= 200` |
| **Tier 2** | Normal features, bugfixes, internal APIs, routine reports | 0A Red→Green + lock + regression + `check`; Gate 1 or 2; 0B on core calc/stub |
| **Tier 3** | Pure styling, copy, config | Build + lint + smoke (`lock --tier3`) |

Scoped per-file tiering needs a human-approved, tracked `.agents/verification-templates/tier1-scope.md`: [scoped-tiering.md](./scoped-tiering.md).

**Start rule**: external source (`SPEC`, issue, failing test, user words, approved template) + reversible → proceed. Invented acceptance (new metric/def, ambiguous TZ/dedup) → ask all at once, save to `.agents/verification-templates/<type>.md` (`Approved-by != TODO`). Irreversible/prod/external send → confirm before write/send.

## Harness commands (`python <skill>/harness/run.py`)
| When | Command |
|---|---|
| Before touch | `snapshot` — `BASE`/`PRE_STATUS`/`PRE_HASHES`, scratch exclude, manifest (`--force`, `--rebase-pre`, `--tier3`) |
| After Gate 0A | `lock <files...>` — `LOCK` digest (`--tier3` if pure Tier 3) |
| Delivery & heal | `check` — `LOCK`, `PRE_HASHES`, blast radius, scans, manifest (`--json`, `--commit-set`) |

Exit `0` pass, `1` fail, `2` usage/env. Done: `check` exit `0`, or every hit + reason in Task Card Evidence. No harness: [manual-fallback.md](./manual-fallback.md), write `"anti-cheat scans not run"`.

## Load routing
- **Code** → [coding.md](./coding.md); **data** → [data.md](./data.md); **mixed** (DAG/ETL) → **both**.
- **Heal failed** → [self-healing.md](./self-healing.md); **Windows/PS 5.1** → [windows.md](./windows.md).

## The four gates

### Gate 0: falsifiability + lock (0A → impl → 0B)
**0A (before impl):**
1. `run.py snapshot`. Never reset, stash-push, revert, or clean pre-existing user work.
2. Write Gate 0/1/2 acceptance in one pass; prove pre-lock Red — [coding.md](./coding.md) / [data.md](./data.md).
3. `run.py lock <files & fixtures...>` (raw-byte `--no-filters` hash; relocks log `old → new`).
4. Never weaken assertions, delete cases, or add skips.

**0B (after green — T1 always; T2 on core logic/stub):**
Record `PRE` hash → mutate 1 core line (`python -B`) → confirm **FAIL** → revert by edit/backup only (never `git checkout`/`git restore`), hash `== PRE`, re-run green, verify `LOCK` via `check`.

### Gate 1: orthogonal redundancy
Two independent mechanisms (oracle vs impl, static+dynamic, API vs real DB/FS, summary vs raw). Never rerun same SQL, mock SUT, or trust prior output.

### Gate 2: invariants and properties
Relation over whole domain (`∀x ∈ D`): algebraic (`f(f(x))=f(x)`), metamorphic (`f(shuffle(x))=f(x)`), refactor/history (`diff=0`).

### Gate 3: hermetic replayability
Freeze `SEED`, clock + TZ, input snapshot (no `CURRENT_DATE`/`now()`). One zero-arg cross-platform command ([windows.md](./windows.md)), run for real. Wrappers in `.agents/scratch/` on T2/3; tracked on T1.

## Task Card (paste in delivery)
**Tier 1:**
```markdown
Goal: <input/output/scope/dates/TZ/boundaries>
Tier: 1 | Start: <proceed [src] / approved [template]>
Scope: <tier1-scope.md paths if used>
Acceptance:
1. [0A] <Red→Green / pos+neg controls>
2. [1] <path A vs path B + tolerance>
3. [2] <invariants / diff=0>
4. [0B] <mutated line PASS→FAIL; hash == PRE after edit-revert>
5. [Domain] <regression + diff/status | 6 data traps>
Lock: BASE=<rev> | PRE_STATUS=<n> | LOCK=<digest> <files>
Evidence: <check exit 0; stdout/metrics; [read]/[computed]/[estimated ± err]; N=, seed=>
Replay: <one command>
```
**Tier 2/3 short card**: Goal+Tier+Start / Lock / Evidence+Replay (3 lines).

## Procedure & self-healing
1. `snapshot` → load refs → tier/start → Task Card.
2. Write acceptance → prove 0A → `lock`.
3. Implement → static gate → Gates 1–2 → regression → 0B → replay → `check` exit 0.
4. **Max 3 heal rounds** ([self-healing.md](./self-healing.md)): falsifiable hypothesis, edit impl only (never `LOCK`). Stop on duplicate signature, 2 worse rounds, exclusive reqs, prod/API break, or round 3 red (4-part report: Hypothesis / Experiments / Verbatim Evidence / Root cause & options).
5. Deliver: Conclusion → Task Card → Replay command.

## HITL boundary
Ask all at once only for: **non-decidable** choices, **missing external acceptance source**, **irreversible external effects**, **destructive/prod ops**, or **self-healing circuit-break**.