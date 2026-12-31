# sv-gate

Structural gate for the `scientific-verification` skill. The skill ships a harness
(`harness/run.py snapshot|lock|check`); sv-gate makes the agent unable to skip it.

## Commit gate (`pre_tool_call`)

A `terminal` command that really runs `git commit` is allowed only when **this task** has a live
snapshot, that snapshot's `head` still equals `git rev-parse HEAD` (or is `UNBORN` while HEAD is
still empty), and the harness `check --json --commit-set` passes. The plugin derives the files the
commit will include (`git add` in the same command, `commit -a`, pathspecs, or the staged index),
passes `paths`, `all`, `index`, and `objects` in `commit-set.json`, and fails closed to staged ∪
tracked dirty paths when the commit cannot be assessed. The harness verifies staged/simulated index
blobs across `lock`, `scan_added`, `scan_removed`, `manifest`, and `late_snapshot`. `git push` is
not gated: the code it ships was already gated at commit.

The shell parser is quote- and subshell-aware (`'...'`, `"..."`, `$(...)`, backticks, `(...)`, and
`sh/bash/zsh/dash -c`), tracks sequential `cd`/`pushd`/`popd` plus static local variables and `$HOME`,
and resolves repo paths in order: `git -C <dir>`, last `cd <dir>`, `args["workdir"]`. No repo at
all → blocked ("cannot tell which repo"). Dynamic/unexpanded paths, missing directories, or repos
created in the same shell line (`git init`/`git clone`) fail closed (blocked). Existing non-git
directories → allowed. `git log --grep commit` and friends are not commits.

Snapshot lifecycle — one snapshot covers exactly one commit:

| state of `<repo>/.agents/scratch/sv-state.json` | verdict |
| --- | --- |
| missing | block — "no active snapshot for this task", harness not run |
| `head` != `HEAD` (HEAD exists) | rename to `sv-state.<UTC yyyymmddTHHMMSS>.json`, log `stale-archived`, block ("belongs to an earlier commit") |
| unreadable / no `head` | block, file left in place (evidence); never renamed away |
| `head` == `HEAD`, or `head` is `UNBORN` and HEAD is still empty | run `check --json --commit-set`; exit 0 → allow, anything else → block listing each failed check's name + reason |

After a verified commit the snapshot no longer matches HEAD, so the next task must snapshot again
(`run.py snapshot` also auto-archives a valid stale snapshot from an earlier commit). Pure Tier 3
tasks use `run.py lock --tier3` (or `snapshot --tier3`) without needing `[sv-skip]`.

Auto-snapshot: before a `write_file` / `patch` (or a `terminal` command that writes: unquoted `>`
excluding `/dev/null`, `sed -i`, `tee`, `cp`, `mv`, `rm`, `touch`, `mkdir`, `rmdir`, `patch`,
`install`, `truncate`, `git apply/checkout/restore/stash/rm/mv/revert/cherry-pick/merge/rebase/reset/am/clean`)
lands in one or more repos with no live snapshot (missing state, or `head != HEAD` once HEAD exists),
the gate archives any stale readable state (never deletes it), runs `python -B ... run.py snapshot`
for each targeted repo, and logs `result: "auto-snapshot"`. An unreadable / invalid state is left
in place and is never archived. A matching `UNBORN` state is live while HEAD is still empty, so later
writes do not re-snapshot. The whole auto-snapshot path is bounded by `AUTO_SNAPSHOT_BUDGET` (25 s).
The tool call is never blocked; a failed or timed-out snapshot is logged with its exit code and the
call still proceeds. Repeated writes with a live snapshot do nothing.

Escape hatches:

- `[sv-skip: <reason>]` anywhere in the command — allowed, logged. An empty reason is blocked.
- `$HERMES_HOME/sv-gate.json` → `{"exempt_repos": ["/abs/path", ...]}` — allowed, logged.

## Fast mode (`fast_repos`, v5.0.0)

Opt non-deploying dev repos (e.g. Next.js or static web repos) into stateless anti-cheat checks on commit without auto-snapshotting:

- Configure `"fast_repos": ["/abs/path/to/repo"]` in `$HERMES_HOME/sv-gate.json` or env var `SV_FAST_REPOS` (OS path-separator delimited). Paths are normalized with `realpath` + `normcase` (cross-platform macOS/Windows safe).
- `_auto_snapshot` skips `fast_repos` (zero `.agents/scratch/sv-state.json` churn).
- On `git commit`, `sv-gate` runs `run.py scan --json --commit-set`: clean → `fast-pass`, anti-cheat hits → `fast-blocked`, high-risk paths (`auth`, `billing`, `migrations`, `.github/workflows/`, approved `tier1-scope.md`) → `fast-escalated` (requiring Strict).
- If a Strict `LOCK` already exists in the repo, `sv-gate` falls through cleanly to the full Strict gate.

`execute_code` is covered by parsing the Python with `ast`: string literals (docstrings excluded),
single-assignment constant variables, f-strings, `+`/`%`/`.format()` expressions, and command
lists/tuples (preserving non-constant elements as dynamic placeholders so `subprocess.run(["git",
"-C", repo, "commit", ...])` fails closed instead of slipping through) are fed to the same command
parser. A docstring or prose string naming `git commit` is allowed. Non-Python code that `ast`
cannot parse falls back to the regex blanket refusal ("run git commit through the terminal tool");
a `[sv-skip: reason]` in the code still allows and logs it.

Every blocked commit message includes the next-step commands (`snapshot` → `lock` / `lock --tier3`
→ `check` → separate `git commit` call) and the `[sv-skip: <reason>]` escape; chaining `snapshot`
or `lock` with `&& git commit` adds a note explaining that `sv-gate` checks state before execution.
Lint-disable scan hits carry a hint (put `sys.path.insert(...)` before the imports so `# noqa: E402`
is not needed). Child Python invocations always pass `-B` and `PYTHONDONTWRITEBYTECODE=1`.

Every internal error blocks (fail closed). Each verdict appends one JSON line to
`$HERMES_HOME/logs/sv-gate.jsonl`: `{ts, session_id, repo, command, result, via, reason?, old_head?,
current_head?, exit?, ms?, archived?}`.

## Timeout

`CHECK_TIMEOUT = 25` seconds is the budget for the harness `check` subprocess. Auto-snapshot uses
`AUTO_SNAPSHOT_BUDGET = 25` seconds for repo lookup, HEAD compare, and `snapshot` together. Hermes bounds
`pre_tool_call` hooks by `plugins.hook_callback_timeout` (default **30 s**) and fails closed when a callback
exceeds it, so keep both budgets below that hook timeout — if you raise the hook timeout, raise them
with it (e.g. set `plugins.hook_callback_timeout: 60` in `config.yaml` before raising `CHECK_TIMEOUT`).

## Install

Copy this directory to `$HERMES_HOME/plugins/sv-gate/`, add `sv-gate` to `plugins.enabled` in
`config.yaml`, and reload the gateway.

## Env overrides

`$HERMES_HOME` defaults to `~/.hermes`.

| var | default |
| --- | --- |
| `SV_GATE_HARNESS` | `$HERMES_HOME/skills/productivity/scientific-verification/harness/run.py` |
| `SV_GATE_LOG` | `$HERMES_HOME/logs/sv-gate.jsonl` |
| `SV_GATE_CONFIG` | `$HERMES_HOME/sv-gate.json` |

## Tests

```
cd <this directory> && python3 -B -m unittest -v tests/test_sv_gate.py
```

They call the hook functions directly, each against its own throwaway repo under
`$SV_GATE_TEST_SCRATCH` (or a fresh system temp dir removed automatically on exit) and the real
harness. From a skill-repo clone the default is `../../harness/run.py` next to the plugin
(`SV_GATE_TEST_HARNESS` is not required). An installed plugin copy uses `$SV_GATE_TEST_HARNESS`
when that repo-relative path is absent.

Known gaps: `ssh host git …`, `docker exec … git …`, commits made inside a shell script, and
`source`/`.` still bypass the gate (`execute_code` is covered). `git merge`, `cherry-pick`,
`rebase`, `am`, and `pull` produce commits but are not gated (they move existing commits or apply
external patches). State-file protection is best effort; the real fallback is `late_snapshot`
together with the Task Card `LOCK` digest.
