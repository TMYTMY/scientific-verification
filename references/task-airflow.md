# Airflow verification

The [task runner](task.md) selects changed Python files under `dags/` or containing `airflow`. For a standalone run from the harness directory, call `task_airflow.run(Path(project), ["dags/orders.py"], config)` with the **airflow subsection** only. The result is a list of name, status and detail records. Read every warning and skip. A static pass does not mean the DAG ran.

## Configuration

```json
{"airflow":{"reference_date":"2026-01-01","max_catchup_days":366,"dagbag":{"enabled":false,"timeout_seconds":120}}}
```

Set `SV_TASK_AIRFLOW_PYTHON` to a trusted interpreter (default: current Python). The date is an optional frozen ISO reference for catchup. `max_catchup_days` is a positive integer; the default is a warning threshold, not authorization to backfill. `dagbag` accepts a boolean or an object with `enabled`, `timeout_seconds` and `python`. Leave it off unless the trusted Airflow test environment is available. Only the interpreter resolved by `DEFAULT_DAGBAG_PYTHON` is accepted.

## Static checks

- `paths`, `syntax`: inspect relative files or directories within the project. Reject path escapes, missing inputs, invalid UTF-8 and invalid Python. The AST checker never imports project files.
- `start_date`: check literal date constructors, simple assigned constants and `default_args`. Dynamic dates such as `datetime.now()` fail. Missing dates, unresolved dictionaries and factory parameters warn.
- `dag_cycle`, `task_ids`: report cycles and duplicate IDs in the same scope. Recognize shifts, upstream/downstream methods, chains and TaskFlow inputs. Computed dependencies may be invisible. TaskGroups, nested DAGs and cross-DAG relationships are not modelled.
- `interval_risk`: flag reversed date ranges, conflicting schedule arguments and invalid concurrency. Warn on naive dates, unresolved schedules and unbounded catchup. Review warnings against the intended timezone and run interval.
- `idempotency`: bare inserts and append operations without a rewrite marker can fail. Overwrite, merge and delete/insert markers are hints only; they do not prove safe reruns. Dynamic SQL and external statements can be missed. For delivery, rerun against an isolated fixture twice and compare actual keys and values.
- `backfill`: inspect catchup bounds, run-date templates and fixed dates. A template elsewhere in the same file may mask an unrelated fixed date. Test two different logical dates against known partitions.

## Optional DagBag control

The probe runs a valid synthetic DAG and a broken control in a temporary home with inherited Airflow settings cleared. It checks the valid DAG ID, task ID, catchup and import status, and requires an import error for the broken control. Invalid configuration, an untrusted interpreter, missing evidence or a timeout fails the probe.

**This checks the Airflow environment only.** No project DAG is loaded. For project importability use a separate approved test in an isolated environment without production credentials.

## Replay

From the repository root: `python3 -B -m unittest -v harness/test_task_airflow.py`. Run the [runtime suite](task.md) for real DagBag controls.
