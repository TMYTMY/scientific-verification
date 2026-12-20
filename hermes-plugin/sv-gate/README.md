# sv-gate

Structural gate for the `scientific-verification` skill. The skill ships a harness
(`harness/run.py snapshot|lock|check`); sv-gate makes the agent unable to skip it.

## Part A — commit gate (`pre_tool_call`)

A `terminal` command that really runs `git commit` is allowed only when **this task** has a live
snapshot, that snapshot's `head` still equals `git rev-parse HEAD` (or is `UNBORN` while HEAD is
still empty), and the harness `check --json --commit-set` passes. The plugin derives the files the
commit will include (`git add` in the same command, `commit -a`, pathspecs, or the staged index)
and fails closed to staged ∪ tracked dirty paths when the commit cannot be assessed. `git push` is
not gated: the code it ships was already gated at commit.

The repo is resolved in this order: `git -C <dir>`, the last `cd <dir>` before the git call,
`args["workdir"]`. No repo at all → blocked ("cannot tell which repo"). Not a git repo → allowed.
`git log --grep commit` and friends are not commits.

Snapshot lifecycle — one snapshot covers exactly one commit:

| state of `<repo>/.agents/scratch/sv-state.json` | verdict |
| --- | --- |
| missing | block — "no active snapshot for this task", harness not run |
| `head` != `HEAD` (HEAD exists) | rename to `sv-state.<UTC yyyymmddTHHMMSS>.json`, log `stale-archived`, block ("belongs to an earlier commit") |
| unreadable / no `head` | block, file left in place (evidence); never renamed away |
| `head` == `HEAD`, or `head` is `UNBORN` and HEAD is still empty | run `check --json --commit-set`; exit 0 → allow, anything else → block listing each failed check's name + reason |

After a verified commit the snapshot no longer matches HEAD, so the next task must snapshot again.

Auto-snapshot: before a `write_file` / `patch` (or a `terminal` command that writes: `>`, `sed -i`, `tee`,
`cp`, `mv`, `rm`, `git apply/checkout/restore/stash`) lands in a repo with no live snapshot (missing state, or
`head != HEAD` once HEAD exists), the gate archives a stale readable state (never deletes it), runs
`run.py snapshot`, and logs `result: "auto-snapshot"`. An unreadable / invalid state is left in place and is
never archived. A matching `UNBORN` state is live while HEAD is still empty, so later writes do not
re-snapshot. The whole auto-snapshot path is bounded by `AUTO_SNAPSHOT_BUDGET` (25 s). The tool call is never
blocked; a failed or timed-out snapshot is logged with its exit code and the call still proceeds. Repeated
writes with a live snapshot do nothing.

Escape hatches:

- `[sv-skip: <reason>]` anywhere in the command — allowed, logged. An empty reason is blocked.
- `$HERMES_HOME/sv-gate.json` → `{"exempt_repos": ["/abs/path", ...]}` — allowed, logged.

`execute_code` is covered by parsing the Python with `ast`: every string literal (docstrings excluded) and
string list/tuple (e.g. `subprocess.run(["git", "commit", ...])`) is fed to the same command parser, and only a
real `git commit` runs the real commit gate whatever repo the string names. A docstring or prose string naming
`git commit` is allowed. Non-Python code that `ast` cannot parse falls back to the old regex blanket refusal
("run git commit through the terminal tool"); a `[sv-skip: reason]` in the code still allows and logs it.

Every blocked commit message includes the next-step commands (`snapshot` → `lock` → `check`) and the
`[sv-skip: <reason>]` escape. Lint-disable scan hits carry a hint (put `sys.path.insert(...)` before the imports
so `# noqa: E402` is not needed).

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
cd <this directory> && python3 -m unittest -v tests/test_sv_gate.py
```

They call the hook functions directly, each against its own throwaway repo under
`$SV_GATE_TEST_SCRATCH` (default: a fresh system temp dir; nothing is deleted) and the real
harness. From a skill-repo clone the default is `../../harness/run.py` next to the plugin
(`SV_GATE_TEST_HARNESS` is not required). An installed plugin copy uses `$SV_GATE_TEST_HARNESS`
when that repo-relative path is absent.

Known gaps: `ssh host git …`, `docker exec … git …` and a commit made inside a shell script still
bypass the gate (`execute_code` is covered).
