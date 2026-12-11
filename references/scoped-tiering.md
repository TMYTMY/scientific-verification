# Path-scoped tiering detail (references/scoped-tiering.md)

Applies when `.agents/verification-templates/tier1-scope.md` is approved (shared rule: [SKILL.md](../SKILL.md) Step 2). Scoped tiering puts Tier 1 cost only on files that can cause Tier 1 damage. The walk is a text-search heuristic, not a call graph, so unresolved cases escalate to Tier 1.

## Per-file tier assignment

- **Tier 1** if old/new path sits under a manifest prefix (`run.py check` lists direct hits), manifest code calls/depends on it or reads what it writes (directly or transitively), or Tier 1 by nature (manifest only adds scope; report gaps).
- **Escalate on doubt** to Tier 1: dynamic imports, reflection, config dispatch, shared tables/queues, generated code, or a walk stopped early.
- **Otherwise**: Tier 2 or Tier 3 per Axis 1.

## The manifest

```markdown
Approved-by: <human / date>
billing/
auth/
migrations/
```

- One repo-root-relative path prefix per line (covers every file beneath it).
- `run.py snapshot` and `run.py check` verify git-tracking, unchanged vs `HEAD` (worktree & index — never `BASE`, as `git stash create` absorbs dirty edits into `BASE` and would allow self-approval/scope narrowing), and `Approved-by != TODO`, list direct prefix hits (old/new path), and fail `check` if edited in-task. Missing/untracked/`TODO`/dirty leaves the default (highest tier across all files) in force. (Without harness, see [references/manual-fallback.md](./manual-fallback.md).)
- Human owns the manifest content: never edit it in-task; if the walk finds a missing Tier 1 path, treat it as Tier 1 for this task and propose the line in the report.

## The dependency walk

Run for each changed file outside manifest prefixes and below Tier 1 by nature. Direction is fixed: **does Tier 1 code depend on it?** (A pure consumer stays at its own tier.)

1. **List handles**: import forms (`utils/rounding`, `utils.rounding`, `rounding`), added/changed/removed exports, and written tables/files/topics/keys.
2. **Search manifest prefixes** (quote every `-e "<handle>"` and `"<manifest prefix>"` so PowerShell 5.1 never splats `@scope/pkg`):
   - **Bare identifiers** (`[A-Za-z0-9_]+`, e.g. `"rounding"`): use `-w -F` (whole-word avoids `rounding_mode`):
     ```bash
     git grep --untracked -l -w -F -e "<identifier>" -- "<manifest prefix>"
     ```
   - **Paths, dotted names, keys/topics with `/ . : @ -`** (e.g. `"billing:lock:"`): **omit `-w`**, use `-F` only (`-w` misses punctuation-ending prefixes like `'billing:lock:'` in `'billing:lock:user'`):
     ```bash
     git grep --untracked -l -F -e "<path-or-key>" -- "<manifest prefix>"
     ```
   Exit `0` → Tier 1; exit `1` → no direct reference.
3. **Follow dependents** on exit `1`: run the matching `-w -F` or `-F` search without `--` to find dependents, then repeat step 2 using each dependent's import forms.
4. **Finish** on a manifest hit (Tier 1) or when a round yields no new dependent (own tier). Any early stop resolves to Tier 1.

`--untracked` covers files created in-task; common-name over-matches only escalate extra files (costs time, never coverage).

## Doubt

Inspect manifest paths once per task for:
- dynamic imports / reflection (`importlib`, `__import__`, `getattr` on module, variable `require`)
- plugin / entry-point loading, config-driven dispatch, string-assembled names
- tables, files, queues, or env vars Tier 1 reads and another file writes
- generated code and external repo loads

Escalate only what the mechanism can reach (e.g. `plugins.<name>` → `plugins/`; repo-wide reach → whole task Tier 1) and propose a manifest line.

## What each part owes

Per-file gates follow [SKILL.md](../SKILL.md) Step 2 Axis 1. The **whole diff** at every tier owes: static gate, full existing regression, `run.py check` (`LOCK=N/A` only when whole diff is Tier 3), and one replay command.

## Task Card evidence

`Scope` names each file's tier + reason; `Evidence` logs handles searched and exit codes for files placed below Tier 1:
```markdown
Scope: T1=billing/invoice.py [manifest: billing/], utils/rounding.py [imported by billing/invoice.py] | T2=reports/layout.py
Evidence: walk reports/layout.py handles {reports/layout, reports.layout, layout, render_layout} vs billing/ auth/ migrations/ exit 1; dependents: cli/export_report.py (exit 1, no further dependent) [read]; manifest tracked, diff vs HEAD (worktree & cached) exit 0 [read]
```

## Worked example

Manifest: `billing/`, `auth/`, `migrations/`. Task changes three files:

| Changed file | Finding | Tier |
|---|---|---|
| `billing/invoice.py` | under `billing/` | 1 |
| `utils/rounding.py` | step 2 exits `0`: `billing/invoice.py` imports it | 1 |
| `reports/layout.py` | step 2 exits `1`; sole dependent `cli/export_report.py` has no dependent | 2 |
