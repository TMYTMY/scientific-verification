# Data verification & Tableau reconciliation (references/data.md)

## 1. Zero-latency Fast Lane (daily ad-hoc SQL)
Do **not** run extra round-trips or heavy JSON contracts when answering an urgent question. Embed 4 sanity columns in the **same SQL query** (usually via a CTE):
- `COUNT(*)` vs `COUNT(DISTINCT pk)` → catches JOIN fan-out immediately
- `COUNT_IF(join_key IS NULL)` → catches NULL drops
- `MIN(event_ts)` / `MAX(event_ts)` + `COUNT(DISTINCT hour)` → catches stale tables or late upstream partitions (quiet partial data)
- State explicit timezone (e.g. `UTC+8`) and exclude/include rules

Keep a tiny **`metrics.yaml`** (top 10 company metric definitions: date column, timezone, exclusions) so the agent cannot consistently compute the wrong definition.

## 2. Fast CLI checks (`python <skill>/harness/run.py data`)
- **Tableau vs SQL reconciliation (<1s, zero JSON)**:
  ```bash
  python <skill>/harness/run.py data --compare tableau.csv sql.csv --key date,channel --sum gmv,orders --tol 0.01
  ```
  Checks schema/rows, date coverage (catches stale Tableau extracts & TZ cutovers), duplicate/NULL keys, exact `Decimal` totals, and prints the top N mismatched key groups.
- **Fast SQL hazard lint (~20ms)**:
  ```bash
  python <skill>/harness/run.py data --sql query.sql
  ```
  Hard hazards (**fail**, exit 1): `= NULL`, `NOT IN (SELECT ...)`, `JOIN` without `ON`/`USING` (except `CROSS`/`NATURAL`), floating time (`CURRENT_DATE`/`NOW()`).
  Notices (**warn**, exit 0; `--strict-sql` fails): `join-verify-key-uniqueness`, `COUNT(col)`, `!=`/`<>`, `DATE_TRUNC`/`::DATE` without TZ marker.
- **Formal offline CSV contract**:
  ```bash
  python <skill>/harness/run.py data --config contract.json
  ```
  Supports `tables` (`path`, `schema`, `types`), `uniqueness`, `fanout`, `missing_dates`, `null_loss`, `sum`, `tz_boundary`, `sql_files`, `null_tokens`. Passing `fanout` clears `join-verify-key-uniqueness`. Never connect live prod DBs.

## 3. Six data traps checklist
1. **Granularity & JOIN fan-out**: verify dim key uniqueness and `after_join == before_join`.
2. **NULL semantics**: `COUNT(*)` vs `COUNT(col)`; `<> 'x'` drops `NULL`; `NOT IN (SELECT ...)` returns 0 rows on any `NULL` (use `NOT EXISTS`).
3. **Timezone & partition boundaries**: state each table's TZ; for `UTC+N` (`N>0`), local day `D` needs UTC `D-1` & `D`.
4. **Partition completeness & late arrival**: check `24/24` hours; suspect lagging upstream before blaming logic.
5. **Dedup rules**: state key + tie-breaker + rows before/after/dropped.
6. **Types & units**: watch int division, float rounding, string sort (`'10'<'9'`), cents vs dollars, never sum UV across days.

## 4. Formal / external reports → Strict ([strict.md](./strict.md))
- **0A**: positive control (inject bad row → exit 1), negative control (known-good day → exit 0), `LOCK` audit script + frozen input snapshot + baseline (`diff=0`).
- **0B**: drop 1 `WHERE` exclusion or shift TZ offset against snapshot → confirm fail → edit-revert (`== PRE`).
- **Gate 1**: two independent paths (summary vs line-item, warehouse vs BI). Tolerance fixed up front: counts `0`, money `|Δ| <= unit × rows`, floats `rel <= 1e-6`.
- **Gate 2**: sum conservation (`total = retained + excluded`), `>= 7` days daily series, historical `diff=0`.
- Tag numbers: `[read]`, `[computed]`, `[estimated ± error]`.
