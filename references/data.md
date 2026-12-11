# Data verification detail (references/data.md)

Applies to: reports, sheets, dashboards, SQL results, reconciliation, metric audits, and the data half of mixed tasks. Shared rules: [SKILL.md](../SKILL.md); **Mixed tasks** (DAG/ETL/export scripts) also follow [references/coding.md](./coding.md).

## Gate 0: falsifying and locking a data task

Data tasks may lack unit tests: falsification is proving your **audit script / acceptance SQL catches real errors**:

- **Gate 0A (controls & 3-artifact `LOCK`)**:
  - **Positive control**: inject `>= 1` known-bad row into `--input-snapshot` (excluded category, dup PK, `NULL`, out-of-range date) → audit must `exit 1` or pinpoint it.
  - **Negative control**: known-good historical baseline day → audit must `exit 0` with 0 false alarms.
  - **Lock three artifacts**: `run.py snapshot` then `run.py lock` over (1) audit script/SQL, (2) frozen `--input-snapshot` (upstream rows), and (3) frozen pre-change `--baseline` (pre-effective partitions `diff = 0`). Save even ad-hoc SQL under `.agents/scratch/`; promote Tier 1 artifacts to repo assets or report appendix.
- **Gate 0B (SQL/DAG Mutation Check)**: record `PRE`, drop 1 `WHERE` exclusion or corrupt a TZ offset, **execute the query/DAG live against `--input-snapshot`** (never read a pre-materialised post-change CSV), confirm failure, revert by edit (`== PRE`) and re-verify `LOCK` per [SKILL.md](../SKILL.md) Gate 0B.

## Gate 0A pre-lock proof by task type (detail)

Verifier controls: inject a bad row, keep a known-good day quiet ([SKILL.md](../SKILL.md) Gate 0A).

- **Data / audit verifier**: `>= 1` invalid **positive control** injected into the verifier's own input (the output it audits, not the DAG's upstream input) fails; the bug repro against the old DAG is a separate Red; known-good historical **negative control** raises 0 false alarms. Lock verifier, frozen `--input-snapshot`, and pre-change `--baseline`; execute query/DAG live (never static post-change output).

## Gate 1: independent recomputation and pre-set tolerance

Compute every key number via **two independent paths** (summary vs line-item sums, warehouse vs BI, line-item vs raw events); never run the same SQL twice or use unverified prior output. To avoid **common-source bias**, `>= 1` path must reach raw source or a different aggregation granularity.

**Fix tolerance on the Task Card before starting** — never loosen it later:

| Data type | Default tolerance rule |
|---|---|
| Row counts, integer counts (pre-dedup) | **exact equality (`0`)** |
| Monetary totals | `|Δ| <= smallest currency unit × line count` (rounding only) |
| Ratios, means, floating-point metrics | relative diff `<= 1e-6`, or state report rounding |
| Cross-system / async sources (lag or approx) | state per system SLA up front (e.g. `<= 0.5%` hourly extract / HLL) |

## Gate 2: data invariants

- **Sum conservation**: `total = sum(retained parts) + explicitly counted excluded items` (never dismiss uncounted).
- **Time continuity**: target day vs yesterday/WoW lies in past-4-week same-weekday range; any jump requires decomposition data, not guesses.
- **Minimum observation window**: `>= 7` consecutive days (one weekly cycle; `>= 14` days when a claim rests on weekly seasonality; `>= 28` days for the past-4-week same-weekday check; `>= 2` months monthly; 7–12d convention) + day-by-day series (a total hides empty stretches compensated by other days); inspect series to separate 1-day incidents from persistent bias.
- **Historical partitions unchanged**: partitions before effective date match `baseline.json` with `diff = 0`.
- **Monotonic shrinking**: each added `AND` filter only reduces or keeps row count.
- **Permutation/association invariance**: reordering equivalent `JOIN`s / `UNION ALL`s leaves aggregates unchanged.

## Gate 3: hermetic data replay

- **Kill floating time**: hard-code concrete `record_date`/partition values; `CURRENT_DATE`, `NOW()`, `"yesterday"` forbidden.
- **Freeze inputs & params**: record `--input-snapshot` path+hash, `--baseline` path+hash, base-table partition version/snapshot ID; put params in JSON/YAML config; replay takes 0 interactive args (fixed paths/flags are fine) and executes query/DAG live against `--input-snapshot`.
- **Template sedimentation**: store newly approved metric definitions per [SKILL.md](../SKILL.md) Step 2 Axis 2.

## The six data traps checklist (Tier 1/2; "N/A + reason" if not applicable)

These six are where data work fails most often and a surface total hides the bug:

### 1. Granularity and JOIN fan-out
Verify dimension join-key uniqueness and `LEFT JOIN` row-count conservation (`after_join == before_join`):
```sql
SELECT join_key, COUNT(*) AS cnt FROM dim_table GROUP BY join_key HAVING COUNT(*) > 1;
SELECT (SELECT COUNT(*) FROM fact_left) AS before_join,
       (SELECT COUNT(*) FROM fact_left l LEFT JOIN dim_table r ON l.k = r.join_key) AS after_join;
```

### 2. NULL semantics traps
- `COUNT(*)` counts `NULL`; `COUNT(col)` skips it. `SUM`/`AVG` skip `NULL` (all-`NULL` returns `NULL`, not `0` — watch `COALESCE`).
- `WHERE col <> 'x'` **drops `col IS NULL`** (use `col IS DISTINCT FROM 'x'` or `OR col IS NULL`); `NOT IN (SELECT ...)` returns 0 rows if subquery has **any `NULL`** (use `NOT EXISTS`).
- Report `NULL` counts/ratios for key columns.

### 3. Timezone and partition boundary conversion
- State each table's timezone (`UTC+N`) and distinguish partition-field date from event timestamp.
- **Cutover day**: pull local 00–23 hourly distribution; every hour after cutover must be `0`.
- **Cross-TZ partitions**: for `UTC+N` (`N > 0`), UTC partition `D` maps to local `D N:00`–`D+1 (N−1):59`; querying full local day `D` requires scanning UTC partitions `D−1` and `D` (for `N < 0`, `D` and `D+1`).

### 4. Partition completeness and late arrival
- Confirm `24/24` hours populated in latest partition; on WoW collapse, **suspect unfinished/lagging upstream partition first**, not business decline.
- Pipelines with late arrivals must state data watermark and finality time.

### 5. Transparent dedup rules
- State dedup key and conflict-resolution rule (earliest/latest ts, highest status).
- Output rows before dedup, after dedup, and dropped as duplicates (confirm drop ratio did not spike).

### 6. Types and unit conversion
- Watch integer division (`1 / 2 = 0`), float error, string-number comparison (`'10' < '9'`).
- Confirm matching units: cents vs dollars, ms vs s, `0.15` vs `15`, PV vs UV (**never sum UV across days or groups**).

## Number-provenance tagging

Tag every key number: **`[read]`** (with table/query/path), **`[computed]`** (explicit formula), or **`[estimated ± error]`** (method + error band). Narrative attribution is semi-decidable: state `"sampled N of them"`, never `"all conclusions verified"`.

## Acceptance criteria: good vs bad

Left-column items are rejected:

| ❌ Bad | ✅ Good |
|---|---|
| Audit passes | Inject 1 excluded row → exits 1; known-good day → exits 0 |
| Totals match / roughly right | Summary == line-item group sum (upstream raw path B); monetary `|Δ| <= 0.01 × lines` (pre-set) |
| History / exclusions fine | Pre-effective partitions `diff = 0` vs baseline; 1,204 excluded (`is_test=1`); total = retained + excluded |
| TZ / data complete | Cutover 00–23 hourly = 0 after cutover; 24/24 hours; in 4-week WoW range; >=7-day daily series + attribution |
| JOINs are fine | Dim key 0 duplicates; `LEFT JOIN` before == after row counts |
| Ran with `CURRENT_DATE` | Hard-coded `record_date = '<YYYY-MM-DD>'`, config file params |

(Numbers are format examples, not thresholds.)

## Mixed-task Task Card skeleton (DAG/ETL definition change)

Fill per task (`"N/A + reason"` if inapplicable):
```markdown
Goal: from <effective date>, <dimension> whose <values> are excluded from <metric>; <transition date> counts only <window> (TZ: <local tz>).
Tier: <1|2> | Start: <proceed [source] / approved [template:name]>; dry-run before prod write
Acceptance:
1. [Gate 0A] mock <effective date>, inject <excluded value> → exits 1; <good date> → exits 0
2. [Gate 1 orthogonal] summary total (<effective date>) == sum(retained line items) (tol 0); output (<transition date>) == raw table count (<window>)
3. [Gate 2 invariant] pre-<effective date> partitions diff 0 vs baseline; <transition date> total = retained + excluded (<window>)
4. [Gate 0B mutation] post-green drop exclusion → exits 1 (hash == PRE after edit-revert)
5. [Domain checks]
   - [Coding] lint/types 0 err; existing DAG tests pass; `run.py check` PASS (task files only, scans clean)
   - [Data] hourly TZ cutover; partition completeness; join-key uniqueness; key-col NULL counts
Lock: BASE=<commit|stash|N/A> | PRE_STATUS=<dirty count (PRE_HASHES ok)> | LOCK=<hash> <audit test / input fixture / baseline>
Evidence: <real exit codes, diff counts; [read]/[computed]/[estimated ± error]>
Replay: python -m pytest <audit test> --input-snapshot=<frozen raw input> --baseline=<frozen baseline>
```
Register `--input-snapshot` and `--baseline` via `pytest_addoption` in `conftest.py`; run real SQL/DAG against `--input-snapshot` (no Bash `VAR=x`).
