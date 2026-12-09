# Data verification detail (references/data.md)

Applies to: reports, sheets, dashboards, SQL results, reconciliation, metric audits, and the data-accuracy half of mixed
tasks (DAG/ETL/pipeline/export scripts).
Shared rules (three claim types, two-axis tiering, four gates, Task Card, bounded self-healing, HITL) live in
[SKILL.md](../SKILL.md); this file covers data specifics only. The full commands for `PRE` revert verification, the
`LOCK` fingerprint and the `.git/info/exclude` setup stay in [SKILL.md](../SKILL.md) Gate 0A / Gate 0B / Gate 3 and
are not repeated here.
**Mixed-task reminder**: DAG/ETL/export program changes must also follow [references/coding.md](./coding.md) (static
types/lint, code anti-cheat, `git diff/status` blast radius).

## Gate 0: how a data task is falsified and locked (0A pre-lock, 0B post-green)

Data analysis may have no unit test; "falsification" means proving your **audit script / acceptance SQL catches real errors**:

- **Gate 0A (pre-run controls & `LOCK`)**:
  - **Positive control**: inject at least one row of known-bad data into `--input-snapshot` (excluded category, duplicate PK, `NULL`, out-of-range date); the audit must `exit 1` or pinpoint that row.
  - **Negative control**: run against a known-good historical baseline day; the audit must `exit 0` with zero false alarms.
  - **Non-invasive lock (three separate artifacts)**: record `PRE_STATUS` (plus `PRE_HASHES` for untracked files) & `BASE`, then hash into `LOCK`: (1) the audit script / acceptance SQL, (2) the frozen **input fixture** (`--input-snapshot`, upstream rows fed into the query/DAG), and (3) the pre-change **historical baseline** (`--baseline`, frozen pre-change output for partitions before the effective date, `diff = 0`). Even ad-hoc analyses save files under excluded `.agents/scratch/` rather than chat-only SQL; Tier 1 promotes them to repo assets or the report appendix — commands in [SKILL.md](../SKILL.md) Gates 0A & 3.
- **Gate 0B (post-green SQL/DAG Mutation Check — mandatory on Tier 1; on Tier 2 `>= 1` spot, or `>= 1` per new/refactored rule)**: once the pipeline/query passes all gates, record `PRE` of the query/DAG under test (`git hash-object --no-filters` or SHA-256), temporarily drop one `WHERE` exclusion or corrupt a timezone offset, and **execute the query/DAG live against `--input-snapshot`** (never read a pre-materialised post-change CSV that bypasses the mutated SQL) to confirm immediate failure; revert by edit (never `git checkout`) and verify `hash == PRE` + unchanged `LOCK` (see [SKILL.md](../SKILL.md) Gate 0B).

## Gate 1: independent recomputation and pre-set tolerance

Every key number must be computed by **two independent paths** and only trusted when they agree (or land inside a
tolerance set before starting):

- ✅ Summary-table total vs line-item totals summed independently by group; warehouse base-table aggregate vs the BI
  dashboard value; line-item count vs the count in the upstream raw event table
- ❌ Running the same SQL twice; using your own unverified previous output as the reference
- ⚠️ **Common-source bias**: if both SQL paths read the same intermediate table that already dropped or duplicated rows,
  agreeing exactly is still wrong. At least one path must reach further upstream to the raw source, or use a different
  aggregation granularity to cross-check.

**Tolerance must be fixed on the Task Card before starting** — never loosen it after seeing the difference:

| Data type | Default tolerance rule |
|---|---|
| Row counts, integer counts (pre-dedup) | **must be exactly equal (tolerance = 0)** |
| Monetary totals | absolute difference `<= smallest currency unit × line count` (rounding accumulation only) |
| Ratios, means, floating-point metrics | relative difference `<= 1e-6`, or state the report's rounding |
| Cross-system / asynchronous sources (lag or approximation) | state per the system SLA up front (e.g. "`<= 0.5%` because the BI extract refreshes hourly / HyperLogLog estimate") |

## Gate 2: data invariants

- **Sum conservation**: `total = sum of retained parts + explicitly excluded items` (excluded items must be counted, not
  dismissed as "test accounts excluded").
- **Time continuity**: the delta for the target day vs yesterday/the same weekday last week (WoW) sits inside the normal
  historical range (e.g. the range of the same weekday over the past 4 weeks); any jump needs decomposition data, not a
  guess like "probably a holiday effect".
- **Minimum observation window**: to claim "the number is right / the trend is normal" you need at least **7 consecutive
  days** (>= 2 full cycles for seasonal series; >= 2 months for monthly reporting; 7–12 days by convention).
  A single matching day only proves that day; **a total alone hides "one stretch is empty and other days compensate"**
  (both totals match, the error is in the middle). Deliver the day-by-day series (numbers or trend) and look at the
  series before calling anything anomalous — separate a one-day incident from a persistent bias.
- **Historical partitions unchanged**: a pipeline or definition change may only affect dates on/after its effective date;
  every earlier partition must match `baseline.json` with `diff = 0`.
- **Monotonic shrinking**: each additional `AND` filter can only reduce or keep the row count.
- **Permutation/association invariance**: reordering equivalent `JOIN`s or `UNION ALL`s leaves aggregates unchanged.

## Gate 3: hermetic data replay

- **Kill floating time**: every date condition must hard-code a concrete `record_date`/partition value; `CURRENT_DATE`,
  `NOW()`, "yesterday" and other relative time are forbidden.
- **Freeze inputs and parameters**: separate and record the **input fixture** path + hash (`--input-snapshot`), the pre-change **historical baseline** path + hash (`--baseline`), and the base-table partition version/query snapshot ID; parameters go into a config file (JSON/YAML) and the replay command takes zero interactive arguments while executing the query/DAG live against `--input-snapshot`.
- **Template sedimentation**: a new metric definition approved by the user for the first time is stored in
  `.agents/verification-templates/<metric-or-report>.md` with `Approved-by: <human/date>` (`TODO` until approved); later
  reconciliations of the same kind reuse it with zero HITL.

## The six data traps checklist (every item on Tier 1/2; write "N/A + reason" when it does not apply)

These six are where data work fails most often, and where a surface-level total will not reveal the problem:

### 1. Granularity and JOIN fan-out

Verify join-key uniqueness before and after joining; after a `LEFT JOIN` to a dimension table the row count must never
exceed the left table:

```sql
-- 1) Dimension/right-table join key uniqueness (must return 0 rows)
SELECT join_key, COUNT(*) AS cnt FROM dim_table GROUP BY join_key HAVING COUNT(*) > 1;

-- 2) Row-count conservation across LEFT JOIN (before_join must equal after_join)
SELECT (SELECT COUNT(*) FROM fact_left) AS before_join,
       (SELECT COUNT(*) FROM fact_left l LEFT JOIN dim_table r ON l.k = r.join_key) AS after_join;
```

### 2. NULL semantics traps

- `COUNT(*)` counts `NULL` rows; `COUNT(col)` skips them
- `SUM`/`AVG` skip `NULL`; when the whole column is `NULL`, `SUM` returns `NULL`, not `0` (watch `COALESCE`)
- `WHERE col <> 'x'` **silently drops rows where `col IS NULL`** (use `col IS DISTINCT FROM 'x'` or an explicit
  `OR col IS NULL` to keep them)
- `NOT IN (SELECT ...)` returns zero rows if the subquery contains **any `NULL`** (always use `NOT EXISTS`)
- The acceptance report must state `NULL` counts/ratios for key columns

### 3. Timezone and partition boundary conversion

- State which timezone each table uses (e.g. `<local tz> = UTC+N`; distinguish "partition field date" from "event
  timestamp")
- **Verify the cutover day hour by hour**: if the spec says "that day only counts up to a certain hour", pull the local
  timezone 00–23 hourly distribution and confirm every hour after the cutover point is `0`
- **Cross-timezone partition conversion**: for local `UTC+N` (N > 0), UTC partition `D` (UTC 00:00–23:59) maps to local
  `D N:00` through `D+1 (N−1):59`; to query a full local day `D` you must scan both UTC partitions `D−1` and `D`
  (for N < 0, `D` and `D+1`)

### 4. Partition completeness and late arrival

- Is the latest partition finished? Verify hourly coverage (a full-day partition must have all `24/24` hours populated)
- When the row count collapses versus the same weekday last week, **suspect an unfinished or lagging upstream partition
  first**; do not report it as a business decline
- Pipelines with late-arriving events must state the data watermark and when the number becomes final

### 5. Transparent dedup rules

- State the dedup key and the conflict-resolution rule (earliest/latest timestamp, highest status code)
- The acceptance output must report: rows before dedup, rows after dedup, rows dropped as duplicates (confirm the drop
  ratio did not spike)

### 6. Types and unit conversion

- Watch integer division truncation (`1 / 2 = 0`), floating-point error, and string comparison of numbers (`'10' < '9'`)
- Confirm units match across tables: cents vs dollars, milliseconds vs seconds, percentage `0.15` vs `15`, PV vs UV
  (**UV must never be summed across days or groups**)

## Number-provenance tagging

Every key number in a delivery report must carry its provenance:

- **`[read]`**: read directly from a database, API or raw file (with the table/query/path)
- **`[computed]`**: derived from read numbers by an explicit formula
- **`[estimated ± error]`**: sample extrapolation, interpolation or model estimate (state the method and error band)

For written analysis: every quoted number passes the gate by machine; the narrative attribution is semi-decidable and may
be spot-checked by a human proportionally (state honestly "sampled N of them" — never "all conclusions verified").

## Acceptance criteria: good vs bad

Check each line of your Task Card against this. Anything in the left column is rejected.

| ❌ Bad | ✅ Good | Why it matters |
|---|---|---|
| Audit passes | Inject 1 row that should be excluded → audit exits 1; a known-good day → exits 0 | Positive + negative control |
| The totals match | Summary total == line items summed by group (tolerance 0); path B reads the upstream raw event table | Two paths, not one source |
| Historical data unaffected | Every partition before the effective date diffs 0 rows against the baseline snapshot | Machine-readable, replayable |
| Test accounts excluded | 1,204 rows excluded (`is_test = 1`); total = retained + excluded | Exclusions are counted |
| Numbers are roughly right | Monetary absolute difference ≤ 0.01 × line count (fixed before starting) | Tolerance set up front, not loosened later |
| Timezone handled | Cutover-day hourly distribution: every hour after the cutover = 0 | Verify the boundary, not the total |
| Data is complete | Target day has 24/24 populated hours; the count sits in the past-4-week same-weekday range | Completeness + continuity |
| One day did not drop, so it's normal | A 7-day-plus daily series whose total also matches; anomalous days attributed (one-day incident vs persistent bias) | Long enough window |
| JOINs are fine | Dimension key has 0 duplicate rows; LEFT JOIN row counts equal | Prevents fan-out |
| Ran with `CURRENT_DATE` | Hard-coded `record_date = '<YYYY-MM-DD>'`, parameters in a config file | Reproducible |

(The numbers in the table are format examples, not thresholds.)

## Mixed-task Task Card skeleton (DAG/ETL definition change)

Use this to remind yourself that mixed work must be verified on both sides. Everything in `<...>` is a placeholder; fill
it per task, and write "N/A + reason" where it does not apply.

```markdown
Goal: from <effective date>, <dimension> whose <values> are excluded from <metric>; <transition date> counts only <window> (timezone: <local tz>).
Tier: <1|2> | Start: <proceed [source] / approved [template:name]>; dry-run before any production write
Acceptance:
1. [Gate 0A] mock <effective date>, inject <excluded value> → audit exits 1; <known-good date> → exits 0
2. [Gate 1 orthogonal] summary total for <effective date> == sum of retained line items (tolerance 0); output table for <transition date> == exact count from the raw table for <window>
3. [Gate 2 invariant] every partition before <effective date> diffs 0 against baseline; <transition date> total = retained + excluded over <window>
4. [Gate 0B mutation] post-green drop exclusion → exits 1 (hash == PRE after edit-revert)
5. [Domain checks]
   - [Coding] lint/types 0 errors; existing DAG tests pass; git diff --stat <BASE> + status --porcelain -uall vs PRE_STATUS cover only task files; all 3 anti-cheat scans clean
   - [Data] hourly timezone cutover; partition completeness; join key uniqueness; NULL counts on key columns
Lock: BASE=<commit|stash hash|N/A> | PRE_STATUS=<dirty file count (PRE_HASHES verified)> | LOCK=<hash> <audit test / input fixture / historical baseline>
Evidence: <real exit codes, diff row counts; tag numbers [read]/[computed]/[estimated ± error]>
Replay: python -m pytest <audit test file> --input-snapshot=<frozen raw input> --baseline=<frozen pre-change baseline>
```

Register `--input-snapshot` and `--baseline` with `pytest_addoption` in `conftest.py` — the test must execute the real SQL/DAG against `--input-snapshot` so Gate 0B mutations fail (no Bash-only `VAR=x` prefixes).
