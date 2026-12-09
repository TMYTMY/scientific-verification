# Path-scoped tiering detail (references/scoped-tiering.md)

Applies when the project has an approved `.agents/verification-templates/tier1-scope.md`. The rule itself lives in
[SKILL.md](../SKILL.md) Step 2; this file covers the manifest format, the dependency walk, the evidence the Task Card
carries, and a worked example.

Scoped tiering moves Tier 1 cost onto the files that can cause Tier 1 damage. The walk below is a text search, a
heuristic rather than a call graph, which is why every unresolved case resolves upward to Tier 1.

## The manifest

```markdown
Approved-by: <human / date>
billing/
auth/
migrations/
```

- One path prefix per line, relative to the repository root. A prefix covers every file beneath it.
- The manifest counts only when git tracks it and this task has left it alone relative to `HEAD` (both working tree and index). `run.py snapshot` and `run.py check` decide this, list the changed files directly under a prefix (by old or new path), and fail `check` when the manifest changed during the task. By hand, all three commands exit `0`:

  ```bash
  git ls-files --error-unmatch .agents/verification-templates/tier1-scope.md
  git diff --exit-code HEAD -- .agents/verification-templates/tier1-scope.md
  git diff --cached --exit-code -- .agents/verification-templates/tier1-scope.md
  ```

  The first catches an untracked manifest; the second and third compare against `HEAD` rather than `<BASE>` because on a dirty worktree `BASE` comes from `git stash create`, which would absorb a pre-existing uncommitted edit to `tier1-scope.md` and allow self-approval or scope narrowing.
- `Approved-by: TODO`, a missing file, or a non-zero exit from any of the three commands all mean the same thing: the manifest is absent, and the whole task takes the highest tier any part of it reaches.
- The human owns the content. When the walk shows the manifest is missing a path (an unlisted money path, a plugin directory that Tier 1 code loads), treat that path as Tier 1 for this task and propose the line in the report.

## The dependency walk

Run it for every changed file that is outside the manifest prefixes and is below Tier 1 by its own nature. The direction is fixed: the question is whether Tier 1 code depends on this file. A file that only consumes Tier 1 code (it imports from a manifest path and displays the result) stays at its own tier.

1. **List the file's handles**: its import forms (`utils/rounding`, `utils.rounding`, `rounding`), every exported name the diff adds, changes or removes, and every table, file, topic or key the file writes.
2. **Search the manifest paths** for those handles (split bare identifiers from paths/keys, and quote every `-e "<handle>"` and `"<manifest prefix>"` argument so PowerShell 5.1 never treats `@scope/pkg` as splatting):

   - **Bare identifier handles** (`[A-Za-z0-9_]+`, e.g. `"rounding"`, `"render_layout"`): keep `-w -F` so whole-word matching avoids `rounding_mode`:

     ```bash
     git grep --untracked -l -w -F -e "<identifier>" -- "<manifest prefix>"
     ```

   - **Path, dotted, key, topic or punctuation handles** (containing `/`, `.`, `:`, `@`, `-`, e.g. `"utils/rounding"`, `"utils.rounding"`, `"billing:lock:"`): **omit `-w`** and run fixed-string `-F` only, because `-w` requires word boundaries at both ends and silently misses prefixes ending in punctuation (such as `'billing:lock:'` inside `'billing:lock:user'`):

     ```bash
     git grep --untracked -l -F -e "<path-or-key>" -- "<manifest prefix>"
     ```

   Exit `0` lists the Tier 1 files that reference a handle: the changed file is Tier 1. Exit `1` means no reference.
3. **Follow dependents** on exit `1`: run the matching `-w -F` or `-F` search without the `--` pathspec to list every file that references a handle, then repeat step 2 for each new dependent, using that dependent's import forms as handles.
4. **Finish** when a search hits a manifest path (Tier 1) or when a round produces no new dependent (the file keeps its own tier). A walk ended any other way leaves the file at Tier 1.

`--untracked` includes files created in this task. A common name over-matches and escalates more files than strictly needed, which costs time and never coverage.

## Doubt: what the search cannot see

Read the manifest paths once per task for mechanisms that reach code without naming it:

- dynamic imports and reflection (`importlib`, `__import__`, `getattr` on a module, `require` with a variable)
- plugin or entry-point loading, config-driven dispatch, names assembled from strings
- tables, files, queues or environment values that Tier 1 code reads and another file writes
- generated code, and anything loaded from outside the repository

Everything such a mechanism could reach is Tier 1, and only that: a loader bound to `plugins.<name>` escalates
`plugins/` and leaves the stylesheet alone. A mechanism whose reach is the whole repository puts the whole task at
Tier 1. The lasting fix is a manifest line for what the mechanism reaches; propose it.

## What each part owes

| Part of the diff | Gates |
|---|---|
| Tier 1 files | all four gates; Gate 0B on their core logic; sampling `N >= 200` on their properties |
| Tier 2 files | the Tier 2 row of [SKILL.md](../SKILL.md): gates 0A, 0B spot (`>= 1`), 1, 3 + one core invariant |
| Tier 3 files | build + lint + smoke check |
| Whole diff, at every tier | static gate, full existing regression, `run.py check` (anti-cheat scans, blast radius, `LOCK`; `LOCK=N/A` only when the whole diff is Tier 3), one replay command |

## Task Card evidence

The `Scope` line names each changed file's tier and the reason. For every file placed below Tier 1, the Evidence
line carries the handles searched and the exit code, so the placement replays:

```markdown
Scope: T1=billing/invoice.py [manifest: billing/], utils/rounding.py [imported by billing/invoice.py]
     | T2=reports/layout.py
Evidence: walk reports/layout.py handles {reports/layout, reports.layout, layout, render_layout}
          vs billing/ auth/ migrations/ exit 1; dependents: cli/export_report.py (exit 1, no further dependent)
          [read]; manifest tracked, diff vs HEAD (worktree & cached) exit 0 [read]
```

## Worked example

Manifest: `billing/`, `auth/`, `migrations/`. One task changes three files.

| Changed file | Finding | Tier |
|---|---|---|
| `billing/invoice.py` | path is under `billing/` | 1 |
| `utils/rounding.py` | step 2 exits `0`: `billing/invoice.py` imports it | 1 |
| `reports/layout.py` | step 2 exits `1`; its one dependent `cli/export_report.py` has no dependent | 2 |

Variations on the same task:

| Change | Result |
|---|---|
| `utils/rounding.py` is imported only by `utils/money.py`, which `billing/tax.py` imports | Tier 1 through two hops |
| `dashboards/widget.py` imports a `billing/` function and only displays the value | its own tier: consumer direction |
| `billing/engine.py` loads `plugins.<name>` from deployment config | every changed file under `plugins/` is Tier 1 |
| `billing/tax.py` moves to `finance/tax.py` | Tier 1: the old path is under a manifest prefix (locked equivalence test resolves old→new via `importlib` or checks a locked pre-move golden fixture) |
| The manifest says `Approved-by: TODO`, or git does not track it | no manifest: all three files take Tier 1 |
