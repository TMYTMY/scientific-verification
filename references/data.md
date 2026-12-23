# Data verification detail (references/data.md)

Reports, sheets, dashboards, SQL, reconciliations, metric audits, data half of mixed tasks. Shared rules: [SKILL.md](../SKILL.md); **Mixed** (DAG/ETL/export): also [coding.md](./coding.md).

## Gate 0: falsifying and locking a data task
Prove the **audit script/SQL catches real errors**:

- **0A (controls & 3-artifact `LOCK`)**:
  - **Positive control**: inject `>= 1` bad row into `--input-snapshot` (excluded category, dup PK, `NULL`, out-of-range date) → audit `exit 1`/pinpoints it.
  - **Negative control**: known-good baseline day → audit `exit 0`, 0 alarms.
  - **Lock 3 artifacts**: `run.py snapshot` → `run.py lock` over (1) audit script/SQL, (2) frozen `--input-snapshot`, (3) frozen `--baseline` (pre-effective `diff=0`). Ad-hoc SQL in `.agents/scratch/`; promote T1 artifacts to repo/appendix.
- **0B (SQL/DAG mutant)**: record `PRE`, drop 1 `WHERE` exclusion or corrupt TZ offset, **run live against `--input-snapshot`** (never static CSV), confirm fail, edit-revert (`== PRE`), verify `LOCK` ([SKILL.md](../SKILL.md) Gate 0B).

## Gate 1: independent recomputation + tolerance

Two independent paths (summary vs line-item, warehouse vs BI, line-item vs raw); never rerun same SQL or trust prior output. Avoid **common-source bias**: `>= 1` path hits raw source or different granularity.

**Fix tolerance up front** — never loosen later:

| Data type | Default tolerance |
|---|---|
| Row/integer counts (pre-dedup) | **exact (`0`)** |
| Monetary totals | `|Δ| <= smallest unit × line count` (rounding only) |
| Ratios, means, floats | rel diff `<= 1e-6`, or report rounding |
| Cross-system / async | per-system SLA up front (e.g. `<= 0.5%` / HLL) |

## Gate 2: data invariants

- **Sum conservation**: `total = sum(retained) + counted excluded`.
- **Time continuity**: target day vs yesterday/WoW within 4-week same-weekday range; decompose jumps with data.
- **Min window**: `>= 7` days (`>= 14` weekly seasonality, `>= 28` 4-week same-weekday, `>= 2` months monthly) + daily series (totals hide empty days).
- **Historical partitions**: before effective date match `baseline.json`, `diff=0`.
- **Monotonic shrinking**: added `AND` filters only keep/reduce rows.
- **Permutation/assoc.**: reordering equivalent `JOIN`/`UNION ALL` preserves aggregates.

## Gate 3: hermetic replay

- **No floating time**: hard-code `record_date`/partitions; `CURRENT_DATE`/`NOW()`/`"yesterday"` forbidden.
- **Freeze inputs**: record `--input-snapshot` + `--baseline` path/hash, partition version/snapshot ID; params in JSON/YAML; 0 interactive args; run query/DAG live against `--input-snapshot`.
- **Templates**: save approved metric defs per [SKILL.md](../SKILL.md) Step 2 Axis 2.

## Six data traps checklist (T1/T2; "N/A + reason")

### 1. Granularity & JOIN fan-out
Verify dim key uniqueness and `LEFT JOIN` count conservation (`after_join == before_join`):
```sql
SELECT join_key, COUNT(*) AS cnt FROM dim_table GROUP BY join_key HAVING COUNT(*) > 1;
SELECT (SELECT COUNT(*) FROM fact_left) AS before_join,
       (SELECT COUNT(*) FROM fact_left l LEFT JOIN dim_table r ON l.k = r.join_key) AS after_join;
```

### 2. NULL semantics
- `COUNT(*)` counts `NULL`; `COUNT(col)` skips it. `SUM`/`AVG` skip `NULL` (all-`NULL` → `NULL`, watch `COALESCE`).
- `col <> 'x'` **drops `NULL`** (use `IS DISTINCT FROM` or `OR col IS NULL`); `NOT IN (SELECT ...)` returns 0 rows on any `NULL` (use `NOT EXISTS`).
- Report `NULL` counts/ratios for key columns.

### 3. Timezone & partition boundaries
- State each table's TZ (`UTC+N`); distinguish partition date from event ts.
- **Cutover day**: local 00–23 hourly series; hours after cutover must be `0`.
- **Cross-TZ**: for `UTC+N` (`N>0`), UTC partition `D` = local `D N:00`–`D+1 (N−1):59`; full local day `D` needs UTC `D−1` & `D` (`N<0`: `D` & `D+1`).

### 4. Partition completeness & late arrival
- Confirm `24/24` hours in latest partition; on WoW drop, **suspect lagging upstream first**.
- State watermark & finality time for late-arriving pipelines.

### 5. Dedup rules
- State dedup key and tie-breaker (earliest/latest ts, highest status).
- Report rows before dedup, after dedup, and dropped (watch drop-ratio spikes).

### 6. Types & units
- Watch int division (`1/2=0`), float error, string sort (`'10'<'9'`).
- Match units: cents/dollars, ms/s, `0.15`/`15`, PV/UV (**never sum UV across days/groups**).

## Number-provenance tagging

Tag key numbers: **`[read]`** (table/query/path), **`[computed]`** (formula), **`[estimated ± error]`** (method/band). Attribution is semi-decidable: write `"sampled N"`, never `"all verified"`.

## Mixed-task Task Card skeleton (DAG/ETL)

```markdown
Goal: from <date>, <dim> with <values> excluded from <metric>; <cutover> counts <window> (TZ: <tz>).
Tier: <1|2> | Start: <proceed [src] / approved [template:name]>; dry-run before prod write
Acceptance:
1. [0A] mock <date>, inject <excluded> → exit 1; <good date> → exit 0
2. [1] summary (<date>) == sum(retained items) (tol 0); <cutover> == raw count (<window>)
3. [2] pre-<date> diff 0 vs baseline; <cutover> total = retained + excluded (<window>)
4. [0B] drop exclusion → exit 1 (hash == PRE after edit-revert)
5. [Domain] [Coding] lint/types 0 err; DAG tests pass; `run.py check` PASS | [Data] TZ cutover, completeness, join uniqueness, NULL counts
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<n> | LOCK=<hash> <test / fixture / baseline>
Evidence: <exit codes, diffs; [read]/[computed]/[estimated ± error]>
Replay: python -m pytest <audit test> --input-snapshot=<raw> --baseline=<baseline>
```
Register `--input-snapshot`/`--baseline` via `pytest_addoption` in `conftest.py`; run live against `--input-snapshot` (no Bash `VAR=x`).
