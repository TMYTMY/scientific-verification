# scientific-verification — Scientific Verification Gate

Prove that code, data and reports are correct with **falsifiable experiments, mathematical invariants and machine
determinism** — instead of "eyeball review" and "should be fine".

An agent skill (Hermes / Claude Code / Codex / Cursor compatible): a delivery gate for coding and data work.

## The four pillars

1. **Falsify first** — assume the deliverable is wrong, write the test or query that fails, then lock the acceptance
   criteria by content hash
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

- **Tier 1** — money flow, auth, DB migrations, core algorithms, external financial/data reports: all four gates +
  Mutation Check + random/oracle sampling `N >= 200`
- **Tier 2** — normal features, bugfixes, internal APIs, routine analysis: gates 0, 1, 3 + at least one core invariant
- **Tier 3** — pure styling, copy config: build + lint + smoke check only

## The four gates

| Gate | What it enforces |
|---|---|
| **0 — Falsifiability & lock** | Red → Green for bugfixes, positive/negative controls, Mutation Check (with hash-verified revert), content-hash lock of acceptance files |
| **1 — Orthogonal redundancy** | Two independent paths must agree; brute-force oracle; real state over mocked state; watch common-source bias |
| **2 — Invariants** | Idempotence, reversibility, conservation, metamorphic properties, `diff = 0` on history |
| **3 — Hermetic replay** | Frozen seed/clock/input, one zero-argument replay command, no repo pollution, no leftover temp files |

## Repository layout

```
SKILL.md                Shared rules: claim types, tiering, four gates, Task Card, self-healing, HITL boundary
references/coding.md    Pure code: features, bugfixes, refactors, performance, API/UI, CLI, scripts
references/data.md      Pure data: reports, sheets, dashboards, SQL, reconciliation, metric audits
```

Mixed work (DAG/ETL/pipelines, export scripts, report generators) reads both references.

## Install

**Hermes Agent** — clone into the profile's skills directory:

```bash
git clone https://github.com/TMYTMY/scientific-verification.git \
  ~/.hermes/skills/productivity/scientific-verification
```

**Other agents** — use `SKILL.md` as a rules file and attach the relevant `references/` file per task type.

## Design principles

- Generic rules only: no company data, no real internal cases, no internal paths
- Machine-decidable work goes to the machine; never fake verification of non-decidable work
- Every conclusion carries real evidence (stdout, row counts, logs, HTTP codes, hashes); no evidence means "unverified"

## License

MIT
