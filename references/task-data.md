# Task data checks (references/task-data.md)

Offline checks for report, SQL and CSV work. Python 3.8+, stdlib only, no network, no subprocess, no writes.
Contract: `harness/task_data.py`; tests: `harness/test_task_data.py`.

## API

`run(root, paths, config)` returns a list of `{"name": str, "status": str, "detail": str}`.

- `root`: existing directory. `paths`: relative strings, only `.sql` entries are scanned. `config`: the data
  subsection object; `{}` yields only `skip` results.
- `status` is lowercase `pass`/`fail`/`warn`/`skip`. Names are unique; repeats get `:2`, `:3`, ...; `detail` is
  diagnostic text.
- Invalid `root`, `paths` or `config` returns one `{"name": "config", "status": "fail", ...}`; nothing else runs.
  Unknown keys at any level are config errors.
- Order: `sql_null`, `sql_timezone`, `sql_join`, `input:<table>`, `schema_drift:<table>`, then in
  config order `uniqueness:<table>.<col>+...`, `fanout:<left>-><right>`, `missing_dates:<table>.<col>`,
  `null_loss:<table>.<col>`, `sum:<table>.<col>`, `tz_boundary:<table>.<col>@<date>`. An empty family, or a table
  without `schema` or `types`, emits one `skip`.

## Exact config

```json
{
  "tables": {
    "orders": {"path": "orders.csv", "schema": ["id", "customer_id", "day", "amount", "ts"], "types": {"id": "int", "amount": "decimal", "day": "date", "ts": "timestamp"}},
    "dim": {"path": "dim.csv", "schema": ["customer_id", "name"]}
  },
  "uniqueness": [{"table": "orders", "columns": ["id"]}],
  "fanout": [{"left": "orders", "right": "dim", "left_columns": ["customer_id"], "right_columns": ["customer_id"]}],
  "missing_dates": [{"table": "orders", "column": "day", "start": "2026-01-01", "end": "2026-01-31"}],
  "null_loss": [{"table": "orders", "column": "customer_id", "allow": 0}],
  "sum": [{"table": "orders", "column": "amount", "equals": 123.45, "tolerance": 0.01}],
  "tz_boundary": [{"table": "orders", "column": "ts", "offset_hours": 8, "date": "2026-01-15"}]
}
```

- Paths are relative: no `..`, drive letter, leading `/` or `\`, `//`, `\\` or `://` (URLs are config errors).
  Numbers are int/float (`Decimal` too); booleans are not numbers.
- `tables.<name>`: `path` required; `schema` optional header list without duplicates; `types` optional map of
  column to `int`/`float`/`decimal`/`date`/`timestamp`/`string`, limited to columns of a declared `schema`. A
  `types` column absent from the header fails.
- `null_tokens`: strings replacing the default `["", "NULL", "null", "\\N"]`. A cell is NULL when its trimmed
  text is empty or equals a token; `""` always counts as NULL.
- `sql_files`: extra relative `.sql` paths, deduped against `.sql` entries in `paths`.
- `uniqueness[]`: `table`, `columns` required (non-empty, no duplicates); table and columns must exist, columns
  in a declared `schema`. `columns` and fanout key lists accept a single string.
- `fanout[]`: `left`, `right`, `left_columns`, `right_columns` required, equal lengths; `join` optional
  `left` (default) or `inner`.
- `missing_dates[]`: `table`, `column`, `start`, `end` required (YYYY-MM-DD, start <= end); `offset_hours`
  optional integer -12..14, default 0.
- `null_loss[]`: `table`, `column` required; `allow` optional integer >= 0, default 0.
- `sum[]`: `table`, `column`, `equals` required. `equals` is a number, or one/list of sources
  `{"table", "column", "filter"?}` whose sums must add up to this sum. `tolerance` optional number >= 0,
  default 0. `filter` optional object: column to non-empty list of exact strings, AND across columns, matched
  against raw CSV text. `start` and `end` optional together and require `date_column`.
- `tz_boundary[]`: `table`, `column`, `offset_hours` (integer -12..14), `date` (YYYY-MM-DD) all required.

## Check semantics

CSV: first row is the header (UTF-8, BOM stripped), verbatim. Missing, zero-byte, undecodable,
duplicate-header or escaping paths give `input:<table>` `fail` and fail every check on that table. Blank lines
are skipped; ragged rows are padded with NULL and fail `schema_drift`. A header-only table fails every check
("no data rows"); emptiness never passes or skips.

`uniqueness`: `fail` on a duplicate non-NULL key or any NULL in a key column (`null_keys`, `sample`); else `pass`.

`fanout`: right keys form a multiset; `extra` sums `matches - 1` over left rows; `unmatched` counts left rows
with no match (NULL left key counts as unmatched). `left`: `fail` if `extra > 0`; `warn` if `unmatched > 0`,
right NULL keys or unreferenced right duplicates; else `pass`. `inner`: `fail` if `extra > 0` or `unmatched > 0`.
`after` is the join count (`before + extra`; inner `before - unmatched + extra`).

`schema_drift`: `fail` on missing/extra columns, changed order (when sets match), ragged rows, or type drift over
non-NULL values. `int` matches `^[+-]?\d+$`; `float`/`decimal` need a finite `Decimal`; `date` is YYYY-MM-DD;
`timestamp` must parse; `string` accepts anything. NULLs are skipped.

`missing_dates`: every date `start`..`end` inclusive must occur. Timestamps are read as UTC, then shifted by
`offset_hours` to a local date; date-only values are used as-is. Missing dates, NULL or unparsable values
(`bad_values`) fail; rows outside the range only count in `out_of_range`.

`null_loss`: `fail` when NULLs exceed `allow`; reports `nulls`, `allow`, `ratio`.

`sum`: rows are filtered, then range-limited (`start`..`end` on `date_column`; timestamps use their UTC date).
Every considered row must be a finite number: NULL, non-numeric, bad dates or zero considered rows fail.
`Decimal` arithmetic; `pass` when `abs(sum - expected) <= tolerance`. Source sums must each have rows and be
numeric, else the check fails.

`tz_boundary`: UTC window `[date 00:00 - offset_hours, +24h)`; offset 8 on 2026-01-15 is
`[2026-01-14T16:00:00Z, 2026-01-15T16:00:00Z)`. Naive timestamps are UTC; `Z` and explicit offsets convert to
UTC; date-only, empty and unparsable values are `invalid`. `fail` if any row is outside or invalid; `warn` if
all rows are inside but carry a non-UTC offset; else `pass`.

## SQL static warnings

`.sql` files from `paths` plus `sql_files`; comments and single-quoted literals are blanked before matching.
No SQL paths: all three `skip`; unreadable file: all three `fail`; no hit: `pass` with `sql_files=<n>`; hits:
`warn` with up to 8 `file:line:rule` entries and `hits=<n>`. Rules are heuristics, not a parser.

- `sql_null`: `not-in-subquery-drops-null` (`NOT IN (SELECT`), `not-equal-drops-null` (`<>`, `!=`),
  `count-column-skips-null` (`COUNT(<expr>)`, expr not `*`), `compare-with-null` (`= NULL`, `<> NULL`).
- `sql_timezone`: `floating-time` (`CURRENT_DATE`, `CURRENT_TIMESTAMP`, `CURRENT_TIME`, `NOW()`, `GETDATE(`,
  `SYSDATE`, `LOCALTIMESTAMP`, `TODAY()`); `date-truncation-without-timezone` (`::DATE`, `DATE(`, `CAST(... AS
  DATE)`, `DATE_TRUNC(` on a line lacking `AT TIME ZONE`, `CONVERT_TZ`, `CONVERT_TIMEZONE`, `TO_UTC`).
- `sql_join`: `join-without-on` (`JOIN` in a statement without `ON`), `join-verify-key-uniqueness` (`JOIN` in a
  statement with `ON`); one hit per `JOIN`.

## Run

From repo root: `python3 -B -m unittest harness.test_task_data -v`; fixtures use temp dirs.
