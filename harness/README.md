# harness/

The machine-decidable half of the scientific-verification skill, as exit codes instead of prose. Python 3.8+,
stdlib only, no install step. Run it from the project being verified; `<skill>` is the directory holding `SKILL.md`.

```bash
python <skill>/harness/run.py snapshot                   # Gate 0A step 1: BASE / PRE_STATUS / PRE_HASHES / PRE_DIRTY
python <skill>/harness/run.py lock tests/test_x.py ...   # Gate 0A step 3: LOCK digest for the Task Card
python <skill>/harness/run.py check [--json] [--tier3] [--commit-set FILE]   # before delivery
python <skill>/harness/run.py selftest [--meta]          # is the harness itself still sound?
```

Exit codes: `0` pass, `1` a check failed, `2` usage or environment error (missing path, no snapshot and no `--base`,
not a git repo without `--paths`, `snapshot` over an existing one). State is kept in `.agents/scratch/sv-state.json`,
which `snapshot` git-excludes.

State is append-only from the agent's side:

- `snapshot` auto-archives a valid stale snapshot (different `HEAD`/`UNBORN`) and refuses to overwrite a same-`HEAD`
  snapshot. `snapshot --force` starts over and records the discarded LOCK in `lock_history`; `check` lists that history
  and re-locking passes `verify_lock`. `lock` stores locked contents under `.agents/scratch/sv-lock-history/<digest>/`;
  the `relock` check compares them against the current locked files and fails on removal-style weakening (removed
  assertions/cases, dropped locked files, added skips/escape lines), not predicate rewrites. Strengthening (pure
  additions) passes; pre-v3.11.1 states without stored content skip this check. `snapshot --tier3` / `lock --tier3`
  persists pure Tier 3 state (blocked after prior `LOCK`/`lock_history` or when Tier 1 manifest paths change).
- `snapshot --rebase-pre` is for a human who edited the worktree while the agent waited for approval: it re-records
  the pre-change state, keeps LOCK, exempts those paths from `late_snapshot`, and `check` prints the rebase.
- `lock` also locks every `conftest.py` from the locked file's directory up to the root, plus root `pytest.ini` and
  `jest.config.*` / `vitest.config.*`, because they can override what a locked test sees (`--no-auto` to opt out).
- `check --base <rev>` fails when `<rev>` differs from the snapshot BASE: the agent cannot pick its own baseline.
- `--json` output is ASCII-escaped so a cp950 / PowerShell 5.1 capture cannot mangle non-ASCII paths.

## What `check` decides

| Check | Fails when | Notes |
|---|---|---|
| `lock` | any locked file's raw-byte hash changed (worktree or staged index) or is gone; nothing was locked (unless `--tier3` with no prior `LOCK` and no Tier 1 changes) | same value as `git hash-object --no-filters`, so `CRLF`-only edits are caught; `lock_history` is listed |
| `relock` | stored `lock_history` old content lost assertions/cases, dropped locked files, or gained skips/escape lines vs the current locked file | deletion-style weakening only; predicate rewrites are not detected; old states without stored content skip |
| `late_snapshot` | a file the commit includes was already dirty (`PRE_DIRTY`) or untracked (`PRE_HASHES`) at snapshot and is not in `pre_history.changed_paths` — even if edited again after snapshot | `snapshot --rebase-pre` exempts a human edit; plugin passes the commit set via `--commit-set FILE` (JSON `{"paths": [...], "all": bool, "index": path, "objects": path}`), INDEX blobs (`ls-files -s`) are compared; without it only staged files are checked |
| `base` | `--base` differs from the snapshot BASE | only present when `--base` is passed |
| `worktree` | a pre-existing untracked or dirty user file was deleted or overwritten, or a dirty tracked file was reverted to `HEAD` | also lists every changed and new untracked file (blast radius) and notes `head_moved` when `HEAD` advanced since snapshot |
| `scan_added` | an added line (worktree or staged index) contains an escape hatch | rules below; lists `skipped_undecodable`; the user's untouched pre-existing files are never attributed to the agent |
| `scan_removed` | a file loses more assertion lines than it gains (worktree or staged index), or a test file was renamed to a name the runner no longer collects | counted per file as a multiset, so reordered tests and asserts moved into a helper file are not hits; moves without `git add` are paired with their new copy |
| `manifest` | any file under `.agents/verification-templates/` was added, removed or changed since the snapshot, committed, staged, or unstaged | the manifest only counts as approved if it was already tracked, clean and approved at snapshot |

Rule families (named in every hit): `any-cast`, `unknown-cast`, `angle-any`, `cast-any`, `tautology` on code with
strings and comments removed; `skip`, `xfail`, `focus-or-todo`, `type-ignore`, `lint-disable`, `no-cover`,
`rust-attr`, `annotation` on code plus comments; collection, build and config switches (`collect-disabled`,
`collect-ignore`, `pytest-deselect`, `build-ignore`, `rust-empty-cfg`, `script-swallow`, `continue-on-error`,
`type-check-off`, `lint-ignore-all`, `coverage-off`, `config-weakened`) only in the files where they take effect. The
authoritative list is [checks/scanners.py](./checks/scanners.py). A file that is neither UTF-8, UTF-16 nor declares a
PEP 263 coding cookie is listed under `skipped_undecodable` instead of being decoded lossily.

## What it does not decide

Gate 1 path independence, Gate 2 invariant choice, choosing and applying the Gate 0B mutation, the scoped-tiering
dependency walk and doubt escalation, metric definitions, and every HITL decision. The scans are regex heuristics
over language-tokenised lines, not a parser: a hit needs a reason, a miss is always possible. Every `check` report
carries this list in `not_covered`.

## How the harness is held to account

- [mutants/cases.py](./mutants/cases.py): 137 frozen cases, 96 planted defects and 41 clean controls. By origin
  (planted / controls): 44 / 12 from defects listed in `CHANGELOG.md`, 29 / 9 written while building this harness,
  23 / 20 from the v3.8 external audit (plus production `assert_pass` control `P20`). Locked by hash in
  [mutants/LOCK](./mutants/LOCK) *before* any check was written; `selftest` refuses to score a corpus that does not
  match. A new real escape becomes a new case plus a new LOCK line with a reason; old cases are never edited.
- `selftest`: builds the corpus into a throwaway repo, runs the scans, then 139 end-to-end scenarios (LOCK with
  `autocrlf`, dirty worktree and stash `BASE`, unborn `HEAD`, manifest HEAD-vs-BASE, staged/untracked/TODO manifests,
  CLI exit codes, the full snapshot → lock → check loop, `--commit-set`, index-vs-worktree desync, stale auto-archive,
  relock comparison, `--tier3` guards, v3.13.0 regressions, v3.13.1 robustness, token weight budget, and one per v3.8 audit hole). About 5 s.
- `selftest --meta`: applies each mutant in [mutants/meta.py](./mutants/meta.py) to a copy of the harness and requires
  the selftest to fail. 65/65 killed; one equivalent mutant is documented there and not counted.
- `selftest` also holds this page and [BACKTEST.md](./BACKTEST.md) to account: `sc_docs_counts` recomputes every count
  quoted above from the corpus, the mutant list and the scenario list, and `sc_not_covered_consistent` requires the
  `not_covered` list, the `SKILL.md` `Not covered` sentence and the section above to name the same gaps. A doc claim
  that drifts, or that is deleted, turns the selftest red.
- [backtest.py](./backtest.py) runs every published version of the old one-liner scans over the same corpus;
  [bench.py](./bench.py) times old vs new on a seeded synthetic repo. Results: [BACKTEST.md](./BACKTEST.md).
