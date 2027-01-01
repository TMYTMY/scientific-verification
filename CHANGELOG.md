# Changelog

All notable changes to this skill. Version numbers follow the skill's own frontmatter `version`.

## v5.0.2

Release requirements: `selftest`: 96/96, 0/41, 139/139 scenarios; `selftest --meta`: 65/65.

### Fixed — installer runs on Windows

- **`install.py`**: installer logic moved out of the `install.sh` heredoc into a cross-platform stdlib script (Python 3.8+); `install.sh` is now a thin wrapper that execs it. Windows installs with `py -3 install.py` (no bash); CI now runs the installer + `--check` drift step on `windows-latest` as well.
- **Refuses a worktree destination**: the destination guard also catches a `.git` *file* (worktree pointer), so installing over a foreign checkout refuses instead of deleting its `.git`.

## v5.0.1

Release requirements: `selftest`: 96/96, 0/41, 139/139 scenarios; `selftest --meta`: 65/65.

### Fixed — mandatory non-Strict minimum bar and multi-commit `scan --base`

- **`SKILL.md` minimum bar (MUST)**: explicitly forbids reporting done from `scan` alone; every non-Strict delivery must pass at least 1 real behavioral check plus `scan` on code edits, and logic/calculation bugfixes or refactors must cross-check via 1 independent path.
- **`run.py scan --base <rev>`**: adds multi-commit branch auditing (resolves `merge-base <rev> HEAD` when `HEAD` exists so diverged base branches do not cause reverse-diff false alarms), catching assertions deleted or high-risk files modified in earlier commits on the branch; exits `2` on invalid revisions.

## v5.0.0

Release requirements: `selftest`: 96/96, 0/41, 139/139 scenarios; `selftest --meta`: 65/65.

### Changed — lean stateless verification + escaped-bug learning loop

- **Removed v4.0.0 task ceremony**: dropped `begin`/`verify`/`finish`/`checkpoint`/`abandon`/`review` (`task.py`), the 1,747-line `task_airflow.py` dummy DagBag probe, `task_data.py`, `task_web.py`, and `SV_LOCAL_TASK_REPOS`.
- **Added `run.py web`**: real Chromium smoke checks for both **Next.js / local dev servers** (`--url`, `--routes`, `--start`, `--reload`, `--allow-read-host`) and **static HTML+JS sites** (auto-skips `.js/.css/.ts` args). Catches Next.js error overlays, React hydration mismatches, broken `<img>` CDN assets, `/api/*` 4xx/5xx, 390px horizontal overflow, clipped interactive controls hidden behind `overflow-x: hidden`, and state loss across `page.reload()`. Allows loopback WebSockets (Next.js HMR); always aborts external non-GET mutations.
- **Added `run.py data`**: one-shot **Tableau vs SQL CSV reconciliation** (`--compare` with exact `Decimal` sums, date coverage, duplicate/NULL keys, top N mismatched groups), **20ms SQL hazard lint** (`--sql` splitting hard failures from non-blocking notices; `--strict-sql` escalates notices), and **formal offline CSV contracts** (`--config`, where passing `fanout` clears `join-verify-key-uniqueness`).
- **Added `run.py dag`**: lean <100ms stateless AST checker (dynamic `start_date`, cycles, duplicate `task_id`, conflicting schedules / catchup bounds, non-docstring idempotency & hard-coded date checks; helper modules pass).
- **Added `run.py learn`**: local-only escaped-bug ledger (`.agents/sv-ledger.jsonl`), hard-capped 15-entry `.agents/lessons.md` (anti-Context-Rot), `--graduate` retirement, and `--stats` bi-weekly review dashboard.
- **Added `run.py scan` & `sv-gate` `fast_repos` mode**: stateless anti-cheat scan + high-risk path escalation (`auth`, `billing`, `migrations`, `.github/workflows/`, approved `tier1-scope.md`). `sv-gate` adds `_norm_repo` (`realpath` + `normcase`) fixing macOS/Windows path drift, skips `_auto_snapshot` in `fast_repos`, and falls through cleanly when a Strict `LOCK` exists.
- **CI, installer & docs**: `install.sh` now runs `unittest discover -s harness`; trimmed `SKILL.md` to ~600 tokens for fast models (e.g. DeepSeek 4.1 Flash); restored Tier 1/2/3 & start-rule tables in `references/strict.md` and fixed broken `../SKILL.md` links across `references/*.md`.

## v4.0.0

Release requirements: `selftest`: 96/96, 0/41, 139/139 scenarios; `selftest --meta`: 65/65.

- Verify the full task across local checkpoints. Keep Strict pre-change controls for high-risk work.
- Add offline CSV contracts, SQL warnings, Airflow AST checks and opt-in browser checks.
- Report optional skips without treating them as successful checks. Missing requested evidence still blocks delivery.
- Resolve optional runtimes from the environment. DagBag only validates synthetic controls, not project imports.

## v3.13.1

### Fixed — sv-gate wrapper/alias/indirect bypasses, state protection, and harness robustness

- **P0 — Prefix wrappers (`sv-gate`)**: replaced the single-word wrapper set with an option-spec table covering
  `sudo`, `env` (including `-S` re-parse), `time`, `timeout` (consumes duration positional), `nice` (including `-N`),
  `ionice`, `stdbuf`, `command` (`-v`/`-V` ignored), `nohup`, `exec`, and `builtin`, looping across stacked wrappers.
  Added `xargs` option stripping and `find -exec`/`-execdir`/`-ok`/`-okdir` extraction (dynamic argv fails closed to
  ALL). Unrecognized wrapper options fail closed with `UNPARSED_COMMIT_MSG` when `git` and `commit` appear as words.
- **P1 — Indirect execution, aliases, and plumbing (`sv-gate`)**: recursively scans `eval` args (failing closed when
  dynamic chars remain alongside `commit`); expands `toks[0]` with `_expand_path(..., local_vars)` (failing closed on
  unresolved `$VAR` before `commit`); expands inline `git -c alias.X=...` (including `!` shell aliases); looks up
  configured repo aliases (`git -C <repo> config --get alias.<sub>`, timeout 2 s) only for unrecognized subcommands
  using cached `git --list-cmds=main,others`; blocks `commit-tree` (`BLOCKED_PLUMBING`) unless `[sv-skip: reason]` is
  present (`update-ref` remains allowed); extends `execute_code` constant list tracking (`append`, `extend`, `+=`) and
  adds a dynamic exec fallback (`EXEC_CODE_MSG`, docstrings exempt).
- **P2 — Live state file protection (`sv-gate`)**: protects `<repo>/.agents/scratch/sv-state.json`,
  `sv-lock-history/**`, and parent dirs (`.agents/scratch`, `.agents`) when live state exists: blocks `write_file` /
  `patch` before auto-snapshot, resolves terminal write-segment paths/redirects against `cd_dir` / `workdir` via
  `realpath` (failing closed on `cd_unresolved` with state keywords), blocks `git clean -x`/`-X` (allowing `-n`/
  `--dry-run` and `-e .agents`/`--exclude=.agents/`), and adds best-effort Python write detection for `python -c` and
  `execute_code` while keeping pure reads allowed.
- **P3 — Harness robustness & cleanup**: `gitio.file_sha` now opens first and uses `os.fstat(f.fileno()).st_size`,
  counts bytes read, retries up to 2 times on mismatch, and falls back to `blob_sha(f.read())`; `lock.ensure_excluded`
  uses `tempfile.mkstemp(dir=info_dir, prefix="exclude.sv-")` with fd-leak protection and `finally` cleanup; removed
  unused `_HOME`, `DEFAULT_HARNESS`, `DEFAULT_LOG`, and `DEFAULT_CONFIG` from `sv-gate` (kept `_SAFE_ENV_VARS`, used
  by `_expand_path`); `_hermes_home()` logs `home_mismatch` once per process when `HERMES_HOME` differs from the
  inferred `<profile>/plugins/sv-gate` home.
- **Tests & CI**: added `sc_v3131_robustness` (2 scenario checks), plugin tests `T51`–`T65` (including the
  `late_snapshot` e2e regression test and must-stay-allowed checks), updated meta mutant `M06` for the new `file_sha`
  loop, and bumped CI actions to `actions/checkout@v5` and `actions/setup-python@v6`.

### Corrections

- Clarifies v3.13.0's claim "blocks direct edits/deletes of live `sv-state.json`": v3.13.0 only covered literal paths
  in terminal commands; v3.13.1 hardens this across `write_file`/`patch`, resolved paths and parent directories,
  `git clean -x/-X`, and best-effort Python writes.
- Clarifies v3.12's claim "static local var expansion": v3.12 only applied it to paths, not command names; v3.13.1 now
  applies it to `toks[0]`.

### Open decision defaults applied

- Unresolvable wrappers or aliases fail closed (block).
- `git merge`, `cherry-pick`, `am`, and `rebase` remain ungated and are documented in Known gaps.
- `_hermes_home()` keeps honoring `HERMES_HOME` and logs `home_mismatch` once per process without changing behavior.

`selftest` 96/96, 0/41, 139/139 scenarios; `selftest --meta`: 65/65. 62 plugin tests.

## v3.13.0

### Fixed — production log bugs, multi-profile support, cold-cache latency, bypass closures, and diagnostics

- **False positive on `assert_pass` (log L53)**: `scanners.ASSERTION` now requires call parens or Rust macro `!` for
  `assert_*`/`assertX`, skips `def`/`fn`/`function`/`class`/`import`/`from` lines in `_assert_entries`, and scopes
  bare `assert_<name>(` to test files; added clean control `P20` (locked in `harness/mutants/LOCK`).
- **Redirections & heredocs in `sv-gate`**: `_scan_shell` / `_extract_paren_sub` handle heredocs as opaque payloads;
  `_strip_redirections` drops unquoted redirections (`2>&1`, `>file`, `<<'EOF'`) before git parsing and commit-set
  simulation, eliminating spurious `all_sentinel = True` fallbacks; `_parse_commit_args` adds `-S`/`-u`/
  `--untracked-files`, scopes `git add` steps to the target repo, and uses the commit's own `cwd`.
- **`auto-snapshot` timeout safety & large-repo latency**: `_current_head` distinguishes confirmed unborn HEAD (`""`)
  from timeout/error (`None`); `_auto_snapshot` never archives a live snapshot on timeout/error and logs `trigger`;
  `_toplevel` walks `.git` dirs with zero subprocesses; `_commit_set_file` fast-paths unmodified index commits;
  `gitio.file_sha` streams in 64 KiB chunks; `ensure_excluded` fast-paths existing entries; `_pre_fields`
  parallelizes probes and untracked hashing; `cur_head` is cached across `cmd_snapshot`/`cmd_check`.
- **Multi-profile Hermes support (`sv-log-2026-12-27.txt`)**: `_hermes_home()` resolves dynamically per call
  (`HERMES_HOME` → inferred `<profile>` from `<profile>/plugins/sv-gate/` → `~/.hermes`); `install.sh` warns when
  `$HERMES_HOME/config.yaml` omits `sv-gate`.
- **`execute_code` AST precision (log L41)**: context-aware AST walk ignores non-executing sinks (`print`, `re.*`,
  `json.*`, `logging.*`, `str` inspection, comparisons, asserts), handles list concatenation, and extracts `cwd=`.
- **Gate integrity & bypass closures**: blocks chained file mutations before `git commit` (while allowing
  `git checkout -b`/`git switch -c`/`git add`/`git config`), blocks direct edits/deletes of live `sv-state.json` /
  `sv-lock-history`, preserves `lock_history` across repeated `snapshot --force`, rejects `snapshot --tier3` after
  prior `LOCK`/`lock_history`, captures `--git-dir`/`--work-tree`/`GIT_DIR`/`GIT_WORK_TREE`, closes `git add -f`
  gitignored files in `scanners.scan`, and fixes Windows `core.autocrlf=true` in `manifest._template_index_drift`.
- **Diagnostics, redaction & docs**: fixes `_fail_lines` (`old_line`, `[rule]`, `manifest.reasons`, violation labels),
  fixes stale `check --tier3` message to `lock --tier3`, adds `_redact_command` and `rebased_paths` logging, rewords
  `late_snapshot` warning about `--rebase-pre`, emits `skipped_undecodable` and `head_moved`, narrows Python `noqa`
  hint, deduplicates `_walk_shell`, checks `plugin.yaml` version in `sc_version_consistency`, moves `test-uncollected`
  doc line to `scan_removed`, and adds retroactive-gate + live-service Gate 0B guidance in `references/coding.md`.
- **Tests**: added `P20`, `sc_v313_regressions`, meta mutants `M61`–`M65`, and plugin tests `T41`–`T50`.
- **Snapshot exclude-file race (CI flake, fixed by #5)**: `_pre_fields` now completes `ensure_excluded()` before
  starting the `git status`/`head` pool and swaps `.git/info/exclude` in with `os.replace`, so a concurrent
  `git status` can no longer open a truncated exclude file and abort with `fatal: cannot use .git/info/exclude as an
  exclude file` (exit 128 → `snapshot` exit 1; surfaced as intermittent T28/T34 failures on macOS/Windows CI).

`selftest` 96/96, 0/41, 137/137 scenarios; `selftest --meta`: 65/65. 47 plugin tests.

## v3.12.0

### Fixed — harness & sv-gate integrity bypasses, shell/AST parsing, and English unification

- **Stale snapshot auto-archive**: `run.py snapshot` auto-archives a valid snapshot from an earlier `HEAD`/`UNBORN`
  instead of exiting with `StateExists`; same-`HEAD` overwrite is still refused, and corrupt JSON exits `2` without
  archiving or overwriting.
- **Index-vs-worktree desync**: `commit-set.json` now passes `"objects"` alongside `"index"`. `verify_lock`,
  `scanners.scan`, and `manifest` (`inspect` + `_template_index_drift`) inspect staged/simulated index blobs so
  weakened locked tests, added cheats, or template edits cannot slip through by restoring the worktree.
- **`late_snapshot` post-snapshot edits**: any non-exempt pre-snapshot dirty or untracked file included in the commit
  fails `late_snapshot` even if touched again after `snapshot`.
- **Relock & lock bounds**: `verify_relock` fails with `dropped-lock-file` if a previously locked file is omitted after
  `snapshot --force`; `cmd_lock` rejects outside-repo (`..`) and harness state files, resolves relative `--repo` paths
  cleanly, and `auto_lock_paths` normalizes backslashes on Windows.
- **Persisted `--tier3`**: `snapshot --tier3` and `lock --tier3` persist pure Tier 3 state, refused after a prior
  `LOCK`/`lock_history` or when Tier 1 manifest paths change.
- **`sv-gate` shell/AST/auto-snapshot hardening**: quote- and subshell-aware shell splitting (`$(...)`, backticks,
  `(...)`, `sh/bash/zsh/dash -c`), sequential `cd`/`pushd`/`popd` and static local var expansion, fail-closed dynamic
  or uncreated repo paths, chained `snapshot`/`lock` pre-execution note, AST variable-list/f-string/concat/format
  coverage in `execute_code`, quote- and `/dev/null`-aware multi-repo auto-snapshot, and `-B` /
  `PYTHONDONTWRITEBYTECODE=1` on child harness calls.
- **English unification**: removed remaining Chinese/Cantonese phrases from `SKILL.md` frontmatter and `late_snapshot`
  reason text.
- **Hygiene, installer & CI**: added root `.gitignore` (never ignoring `.agents/`); hardened `install.sh` (`PYTHON`
  override, `-B`, expanded skip lists, orphan directory pruning, `weight.py` step); made `test_sv_gate.py` clean up
  temp dirs on exit, disable `commit.gpgsign`, normalize Windows shell paths, and skip POSIX installer tests on
  Windows; added cross-platform `.github/workflows/ci.yml` (Ubuntu 3.8 & 3.12 `--meta`, macOS, Windows); added
  `sc_weight_budget` to `selftest`.
- **Docs & token headroom**: aligned Tier 2 rules (`Gate 1 or Gate 2`, 3-line short Task Card) across `SKILL.md`,
  `references/coding.md`, and `README.md`; cleaned stale `Part A` labels and updated `sv-gate/README.md` and
  `BACKTEST.md`; trimmed `SKILL.md`, `coding.md`, and `data.md` for >= 100 tokens of budget headroom.
- **Tests**: fixed `test_t33` for clean checkouts (ignore `.git`, `git init` before committing); added 6 selftest
  scenarios, meta mutants `M55`–`M60`, and plugin tests `T34`–`T40`.

`selftest` 96/96, 0/40, 129/129 scenarios; `selftest --meta`: 60/60. 37 plugin tests.

## v3.11.1

### Fixed — v3.11.0 regressions and commit-gate holes

v3.11.1 fixes v3.11.0 regressions (slimming and gate-correctness changes) and the holes found reviewing them.

- **Accurate commit set**: the plugin derives what the commit will include (`git add` in the same command,
  `commit -a`, commit pathspecs, staged files) and passes `check --commit-set`; INDEX blobs are compared, and an
  unassessable commit option fails closed to the ALL set (staged ∪ tracked dirty). Fixes `git add -A && git commit`
  and `git commit -am` bypassing `late_snapshot`.
- **`late_snapshot` message**: names both causes (pre-existing user WIP picked up by `add -A`/`commit -a`, or a
  snapshot taken after editing) and both remedies (`snapshot` before editing; `snapshot --rebase-pre`).
- **Relock comparison**: `lock` stores locked contents under `.agents/scratch/sv-lock-history/<digest>/`; `check`
  adds a `relock` check comparing stored old contents against current locked files with removal-style weakening
  detection (removed assertions/cases, added skips/escape lines). It does not claim to detect predicate rewrites.
  Fixes `snapshot --force` reopening the v3.8 deletion hole; strengthening (pure additions) passes.
- **Unborn HEAD**: `snapshot` records `head: "UNBORN"`; the plugin treats a matching UNBORN state as live (no
  churn/archives, check runs, first commit allowed), and archives it once HEAD exists.
- **`install.sh`**: README-path clone install (`SKILL_DST == HERE`) skips skill sync and installs only the plugin;
  a different `SKILL_DST` with `.git` is refused; unknown args/`--help` print usage and exit 2; `--dry-run` reports
  actions without writing; copies happen before orphan deletion; child Python runs with `-B`.
- **Plugin tests**: default to the repo harness at `../../harness/run.py` (no installed copy needed), hermetic with
  env vars unset; added coverage for P1–P5, ALL sentinel, unborn HEAD, relock, invalid state, budget, install args.
- **Auto-snapshot**: invalid state is left in place as evidence (never archived); total budget is 25 s with measured
  `ms` logged; added meta mutants M49–M54; docstrings/CHANGELOG fixed for drift.

`selftest` 96/96, 0/40, 110/110 scenarios; `selftest --meta`: 54/54. 30 plugin tests.

## v3.11.0

### Changed — gate correctness first, then less weight

- **sv-gate auto-snapshot**: a `write_file` / `patch` (or a writing `terminal` command) in a repo with no valid
  snapshot archives the old state and runs `run.py snapshot` before the write; the call is never blocked.
- **`late_snapshot` check**: staged files whose content still equals the snapshot PRE record fail `check`
  (snapshot taken after the edit); `--rebase-pre` records human edits as exempt. Unstaged pre-existing dirty
  files are not flagged.
- **`snapshot --force` no longer poisons the state**: `verify_lock` lists `lock_history` instead of failing forever.
- **execute_code**: `ast` string-literal extraction — a docstring mentioning `git commit` no longer blocks; a real
  commit runs the gate; regex fallback when the snippet is not parseable.
- **`CHECK_TIMEOUT` 25 s** (Hermes `plugins.hook_callback_timeout` default 30 s); block messages and lint-disable
  hits carry a next-step hint; `harness/run.py` drops its own `# noqa`.
- **Removed**: the SQL-answer label (`transform_llm_output` / `pre_llm_call`), receipts and `sv_run.py`
  (switched off in practice; dead weight).
- **Slimmer docs**: SKILL.md 3.7k → 2.5k tokens, each reference ≤ 1.8k (`harness/weight.py`); PowerShell 5.1
  rules moved to `references/windows.md`; Tier 2 lighter (Gate 1 or Gate 2; 0B only on core changes);
  short 3-line Task Card for Tier 2/3; `self-healing` reduced to 3 rules.
- **`install.sh`** copies the repo into the Hermes profile; `install.sh --check` reports drift.

`selftest` 96/96, 0/40, 98/98 scenarios; `selftest --meta`: 48/48. 20 plugin tests.

## v3.10.0

### Added — `hermes-plugin/sv-gate`: the harness is enforced, not just documented

Loading the skill never made an agent run the harness: across 23 loads in real use, `run.py` ran on zero deliveries
(every run was an audit of the skill itself). Rules in prose are skipped; a gate in the line is not.

- **Commit gate (`pre_tool_call`)**: a `git commit` through the terminal tool is blocked unless
  `.agents/scratch/sv-state.json` exists, its `head` equals the current `HEAD`, and `run.py check --json` exits 0.
  The block message lists each failed check and the snapshot → lock → check sequence.
- **One snapshot, one commit**: a snapshot whose `head` is behind `HEAD` belongs to an earlier task. It is renamed to
  `sv-state.<UTC stamp>.json` (never deleted) and the commit is blocked until a fresh snapshot. Without this, the first
  verified commit left the gate open for every later commit in that repo.
- `git commit` inside `execute_code` is refused (run it through the terminal so it can be checked).
- `[sv-skip: <reason>]` allows and logs to `sv-gate.jsonl`; an empty reason is blocked. Internal errors fail closed.
- **Data answers (`transform_llm_output`)**: a reply with fenced SQL and no passing receipt from this turn gets an
  "unverified" line appended. Receipts come from `sv_run.py -- <verification command>` (exit 0 only).
- 15 tests drive the hooks against real throwaway repos and the real harness, including the two-commit sequence.
- Known gaps: commits via `ssh`, `docker exec` or a wrapper script bypass the hook; unfenced SQL is not labelled.

No change to `SKILL.md` rules, `references/`, or the harness itself. Harness untouched:
`selftest` 96/96, 0/40, 98/98 scenarios; `selftest --meta`: 48/48.

## v3.9.1

### Fixed — the harness's claims about itself are now checked (issue #3)

Counts quoted in `harness/README.md` and `harness/BACKTEST.md` were typed by hand and drifted: v3.8.0 grew the corpus
by 42 cases while `BACKTEST.md` still said "one addition so far", and `selftest` stayed green.

- `sc_docs_counts` recomputes every current count the docs quote (cases, planted, controls, the per-origin split,
  scenario total, mutant score, the audit batch, `mutants/LOCK` additions, and this section's own `selftest` line)
  and fails on any mismatch or on a quoted sentence that has gone missing. Historical numbers are not checked.
- `sc_not_covered_consistent` pins the user-facing `NOT_COVERED` list to `SKILL.md`'s **Not covered** sentence and
  `README.md`'s "What it does not decide": each entry has a short key that both must name. `SKILL.md` now also names
  regex heuristics, which the report always printed. The report text and `--json` `not_covered` field are byte-identical.
- `BACKTEST.md`: the per-case table is regenerated from `backtest.py` (94 → 136 rows; the v3.8 audit cases were
  missing), and the README origin split, which added up to 115 of 136, is restated as planted / controls per origin.
- Nine meta mutants (`M40`–`M48`), one per drift kind, all killed.

`selftest` 96/96, 0/40, 90/90 scenarios; `selftest --meta`: 48/48.

## v3.9.0

### Changed — written for current models: precise trigger, load-on-demand detail, stated freedom, explicit done

Following the shared Anthropic / OpenAI skill-authoring guidance. No rule was removed: a ledger of every code span and
bold span across `SKILL.md` and `references/` is identical before and after, except one textbook Gate 2 formula
(`|f(S, P∧Q)| <= |f(S, P)|`), dropped on purpose.

- **Trigger**: the frontmatter `description` went from 331 to 107 characters and leads with the condition ("Use when a
  code or data deliverable must be proven correct before it is called done"). The task kinds it used to list now sit
  in `When to Use`, where an index that truncates descriptions cannot cut them off.
- **Progressive disclosure**: the self-healing round scoring (`V_t`, `V*`, `Sig_t`, rules (a)–(d)) moved verbatim to
  the new [references/self-healing.md](./references/self-healing.md), loaded only when a round fails; the Gate 0A
  per-task-type detail moved verbatim to `references/coding.md` / `references/data.md`, with one line per type left in
  `SKILL.md`; the per-file tiering rules moved to `references/scoped-tiering.md`.
- **Degrees of freedom**: a new section separates what must be followed exactly (harness snapshot/lock/check, Gate 0A
  proof, Gate 0B edit-revert, LOCK, HITL boundary, Tier 1) from what is judgement to be stated in the Task Card (Gate 1
  path, Gate 2 invariants, the self-healing hypothesis). Gate 2 is one line of families with one example each.
- **Done criteria**: done means `run.py check` exits 0, or every remaining hit is listed with its reason in the Task
  Card Evidence line; an unexplained hit means not done. The harness table, Procedure step 3 and the Task Card say the
  same thing.

`SKILL.md` 4374 → 3715 tokens (−15%), the always-loaded cost; the whole skill grows 10490 → 10655 tokens (+1.6%) because
detail moved rather than vanished. Harness untouched: `selftest` 96/96, 0/40, 64/64.

## v3.8.0

### Fixed — an external adversarial audit of v3.7.2 (7 high, 6 medium, 4 low findings)

State the agent could previously rewrite on its own:

- **Re-running `snapshot` erased LOCK**, and `check` treated "no LOCK" as a skip, so weakening a locked test and
  re-snapshotting passed. `snapshot` now refuses to overwrite; `--force` starts over and records the discarded LOCK
  in `lock_history` (v3.11.0 replaced the permanent-fail behaviour; v3.11.1 adds stored-content relock comparison);
  a missing LOCK fails unless `check --tier3`.
- **A dirty tracked file reverted to `HEAD` passed** when `BASE` came from `git stash create`. Every dirty tracked
  file is now recorded (`PRE_DIRTY`); reverting or deleting it fails `worktree`.
- **`git stash create` failing (`git add -N`, unmerged paths) gave `BASE=N/A`**: the whole repo scanned as new
  (false alarms) and deleted asserts went unseen. It now falls back to `HEAD` plus the dirty files' hashes; only an
  unborn `HEAD` uses the empty tree.
- **Committing the manifest in-task self-approved or narrowed Tier 1, and templates had no check at all.** Every file
  under `.agents/verification-templates/` is fingerprinted at snapshot; any add/remove/change fails `manifest`, and
  approval only counts if it held at snapshot.
- **`check --base <rev>` let the agent pick its own baseline.** A `--base` different from the snapshot `BASE` fails.
- **`conftest.py` was not locked**, so a fixture could swap the frozen input behind a locked test. `lock` now adds
  every `conftest.py` up to the root plus root `pytest.ini` / `jest.config.*` / `vitest.config.*` (`--no-auto`).
- `snapshot --rebase-pre` re-records pre-change state after a human edits during an approval wait, keeping LOCK.
- `--json` output is ASCII-escaped, so a cp950 / PowerShell 5.1 capture cannot mangle non-ASCII paths.

Scanner coverage (corpus 73 → 96 planted defects, 21 → 40 clean controls, still 100% / 0 false alarms):

- New: test files renamed out of collection, `__test__ = False`, `collect_ignore`, `addopts --deselect`,
  `//go:build ignore`, `#[cfg(any())]`, `|| true` in npm scripts, `continue-on-error: true`, `typeCheckingMode off`,
  ruff `ignore = ["ALL"]`, `fail_under = 0`, aliased `@m.skip` / `@ut.skip`, `fit(`/`fdescribe(`, `it.only.each(`,
  `test.concurrent.skip(`, `assert 1`, `assertEqual(r, r)`, `# doctest: +SKIP`, `cast('Any', x)`,
  `assumeTrue(false)`.
- Narrowed false alarms: Django `.only(`, Rust `.expect(` in production code, an `assert` replaced by `raise`, tests
  reordered within a file, asserts extracted into a helper file, `"strict": false` in a JSON fixture, a variable named
  `xfail`, a bare `skip()` call. Config rules now only apply to files where the setting takes effect.
- Non-UTF-8 source: a PEP 263 coding cookie is honoured (a cp950 `'成功'` no longer swallows the next line); a file
  with no cookie that is not UTF-8/UTF-16 is listed as `skipped_undecodable` instead of decoded lossily.
- `backtest.py` reports the audit cases as their own group; against the v3.7.2 harness the extended corpus scores
  73 / 96 caught and 8 / 40 false alarms.

Text:

- Self-healing: per-round rules now have a fixed order (beating `V*` wins; a stage drop always counts as a stall
  whatever its error text, which re-closes the `S=3→1→3` loop the v3.5.1 fix intended to close; round 3 still red is
  circuit-breaker (4)).
- Gate 0A: "semantic Red" means a failure raised by the acceptance itself (pytest `Failed: DID NOT RAISE` counts);
  in-place performance work splits into a passing equivalence part and a red speed-up part; a data positive control
  goes into the verifier's own input; weak acceptance found at 0B is re-locked and must kill the surviving mutant;
  removal, dependency upgrades, mixed bugfix + refactor and flaky bugs have a stated shape.
- Replay may take fixed arguments (0 *interactive* args); `;` is allowed, `&&` is not; the PowerShell encoding line is
  session setup; the 7-day window is one weekly cycle (14 days for weekly-seasonality claims, 28 for the
  same-weekday check).
- `references/manual-fallback.md`: the LOCK one-liner regained `sys.stdout.reconfigure` (lost in v3.6.0), and the
  stash-failed `BASE` rule matches the harness.

`selftest`: 96/96, 0/40, 64/64 scenarios; `selftest --meta`: 39/39 mutants killed (M21–M39 are new, one per hole).
Not fixed: assertion weakening to `is not None` (too common legitimately).

## v3.7.2

### Fixed — the numbers the harness quotes about itself are now the numbers it has

- `harness/BACKTEST.md` claimed `19 / 19` harness mutants; the suite has had 20 since `M20` was added, and the
  meta section now names `M20` (the hand-bumped version constant behind the v3.7.1 bug) and says why the meta copy
  carries `SKILL.md`/`CHANGELOG.md`.
- The speed section quoted a single `1.6x`. Re-measured on a second Linux host: **665 vs 474 ms = 1.4x** on the
  400-file case. The ratio is host-dependent (cores, filesystem, git version), so the text now states both machines
  and the honest range **1.4x–1.6x**, and says to re-run `bench.py` before quoting a figure elsewhere. The 60-file
  row was not re-measured and is marked as such.
- `harness/README.md` counts follow the suite: 26 scenarios (was 23), 20/20 mutants (was 19/19).

### Known gap (tracked, not fixed here)

Counts, the `NOT_COVERED` list and the exit-code text are still hand-maintained prose; nothing in the suite fails when
they drift. Tracked in issue #3 with the intended fix (derive the counts, one meta mutant per claim).

## v3.7.1

### Fixed — the harness reported a stale version in every report

- `harness/run.py` carried `VERSION = "3.6.0"` as a hand-bumped constant, and the v3.7.0 weight-only
  release never touched that line, so `run.py --version` and the `harness` field of every
  `check --json` report claimed 3.6.0 while the skill was 3.7.0. Any audit trail built on that field
  recorded the wrong harness.
- `VERSION` now comes from the skill's own `SKILL.md` frontmatter (`version:`), read relative to the
  harness, so a release bump moves both at once. A harness copied somewhere without a `SKILL.md`
  reports `unversioned` instead of guessing a number.
- `selftest` gains `sc_version_matches_skill_md`, which fails when `run.py` and `SKILL.md` disagree,
  and reports a skip (not a pass) when no `SKILL.md` sits beside the harness.

## v3.6.0

### Changed — the decidable checks are now an executable harness, not prose

- New [harness/](./harness/README.md): `run.py snapshot` (BASE / PRE_STATUS / PRE_HASHES, scratch exclude),
  `run.py lock` (raw-byte LOCK digest), `run.py check` (LOCK, pre-existing user files, blast radius, added escape
  hatches, net-removed assertions, manifest vs `HEAD` + direct Tier 1 files) and `run.py selftest`. Exit `0`/`1`/`2`,
  `--json` report, Python 3.8+ stdlib only. Every report lists what it does **not** cover.
- `SKILL.md`, `references/coding.md`, `references/data.md` and `references/scoped-tiering.md` now call the harness
  instead of carrying the commands. The three anti-cheat one-liners (about 6,600 characters) are gone from
  `coding.md`; it shrank from 22.7k to about 15.8k characters. The judgement prose (Gate 0A task types, Gate 0B,
  Gates 1–3, self-healing, HITL) is unchanged. New [references/manual-fallback.md](./references/manual-fallback.md)
  holds the by-hand snapshot/LOCK/manifest steps for installs without the harness.
- weight: 16106 → 9996 tokens

### Added — a locked defect corpus, so "does it catch anything" is a number

- [harness/mutants/cases.py](./harness/mutants/cases.py): 94 cases (73 planted defects, 21 clean controls), locked by
  hash in `mutants/LOCK` before any check was written. 44 come from defects this CHANGELOG records; 29 were found
  while building the harness. One case (A44, `@ts-nocheck`) was added after review, logged with its reason.
- `selftest`: corpus plus 23 end-to-end scenarios (LOCK under `autocrlf`, dirty worktree with stash BASE, unborn HEAD,
  manifest HEAD-vs-BASE and staged/untracked/TODO states, the full CLI loop) in about 2 s.
- `selftest --meta`: 19 harness mutants re-introduce historical defects into a copy of the harness; all are killed.
  One equivalent mutant (dropping `core.quotepath=false`, harmless because every path-carrying call uses `-z`) is
  documented and not counted.
- `backtest.py` replays every published one-liner version over the corpus; `bench.py` times old vs new.

### Fixed — scanner quality (measured in [harness/BACKTEST.md](./harness/BACKTEST.md))

- Whole-file, per-language tokenising replaces the line-level stripper: no more false alarms from multi-line
  docstrings, `/* */` blocks, template literals or strings that mention a directive; TypeScript `#private` fields and
  Python `//` floor division no longer hide code from the scan.
- New rules: Mocha `this.skip()`, `SkipTest`, JUnit `@Disabled`/`@Ignore`, xUnit `Skip =`, `cast(Any, ...)`,
  `# mypy: ignore-errors`, `pylint: disable`, `# nosec`, `// NOLINT`, `@SuppressWarnings`/`@Suppress`,
  `#pragma warning disable`, rubocop/swiftlint/deno-lint disables, config weakening (`"strict": false`,
  `"noImplicitAny": false`, `ignore_errors = True`), `assertTrue(True)`, `pragma: no branch`; removed `Assert.*`,
  `debug_assert!` and `pytest.raises` now count as removed assertions; `expect(` needs a word boundary.
- A test file moved without `git add` is paired with its new copy instead of counted as deleted assertions.
- Prose files (`.md`, `.rst`, `.txt`) are skipped and listed; `--include-docs` scans them.
- Result on the corpus: v3.5.1 caught 47/73 with 8/21 false alarms; v3.6 catches 73/73 with 0/21. On the 44
  CHANGELOG-derived cases both score 44/44; the whole gain is on the 29 self-authored cases.

### Faster

- One `git diff` instead of two, `ls-files` overlapped with it, blobs fetched and files read only when their patch
  lines can match a rule, each file split and tokenised once, worktree root found without a `git` process.
  Median `check` vs the three v3.5.1 scans: 615 vs 962 ms (400 files, 200 changed) and 243 vs 402 ms (60 files,
  5 changed), while also checking LOCK, PRE_HASHES and the manifest.

### Known limits

- Corpus and rules share an author; no real delivery has been scanned yet, so the false-alarm rate on real diffs is
  unknown. Collect it per `check` run before quoting one.
- Still regex rules over tokenised lines, not a parser. Gate 0B mutation is still manual.

## v3.5.1

### Fixed — dirty-worktree manifest bypass, untracked `PRE_STATUS` protection, and `git stash create` edge cases

- `tier1-scope.md` is now verified against `HEAD` (`git diff --exit-code HEAD` and `git diff --cached --exit-code`), never `<BASE>`: a dirty worktree's pre-existing uncommitted edit to `tier1-scope.md` can no longer be absorbed into `git stash create` and silently self-approve or narrow scope.
- Procedure Step 1 now snapshots `PRE_STATUS` (`git -c core.quotepath=false status --porcelain -uall`), `PRE_HASHES`, and `BASE` **before** validating the manifest and setting tiers.
- Added `PRE_HASHES` for pre-existing untracked files (`git stash create` never snapshots untracked files, so status-only comparison missed content overwrites), plus a `BASE=N/A` + `PRE_HASHES` fallback when `HEAD` is unborn or `git stash create` fails on `git add -N` / unmerged index entries.
- In [references/scoped-tiering.md](./references/scoped-tiering.md), `git grep` now omits `-w` on path, dotted, key, topic, or punctuation-terminated handles (e.g. `billing:lock:`) and quotes `-e "<handle>"` / `"<manifest prefix>"` so PowerShell 5.1 never treats `@scope/pkg` as splatting.

### Fixed — Gate 0A/0B structural refactors, Tier 2 stub sensitivity, Python `.pyc` cache collisions, and data snapshot split

- Structural refactors (moving modules, renaming symbols, changing signatures without compatibility re-exports) now resolve old→new dynamically via `importlib` inside the locked test or verify against a locked pre-move golden fixture, eliminating the Gate 0A `PASS` vs immutable `LOCK` deadlock.
- When Gate 0A relies on `NotImplementedError` stubs or a `PASS` baseline, Gate 0B now requires `>= 1` mutation per new/refactored function or acceptance requirement even on Tier 2, closing the stub-sensitivity vacuum.
- Added Python bytecode hygiene (`PYTHONDONTWRITEBYTECODE=1` / `python -B` from the first run, or removing `__pycache__` around mutations) so Python's 1-second integer `mtime` + byte-length `.pyc` header never loads stale bytecode on sub-second same-length mutations (`>` → `<`, `+` → `-`).
- [references/data.md](./references/data.md) now cleanly separates `--input-snapshot` (frozen upstream input), `--baseline` (frozen pre-change baseline), and the live query/DAG under test so Gate 0B mutations never pass by reading a static output file.

### Fixed — self-healing high-water vector `V* = (S*, −E*)` across `S = 1..5`

- Replaced cross-stage raw `E_t >= E_{t-1}` comparison in Circuit-breaker #1 with strict lexicographic high-water tracking `V* = (S*, −E*) = max_{0 <= k < t} (S_k, −E_k)`: stage drops (`S_t < S*`) now count as stalls (closing the `S=3, E=5 → S=1, E=1 → S=3, E=10` build-break reset loop), while genuine recovery back toward `S*` no longer false-aborts.
- Extended `S_t` to cover `S = 4` (existing regression) and `S = 5` (Gate 0B / replay / anti-cheat & blast radius), generalised `Sig_t` across all 5 stages, and aligned Check 4 (Regression) before Check 5 (Gate 0B + scans) in both `SKILL.md` and `references/coding.md`.

### Fixed — anti-cheat scanner non-ASCII `quotepath`, UTF-16LE evasion, prose/code false positives, and missed cheats

- Added `-c core.quotepath=false` and `ls-files -z` so non-ASCII (e.g. Traditional Chinese) filenames are never skipped in Scan 2 or misattributed to the preceding ASCII file in Scan 1.
- Added UTF-16 BOM (`FF FE` / `FE FF`) decoding across Scans 1, 2, and 3 so PowerShell 5.1 `>` / `Out-File` files are scanned instead of ignored as binary.
- Split code-token checks (`as any`, `as unknown as`, `<any>`, `assert True`, `expect(true).toBe(true)`) behind a single-pass string/comment stripper `sc`, catching `as any[]`, `a as any - b`, `as any satisfies`, etc. without false-positiving on English prose/comments; scoped comment/skip patterns (`# type: ignore`, `# ruff: noqa`, `# flake8: noqa`, `//lint:ignore`, `@unittest.expectedFailure`, `.failing(`, `.fixme(`, Go `t.SkipNow`/`t.Skipf`, Rust `#[ignore = "..."]`/`#[expect(`/`#[cfg_attr(..., allow(...))]`) without false-positiving on `.skip(offset)` or YAML `mismatch_type: ignore`.
- Upgraded Scan 3 to per-hunk net removed-assertion counting across `assert`, `assert_*`, `unittest` camelCase `self.assert*`, `expect(`, `.should`, Jest matchers, and Go `require`/`t.Fatal`, allowing in-place assertion strengthening while catching deleted multi-line matchers.

### Fixed — cross-platform portability and cross-file consistency

- Switched `git hash-object` to `--no-filters` so `core.autocrlf=true` cannot hide `LF ↔ CRLF` file changes during Gate 0B revert checks.
- Updated `.git/info/exclude` setup to write `**/.agents/scratch/` (working in monorepo subdirectories) while safely decoding existing UTF-16 or UTF-8-BOM exclude files; added `sys.stdout.reconfigure(encoding='utf-8', errors='replace')` to the without-git `LOCK` one-liner for `cp950` hosts; clarified `LOCK=N/A` when the entire task is Tier 3; and fixed [README.md](./README.md) De Morgan `or`, Quickstart domain checks, and single-line `git clone`.

## v3.5.0

### Added — path-scoped tiering (one diff, several tiers)

- A human-approved manifest, `.agents/verification-templates/tier1-scope.md`, lets a task tier each changed file on
  its own. Manifest paths are Tier 1, and so is everything Tier 1 code calls or reads, directly or through other
  files. The rest of the diff takes Tier 2 or Tier 3.
- **The boundary is the human's.** Without an approved manifest (`Approved-by: TODO`, missing, untracked, or changed
  against `BASE`) the whole task takes the highest tier any part of it reaches. The manifest only adds Tier 1 scope:
  a file that fits the Tier 1 row by its own nature is Tier 1 whether listed or not.
- **Doubt escalates.** Dynamic imports, reflection, config-driven dispatch, shared tables or queues, generated code
  and an unfinished walk all resolve to Tier 1.
- Static checks, the full regression run, the anti-cheat scans, the blast-radius check and `LOCK` still cover the
  whole diff at every tier.
- New [references/scoped-tiering.md](./references/scoped-tiering.md): manifest format, the dependency walk
  (`git grep --untracked -l -w -F -e <handle> -- <manifest prefix>`), the doubt list, per-part gates, Task Card
  evidence and a worked example. The Task Card gains an optional `Scope` line.

### Known limits

- The dependency walk is a text search, not a call graph. It is built to over-escalate; the cost of a miss is why
  unresolved cases go up, never down.
- The time saved is not measured. It depends on how much of a diff sits outside the Tier 1 boundary.

## v3.4.3

### Fixed — anti-cheat scan missed the `as any as X` double cast

- v3.4.2's delimiter lookahead `\bas\s+any\b(?=\s*(?:[).,;\]}:|&?+<>=]|//|/\*|\Z))` stops at ` as `, so a legitimate
  TypeScript double cast (`const x = y as any as Foo;`) was silently ignored by Scans 1 and 2. The follow-set now includes
  `as\b`, which restores that hit without reopening the English-prose false positive v3.4.2 fixed
  (`// handle input such as any file type` still exits 0). Closes #1.

### Changed — documented the scan's real nature

- The notes under the scan block now state plainly that the `as any` check is a **regex heuristic, not a parser**: it
  covers single casts and `as any as X` chains, but cannot reason about syntax, so any `as any` in a diff stays a
  manual-review flag. This is the stopping rule for regex tuning — further precision needs AST-based checks
  (TypeScript compiler API / `tree-sitter`), not another pattern iteration.

## v3.4.2

### Fixed — anti-cheat `as any` prose false positive and Scan 2 missing-path fail-closed check

- **Narrowed `as any` lookahead**: replaced bare `\bas\s+any\b` in Scans 1 and 2 with
  `\bas\s+any\b(?=\s*(?:[).,;\]}:|&?+<>=]|//|/\*|\Z))` (using `\Z` instead of `$` to avoid shell variable expansion inside
  double quotes), eliminating false positives on English comments such as `// handle input such as any file type` while
  still catching every TypeScript `as any` expression context (delimiters, operators, inline comments, and line ends).
- **Fail-closed missing-path check in Scan 2**: passing a non-existent or mistyped file/directory path now prints
  `path not found: <path>` and exits with code `2` instead of silently skipping the path and exiting `0`.

## v3.4.1

### Fixed — Gate 0A task-type coverage and Gate 0B dirty-repo safety

- **Gate 0A now separates four pre-lock behaviours**: bugfixes (reproduction exits `!= 0`), **new code features**
  (minimal stub/signature → clean collection and semantic Red; sensitivity proven at 0B rather than requiring impossible
  pre-implementation negative controls), **refactors / performance** (equivalence/oracle tests must PASS on existing
  code as baseline), and **data / audit verifiers** (positive + negative controls).
- **Dirty-repo safeguards tightened**: `PRE_STATUS` and blast-radius checks now pass `-uall`
  (`git status --porcelain -uall`) so untracked subdirectories cannot hide stray files, clarify that `git stash create`
  returns empty when only untracked files exist, and explicitly forbid `git checkout` / `git restore` when reverting a
  1-line Gate 0B mutation on uncommitted work.
- **Template header standardised**: `.agents/verification-templates/` templates now specify an `Approved-by:` field
  (`TODO` until approved) so automated `!= TODO` checks are deterministic.

### Fixed — anti-cheat scanner false positives, missed escape hatches, and Windows `cp950` stdout

- Added word boundaries (`\bas\s+any\b`, `\bxfail\b`, and Scan 3's `\.should\b`) so English comments/assertions
  containing `"has any"`, `"was any"`, `txfail_count`, or prose `"should"` no longer trigger false alarms.
- Added `\bas\s+unknown\s+as\b`, `pyright:\s*ignore`, `//\s*nolint`, and crate-level `#\x21?\[allow\(` (using `\x21` so
  interactive Bash `set -H` never trips history expansion); fixed `+++ ` diff-header matching so added `++counter` lines
  are not skipped; added `sys.stdout.reconfigure(encoding='utf-8', errors='replace')` across all three scans to prevent
  `cp950` `UnicodeEncodeError` on Windows; and made Scan 2 expand untracked directories, skip binaries, and default to
  `git ls-files --others --exclude-standard`.

### Fixed — progress-vector loop exploit, paired benchmark statistics, and cross-file sync

- **High-water stage `S*`**: self-healing now compares `S_t` against `S* = max_{k < t} S_k` (blocking `S=3 → S=1 → S=3`
  build-break/unbreak stall-counter resets), anchors `Sig_t` on the locked test/step rather than shifting implementation
  line numbers, and clarifies the `old LOCK → new LOCK` exception when a Gate 0B mutant survives on non-dead code.
- **Paired `AB / BA` benchmarking & sub-linear batching**: constant-factor benchmarks now evaluate paired relative
  speedup `d_i = (T_old,i - T_new,i) / T_old,i` (`p25(d_i) > 0` and `median(d_i) > max(IQR(d_i), 5%)`) so thermal drift
  actually cancels out, and asymptotic rules now include `O(1)` / `O(log N)` (`alpha <= 0.25`) with fixed `K`-call batch
  timing (`>= 10ms` per trial).
- Synced `references/data.md` (0A/0B split + `PRE_STATUS` Task Card skeleton), `SKILL.md` (ASCII parentheses in
  frontmatter, Tier 2 table), and `README.md` (fixed Quickstart 0B `PASS → FAIL` direction).

## v3.4.0

### Fixed — gate timing was wrong in v3.3

- **Gate 0 split into 0A / 0B.** v3.3 asked for a Mutation Check inside the same step that writes the reproduction test,
  i.e. while the suite is still Red. Mutating a Red state leaves it Red: the check carries zero information. 0A now
  writes every acceptance test (Gates 0/1/2) in one pass, proves it fails, and locks the fingerprint; 0B mutates only
  after the suite is green.
- **No more lock collisions.** Because Gates 1 and 2 tests are written inside 0A, adding an oracle or a property test
  later can no longer invalidate `LOCK` — which in v3.3 pushed those tests into throwaway scratch files.

### Fixed — self-healing stopped too eagerly

- The circuit-breaker no longer uses a scalar failure count (`E_t >= E_{t-1}`). A single-test run has `E_t ≡ 1` forever,
  and stage advancement (compile error → type errors → assertion errors) makes the count *grow* while the work is
  genuinely converging. Convergence is now measured with a lexicographic progress vector
  `V_t = (stage S_t, −failures E_t, fingerprint Sig_t)`, and a stall is only declared within the same stage on the same
  error fingerprint.

### Fixed — dirty worktrees and scan blind spots

- **`PRE_STATUS` + `git stash create` baseline.** `BASE` is now a snapshot of the worktree as found (`git stash create`,
  with `HEAD` as the fallback), so `git diff --stat BASE` shows only the agent's own changes and nothing invites
  `git checkout --` / `git clean` on the user's uncommitted work.
- **Anti-cheat scans rewritten in Python.** `git diff -G` matched deleted lines too (removing old `# type: ignore`
  false-positived) and missed modern escape hatches. Scans now read only added lines, cover `@ts-expect-error`,
  `.todo(`, `biome-ignore`, `pragma: no cover`, Rust `#[ignore]` / `#[allow(`, and run the same regex over new untracked
  files.
- **Added a deleted-assertion scan.** An added-lines-only scan is blind to a quietly removed `assert`; the third scan
  counts removed assertion lines and must come back zero or explained. (This one is not in v3.3 at all.)

### Fixed — portability

- The `.git/info/exclude` one-liner now pins `encoding='utf-8'` on `read_text`/`write_text`; on Traditional-Chinese
  Windows (`cp950`) the old version raised `UnicodeDecodeError` on any non-Big5 character.
- Typo fixed in the organisation-conventions bullet. Convention skills are discovered by the `*-conventions` name suffix,
  and an approved template is only auto-used when its approver field is not `TODO`.

### Added

- **Stateful property-based testing** for state machines (illegal transitions must fail closed with zero state
  mutation), plus a `Hypothesis` `database=None` note so `.hypothesis/` stops polluting the worktree.
- **Cross-layer contract parity**: consumer fixtures must come from the producer's machine-readable schema
  (`S_producer ⊆ S_consumer`), not hand-written mock JSON.
- **Log-slope complexity check** `alpha = log10(T(10N)/T(N))` with the `[0.85, 1.30]` band, replacing the brittle
  "ratio ≈ 10" rule that cache-hierarchy spill and `N log N` routinely break.
- **Interleaved benchmarking** (`old → new → old → new`, IQRs must not overlap) to defeat thermal throttling.
- README quickstart with a filled Task Card, plus an explicit "when NOT to use / what it costs" section.

## v3.3.1

- Content-hash acceptance lock (`LOCK`), the `PRE` hash after reverting a mutation, `.agents/scratch/` isolation through
  `.git/info/exclude`, cross-platform replay command rules, blast-radius double check, anti-reward-hacking red lines,
  the six data traps, and number provenance tagging (`[read]` / `[computed]` / `[estimated ± error]`).
