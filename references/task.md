# Task verification

Use the same Python and the absolute path to `harness/run.py` from the root of a trusted Git repository with a commit. Use a separate clean worktree for each task. Do not store secrets in arguments or config. Task evidence is local to the Git directory, not a signed security boundary.

1. Disposable exploration: no command, no delivery claim. Start over with a reviewed baseline before promotion.
2. Before standard work: `python <skill>/harness/run.py begin "fix navigation" --config approved.json`. Config is optional. Review all commands, files and adapters before use; the config is copied once, not reloaded from modified project code. Never run untrusted tests. High-risk goals or `--strict` redirect to [Strict](strict.md), not an automatic approval. Explicitly classify production, financial, auth, migrations, formal reporting and unattended critical tasks as Strict even when heuristics miss them.
3. At delivery: `python <skill>/harness/run.py verify`. Without a configured test, append `--test python -m unittest discover -s tests` or an appropriate approved command. It must fail on zero applicable tests. The runner trusts its exit code, not test quality. Test stderr/stdout goes to stderr; stdout contains a JSON card. Exit 0 means the selected checks passed, 1 means failed, incomplete or escalated, 2 means a setup error. Warnings, required skips and missing tests block delivery. Optional skips remain visible as `optional: true` and never count as executed checks. Resolve findings before claiming completion. A static scan is not a functional test.
4. Replay the card argv before `finish` archives the last verified tree. `abandon` archives without verification, including after escalation. Neither operation resets work. Archives retain goal, base, config and evidence; reproduce in the same active task, or reconstruct the exact tree and original baseline separately. Do not push, deploy or send as part of these commands.

## Trusted config

Example: `{"test":["python","-m","unittest","discover","-s","tests"]}`. Add [data](task-data.md), [airflow](task-airflow.md) or [web](task-web.md) objects for explicit checks. Only approved local offline inputs. A configured test takes precedence over CLI arguments. The test timeout is 180 seconds. No implicit package scripts, live database or production DAG runs.

## Local checkpoints

Outside Hermes, ordinary local commits need no extra task commands. In Hermes only a trusted operator may allowlist non-deploying repositories in `SV_LOCAL_TASK_REPOS` (absolute paths separated by the OS path separator). Also use `begin "goal" --local-checkpoints`. Stage separately, leave no unstaged or untracked changes and use a standalone `git commit -m message`. Unsupported commit shapes, active locks, risk escalation and invalid state block. Existing legacy policy remains the default. Never allowlist a repository where commits trigger delivery. This plugin is not a push or deployment gate; enforce final verification separately before release.

## Runtime tests

Run `python -B -m unittest discover -s harness` for portable tests. Set `SV_TASK_AIRFLOW_PYTHON` and `SV_TASK_WEB_PLAYWRIGHT_PYTHON` to trusted interpreters with Airflow and Playwright respectively. Optionally set `PLAYWRIGHT_BROWSERS_PATH` to the Chromium cache. Run `python -B harness/integration_runtime.py` separately; missing dependencies fail this suite.

## Measurement

Each returned verification card records wall time since begin (including idle time), accumulated completed verification time, their ratio, attempts and skips. Optional `review --bugs 1 --false-alarms 0 --tool-calls 3` records human-attributed counts; missing counts are unknown, not zero. No telemetry is sent. No inference of bugs from scanner findings.
