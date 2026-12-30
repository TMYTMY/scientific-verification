---
name: scientific-verification
description: "Use when verifying code or data before delivery."
version: 4.0.0
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, falsifiability, reconciliation, hitl-reduction]
    category: productivity
---

# Scientific Verification Gate v4.0.0 — task verification

Run `python <skill>/harness/run.py` from the project. Append the commands below. Pick by consequence, not file size.

- **Explore**: disposable local investigation, UI experiments or ad-hoc SQL. No SV paperwork. Not verified. Reclassify before anyone relies on it.
- **Standard**: on a clean worktree run `begin "goal"` once before edits. For bug fixes reproduce the failure first. Use `verify --test python -m unittest discover` at delivery (substitute the approved offline test command). Read the generated card and unresolved checks. Repeat after fixes. Use `finish` to archive verified work. See [task workflow](references/task.md) for local checkpoints, trusted configuration and limits.
- **Strict**: production, deployment, money, auth, migrations, external reports, critical algorithms, unattended high-risk work or uncertain impact. Before implementation follow [Strict](references/strict.md), Tier 1: snapshot, prove failure, lock acceptance, implement, independently recompute, test invariants and mutation, replay and check. Never backdate evidence. If risk rises, stop and re-establish a clean pre-change baseline separately. Never discard existing work.

## Verification
Only claim what actually ran. Check numbers independently. Missing evidence is not success. Use approved metric definitions; ask before deciding business thresholds or making external or destructive changes. No automated check grants release authority.

**Not covered**: Gate 1 path independence, Gate 2 invariant choice, Gate 0B mutation, dependency walk, metric definitions, HITL decisions, regex heuristics.
