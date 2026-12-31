---
name: scientific-verification
description: "Use when verifying code, web apps, SQL/Tableau reconciliations, or Airflow DAGs before delivery."
version: 5.0.1
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, falsifiability, reconciliation, web-smoke, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v5.0.1

Run `python <skill>/harness/run.py` from the project. Pick the lightest check that proves reality; escalate only for high-risk work.

## Claim types
- **Decidable** (types, exit codes, schema, counts, sums, DOM, HTTP status): machine verifies 100%.
- **Semi-decidable** (perf, metric definitions, attribution): machine prints numbers; use approved threshold or ask.
- **Non-decidable** (aesthetics, strategy, priority): human only — never pretend a machine verified it.

## Everyday commands (stateless, zero config)
If `.agents/lessons.md` exists, read it first (<=15 active rules).

| Task | Command / rule | Ref |
|---|---|---|
| **SQL quick answer** | Embed `rows`, `distinct_pk`, `null_keys`, `max_ts`, TZ in the same query (0 extra round-trips) | [data.md](references/data.md) |
| **SQL hazard lint** | `data --sql query.sql` (hard bugs fail; notices warn) | [data.md](references/data.md) |
| **Tableau vs SQL diff** | `data --compare tableau.csv sql.csv --key date,ch --sum gmv --tol 0.01` | [data.md](references/data.md) |
| **Next.js / dev server** | `web --url http://127.0.0.1:3000 --routes / /market --browser --reload` | [web.md](references/web.md) |
| **Static HTML+JS** | `web . --browser` | [web.md](references/web.md) |
| **Airflow DAG** | `dag dags/foo.py` (<100ms AST check; real import tests live in pytest) | [dag.md](references/dag.md) |
| **Anti-cheat diff scan** | `scan [--base main]` (anti-cheat only — never counts as functional verification; use `--base main` before PR) | [strict.md](references/strict.md) |
| **Escaped bug loop** | `learn --escaped --domain web --blindspot <tag> --guard <test> --lesson "<rule>"` | [learn.md](references/learn.md) |

## Minimum bar (non-Strict — MUST)
- **Never** report done from `scan` alone: every delivery **MUST** pass at least 1 real behavioral check (`web --browser`, `data --compare`, inline SQL sanity columns, or project tests/build) plus `scan` on code edits.
- For logic/calculation bugfixes or refactors, **MUST** cross-check via 1 independent path (real browser/DB/FS state, brute-force oracle, or before/after diff on the same input — not mocked unit tests alone).

## High-risk work → Strict
Money, auth, DB migrations, prod deploy, CI workflows, external/financial reports, core algorithms, or uncertain blast radius: follow [Strict](references/strict.md) (`snapshot → Gate 0A Red → lock → implement → Gate 1/2 → Gate 0B mutation → check`).

## Red lines
Only claim what actually ran. Never mask bugs with `as any`, `@ts-ignore`, empty `catch {}`, `overflow-x: hidden`, or relaxed asserts. Tool errors stop the run; never edit app code to appease a broken check. No automated check grants release authority.

**Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk, metric definitions, HITL decisions, regex heuristics.
