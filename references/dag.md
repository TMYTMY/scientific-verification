# Airflow DAG quick check (references/dag.md)

Fast (<100ms), stateless AST check — never imports project code or runs a dummy DagBag probe.

```bash
python <skill>/harness/run.py dag dags/orders.py
python <skill>/harness/run.py dag dags/ --reference-date 2026-12-31
```

## Checks
- `paths_and_syntax`: relative paths only, UTF-8, `ast.parse`.
- `start_date`: flags `datetime.now()`, `today()`, `days_ago()`, `time.time()` (**fail**); naive/missing/unresolved (**warn**).
- `dag_cycle`: tracks `>>`, `<<`, `set_downstream`, `set_upstream`, `chain`, `cross_downstream`, and TaskFlow calls (**fail** on cycle).
- `task_ids`: duplicate literal `task_id` / `@task` name in the same scope (**fail**).
- `schedule_and_catchup`: conflicting `schedule` + `schedule_interval`, `end_date <= start_date`, `max_active_runs < 1` (**fail**); `catchup=True` without static `end_date` or `max_active_runs=1` (**warn**).
- `idempotency`: non-docstring bare `INSERT INTO` or `append` without `MERGE INTO` / `INSERT OVERWRITE` / `REPLACE` / `TRUNCATE` / `DELETE+INSERT` / `ON CONFLICT` (**fail**).
- `backfill`: non-docstring hard-coded `YYYY-MM-DD` without run-date templating (**warn**).

Helper modules with 0 DAG definitions return `pass` (exit `0`). Warnings print clearly without blocking routine edits.

## What this does NOT replace
Real DAG importability, operator parameter validation, and Jinja SQL rendering must be run by your project's isolated `pytest` (e.g. `DagBag` + rendering two `ds` dates against a test fixture).
