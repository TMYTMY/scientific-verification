# harness/

The machine-decidable half of the scientific-verification skill, as exit codes instead of prose. Python 3.8+,
stdlib only, no install step. Run it from the project being verified; `<skill>` is the directory holding `SKILL.md`.

```bash
python <skill>/harness/run.py snapshot                   # Gate 0A step 1: BASE / PRE_STATUS / PRE_HASHES
python <skill>/harness/run.py lock tests/test_x.py ...   # Gate 0A step 3: LOCK digest for the Task Card
python <skill>/harness/run.py check [--json]             # before delivery
python <skill>/harness/run.py selftest [--meta]          # is the harness itself still sound?
```

Exit codes: `0` pass, `1` a check failed, `2` usage or environment error (missing path, no snapshot and no `--base`,
not a git repo without `--paths`). State is kept in `.agents/scratch/sv-state.json`, which `snapshot` git-excludes.

## What `check` decides

| Check | Fails when | Notes |
|---|---|---|
| `lock` | any locked file's raw-byte hash changed or the file is gone | same value as `git hash-object --no-filters`, so `CRLF`-only edits are caught; `skip` if nothing was locked |
| `worktree` | a pre-existing untracked (or, with `BASE=N/A`, dirty) user file was deleted or overwritten | also lists every changed and new untracked file: the blast radius to read |
| `scan_added` | an added line contains an escape hatch | rules below; the user's untouched pre-existing files are never attributed to the agent |
| `scan_removed` | a hunk removes more assertions than it adds | moves without `git add` are paired with their new copy |
| `manifest` | `tier1-scope.md` was clean at snapshot and changed during the task | reports approved/absent with reasons and the changed files directly under a prefix (old or new path) |

Rule families (named in every hit): `any-cast`, `unknown-cast`, `angle-any`, `cast-any`, `tautology` on code with
strings and comments removed; `skip`, `xfail`, `focus-or-todo`, `type-ignore`, `lint-disable`, `no-cover`,
`rust-attr`, `annotation` on code plus comments; `config-weakened` on raw config lines. The authoritative list is
[checks/scanners.py](./checks/scanners.py).

## What it does not decide

Gate 1 path independence, Gate 2 invariant choice, choosing and applying the Gate 0B mutation, the scoped-tiering
dependency walk and doubt escalation, metric definitions, and every HITL decision. The scans are regex rules over
language-tokenised lines, not a parser: a hit needs a reason, a miss is always possible. Every `check` report carries
this list in `not_covered`.

## How the harness is held to account

- [mutants/cases.py](./mutants/cases.py): 94 frozen cases, 73 planted defects and 21 clean controls; 44 come from
  defects listed in `CHANGELOG.md`, 29 were written while building this harness. Locked by hash in
  [mutants/LOCK](./mutants/LOCK) *before* any check was written; `selftest` refuses to score a corpus that does not
  match. A new real escape becomes a new case plus a new LOCK line with a reason; old cases are never edited.
- `selftest`: builds the corpus into a throwaway repo, runs the scans, then 26 end-to-end scenarios (LOCK with
  `autocrlf`, dirty worktree and stash `BASE`, unborn `HEAD`, manifest HEAD-vs-BASE, staged/untracked/TODO manifests,
  CLI exit codes, the full snapshot → lock → check loop). About 2 s.
- `selftest --meta`: applies each mutant in [mutants/meta.py](./mutants/meta.py) to a copy of the harness and requires
  the selftest to fail. 20/20 killed; one equivalent mutant is documented there and not counted.
- [backtest.py](./backtest.py) runs every published version of the old one-liner scans over the same corpus;
  [bench.py](./bench.py) times old vs new on a seeded synthetic repo. Results: [BACKTEST.md](./BACKTEST.md).
