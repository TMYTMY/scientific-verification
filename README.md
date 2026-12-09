# scientific-verification — Scientific Verification Gate

Prove that code, data and reports are correct with **falsifiable experiments, mathematical invariants and machine
determinism** — instead of "eyeball review" and "should be fine".

An agent skill (Hermes / Claude Code / Codex / Cursor compatible): a delivery gate for coding and data work.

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
- **Tier 2** — normal features, bugfixes, internal APIs, routine analysis: gates 0A, 0B (spot-check `>= 1`; `>= 1` per new/refactored function or requirement when 0A used a stub or `PASS` baseline), 1, 3 + at least one core invariant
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

## Quickstart (a filled Task Card)

```markdown
Goal: POST /orders rejects qty <= 0 with 422; existing qty >= 1 behaviour unchanged. Timezone: UTC.
Tier: 2 | Start: proceed (source: issue #412)
Acceptance (source in brackets):
1. [0A] test_reject_zero_qty exits 1 before the fix (AssertionError: 201 != 422) [issue #412]
2. [1] handler returns 422 AND a direct DB query shows 0 rows inserted for that request [independent path: DB state, not the response]
3. [2] idempotent retry: same request twice leaves exactly 1 order (conservation, no duplicate)
4. [0B] mutation: `if qty < 1` -> `if qty < 0` flips test_reject_zero_qty from PASS to FAIL; hash == PRE after edit-revert
5. [domain] mypy --strict 0 errors; existing orders suite 212 passed; git diff --stat <BASE> + status --porcelain -uall vs PRE_STATUS touch orders.py + test_orders.py only; all 3 anti-cheat scans clean (removed_assertion_lines=0)
Lock: BASE=1a2b3c4 | PRE_STATUS=0 | LOCK=9f2c41ab test_orders.py (re-verified 100%)
Evidence: pytest exit 0, 213 passed; mutation run exit 1; DB row counts 0 then 1 [read]
Replay: python -m pytest tests/test_orders.py
```

## When NOT to use (and what it costs)

- Exploration, spikes, throwaway prototypes, one-off scripts nobody depends on: the gates cost more than the artifact.
- Tier 1 is genuinely slower — all four gates plus mutation plus `N >= 200` sampling is roughly 2–3× the delivery time of
  "just ship it". That is the point for money flow and external reports; it is waste for a styling tweak.
- If acceptance criteria cannot be traced to an external source, **or** the work has irreversible external effects, the
  skill deliberately stops and asks instead of guessing.

## Repository layout

```
SKILL.md                Shared rules: claim types, tiering, the four gates, Task Card, self-healing, HITL boundary
references/coding.md    Pure code: features, bugfixes, refactors, performance, API/UI, CLI, scripts
references/data.md      Pure data: reports, sheets, dashboards, SQL, reconciliation, metric audits
references/scoped-tiering.md   Several tiers in one diff: the manifest, the dependency walk, a worked example
CHANGELOG.md            What changed per version
```

Mixed work (DAG/ETL/pipelines, export scripts, report generators) reads both references.

## Install

**Hermes Agent** — clone into the profile's skills directory:

```bash
git clone https://github.com/TMYTMY/scientific-verification.git ~/.hermes/skills/productivity/scientific-verification
```

**Other agents** — use `SKILL.md` as a rules file and attach the relevant `references/` file per task type.

## Design principles

- Generic rules only: no company data, no real internal cases, no internal paths
- Machine-decidable work goes to the machine; never fake verification of non-decidable work
- Every conclusion carries real evidence (stdout, row counts, logs, HTTP codes, hashes); no evidence means "unverified"
- Every command in this skill has been executed for real, including the positive and negative controls of the
  anti-cheat scanners

## License

MIT
