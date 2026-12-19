# sv-gate

Structural gate for the `scientific-verification` skill. The skill ships a harness
(`harness/run.py snapshot|lock|check`); sv-gate makes the agent unable to skip it.

## Part A — commit gate (`pre_tool_call`)

A `terminal` command that really runs `git commit` is allowed only when **this task** has a live
snapshot, that snapshot's `head` still equals `git rev-parse HEAD`, and the harness `check`
passes. `git push` is not gated: the code it ships was already gated at commit.

The repo is resolved in this order: `git -C <dir>`, the last `cd <dir>` before the git call,
`args["workdir"]`. No repo at all → blocked ("cannot tell which repo"). Not a git repo → allowed.
`git log --grep commit` and friends are not commits.

Snapshot lifecycle — one snapshot covers exactly one commit:

| state of `<repo>/.agents/scratch/sv-state.json` | verdict |
| --- | --- |
| missing | block — "no active snapshot for this task", harness not run |
| `head` != `HEAD` | rename to `sv-state.<UTC yyyymmddTHHMMSS>.json`, log `stale-archived`, block ("belongs to an earlier commit") |
| unreadable / no `head` | block, file left in place (evidence) |
| `head` == `HEAD` | run `check --json`; exit 0 → allow, anything else → block listing each failed check's name + reason |

After a verified commit the snapshot no longer matches HEAD, so the next task must snapshot again.

Auto-snapshot: before a `write_file` / `patch` (or a `terminal` command that writes: `>`, `sed -i`, `tee`,
`cp`, `mv`, `rm`, `git apply/checkout/restore/stash`) lands in a repo with no valid snapshot (missing state,
unreadable state, or `head != HEAD`), the gate archives the old state (never deletes it), runs
`run.py snapshot`, and logs `result: "auto-snapshot"`. The tool call is never blocked; a failed or timed-out
snapshot is logged with its exit code and the call still proceeds. Repeated writes with a live snapshot do
nothing.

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

## Part B — data-answer label (`transform_llm_output`)

A reply containing a ```` ```sql ```` block (or `SELECT … FROM` inside any fenced block) gets
this appended unless the session has a passing receipt from the current turn:

```
（未經驗證：本回覆含 SQL／數據結論，但今次未有驗證收據。）
```

Turn start comes from `pre_llm_call` (per session + turn id); without one the gate falls back to
"receipts in the last 2 hours". The marker is never appended twice.

## Receipts: `sv_run.py` (next to this README)

```
sv_run.py -- python3 -m unittest -v tests/test_sv_gate.py   # argv, no shell
sv_run.py --shell "python3 harness/run.py check"            # through the shell
```

Streams the command's output untouched and exits with its exit code. Exit 0 appends
`{ts, session_id: $HERMES_SESSION_ID, cmd, exit}` to `$HERMES_HOME/cache/sv-gate/receipts.jsonl`.
`session_id` is the same value the gateway passes to hooks (both come from `agent.session_id`,
which `gateway.session_context.set_current_session_id` also exports as `HERMES_SESSION_ID`).

## Timeout

`CHECK_TIMEOUT = 25` seconds is the budget for the harness `check` (and auto-`snapshot`) subprocess. Hermes bounds
`pre_tool_call` hooks by `plugins.hook_callback_timeout` (default **30 s**) and fails closed when a callback
exceeds it, so keep `CHECK_TIMEOUT` below that hook timeout — if you raise the hook timeout, raise `CHECK_TIMEOUT`
with it (e.g. set `plugins.hook_callback_timeout: 60` in `config.yaml` before raising `CHECK_TIMEOUT`).

## Install

Copy this directory to `$HERMES_HOME/plugins/sv-gate/`, add `sv-gate` to `plugins.enabled` in
`config.yaml`, and reload the gateway. Optionally put `sv_run.py` on `PATH`.

## Env overrides

`$HERMES_HOME` defaults to `~/.hermes`.

| var | default |
| --- | --- |
| `SV_GATE_HARNESS` | `$HERMES_HOME/skills/productivity/scientific-verification/harness/run.py` |
| `SV_GATE_LOG` | `$HERMES_HOME/logs/sv-gate.jsonl` |
| `SV_GATE_RECEIPTS` | `$HERMES_HOME/cache/sv-gate/receipts.jsonl` |
| `SV_GATE_CONFIG` | `$HERMES_HOME/sv-gate.json` |

## Tests

```
cd <this directory> && python3 -m unittest -v tests/test_sv_gate.py
```

They call the hook functions directly, each against its own throwaway repo under
`$SV_GATE_TEST_SCRATCH` (default: a fresh system temp dir; nothing is deleted) and the real
harness (`$SV_GATE_TEST_HARNESS`, else `../../harness/run.py` inside the skill repo, else the
installed skill).

Known gaps: `ssh host git …`, `docker exec … git …` and a commit made inside a shell script still
bypass the gate (`execute_code` is covered). Part B only recognises fenced SQL, so an unfenced
query in prose is not labelled.
