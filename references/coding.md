# Coding verification detail (references/coding.md)

Applies to: feature work, bugfixes, refactors, algorithms/performance, API, UI, CLI, automation scripts, and the code
half of mixed tasks (DAG/ETL/export programs).
Shared rules (three claim types, two-axis tiering, four gates, Task Card, bounded self-healing, HITL) live in
[SKILL.md](../SKILL.md); this file covers coding specifics only. Snapshot, `LOCK`, scratch exclude, blast radius and
the anti-cheat scans are `harness/run.py` commands (see [SKILL.md](../SKILL.md) "The harness"); the `PRE` revert
sequence stays in [SKILL.md](../SKILL.md) Gate 0B. None of it is repeated here.

## The five checks (in order; you may not call it done before all pass)

The order is deliberately aligned with `LOCK`: **write every test at once → lock → implement → mutate only after green**.
That avoids both "adding Gate 1/2 tests later blows up the LOCK" and "mutating a Red half-finished state proves nothing".

### 1. Write all acceptance and lock (Gate 0A)

Write, in one pass, the tests needed by Gate 0 (reproduction, negative cases), Gate 1 (brute-force oracle, cross-layer
real state, schema parity) and Gate 2 (invariants, stateful PBT, boundary matrix); prove pre-lock behaviour; then record
`LOCK` (commands in [SKILL.md](../SKILL.md) Gate 0A):

- **Bugfix (Red → Green)**: run the reproduction test first and keep the FAIL stdout; confirm the failure reason matches the target bug description (not `ImportError`, a wrong path, or a syntax typo; if the fix introduces a new symbol/parameter/exception imported by the test, add only that minimal stub signature first); it turns green only after the fix.
- **New code feature**: define minimal target stubs/signatures so imports and types resolve, then run once to confirm clean test collection and semantic Red (`AssertionError` / `NotImplementedError`); because a `NotImplementedError` stub proves zero bits of assertion sensitivity, Gate 0B must mutate `>= 1` core line per new function or acceptance requirement even on Tier 2 (for standalone verifier/audit scripts, run both positive and negative data controls up front).
- **Refactor / performance**: for in-place refactors, run equivalence / oracle tests against the existing implementation before editing — they must **PASS** to lock a valid baseline (and Gate 0B must mutate `>= 1` core line per refactored function). For structural refactors (moving modules, renaming symbols, changing signatures without compatibility re-exports), either lock a golden output fixture from the old code before editing or resolve `old_path → new_path` dynamically via `importlib` inside the locked test so `LOCK` stays untouched after the move.
- **Fingerprint lock**: `run.py lock <test files...>` (raw-byte hash, same as `git hash-object --no-filters`). **Do not create a failing WIP git commit just to lock them.**

### 2. Implement, then the static gate

Zero tolerance — 0 errors before anything else:

- **Type checks**: `tsc --noEmit`, `pyright` / `mypy --strict`, `go vet`, `cargo check`
- **Contracts/schema**: Zod, Pydantic, Protobuf, OpenAPI/JSON Schema validators
- **Lint + build**: the project's own linter and bundler/compiler with zero errors

### 3. Dynamic two-path and invariant runs (Gates 1 + 2)

Use property-based testing (`Hypothesis`, `fast-check`, `proptest`) or fixed-`seed` random generation: Tier 2 `>= 100`
cases, Tier 1 `>= 200` cases.

| Property | Where it applies |
|---|---|
| **Idempotence** `f(f(x)) = f(x)` | Retries, upserts, state reducers, DB migrations, formatters |
| **Reversibility** `decode(encode(x)) = x` | Parsers, serialisers, schema conversion, encryption, compression |
| **Conservation** | Sorted output is a permutation of the input; total amount = sum of line items; paginated merge has no gaps or duplicates |
| **Resources** `Δ = 0` | Memory, file descriptors, DB connections, threads/async tasks leak nothing across a run |
| **Permutation invariance** | Shuffling unordered input yields identical aggregation or dedup results |
| **Refactor equivalence** | With a frozen input set, `f_new(x) = f_old(x)`, `diff = 0` |
| **State-machine transitions** | Stateful modules/stores/workflows/auth/order flows: generate random sequences of legal **and illegal** operations (Hypothesis `RuleBasedStateMachine`, `fast-check` `commands`); the global invariant `I(s_t)` must hold after every step, illegal transitions must fail closed with zero state mutation (catches `PAY → CANCEL → PAY` style sequences) |

**Boundary matrix** (pick what applies to the input types; every applicable item needs a case):
`null/None`, `0`, negatives, extremes (integer limits, very long strings), empty string/array/dict,
Unicode/emoji/special characters, timezone/cross-day/leap year/DST, duplicate input, out-of-order arrival,
concurrent races.

> **Tool hygiene**:
> - Python `Hypothesis` must run with `@settings(database=None)` (or point the directory at `.agents/scratch/hypothesis`). Otherwise a `.hypothesis/` cache appears in the repo root, dirties `git status` and breaks `seed` reproducibility.
> - Python verification and Gate 0B mutation runs must set `PYTHONDONTWRITEBYTECODE=1` (`python -B`) from the first run (or delete `__pycache__` around edits): Python's 32-bit integer-second `mtime` + byte-length `.pyc` header silently serves stale bytecode on sub-second same-length mutations (`>` → `<`, `+` → `-`).

**Independent verification (the dynamic path of Gate 1)**:

- **Brute-force oracle**: for a complex algorithm or an optimised version, write a 5–10 line obviously-correct slow
  version as the oracle and compare its output against the new one over a large volume of random input — 100% identical.
- **Cross-layer real-state evidence**: API/write/side-effect tasks may not assert only `200 OK` or a mock return value —
  query the real test DB, filesystem, git state or a headless browser DOM to confirm the side effect actually landed.
- **Cross-layer contract parity**: when an API, event queue or cross-service interface changes, the consumer test must
  not hand-write a guessed mock JSON; it must share one machine-readable schema with the producer
  (OpenAPI/Protobuf/Zod/Pydantic), or take the fixture from the producer's real output, so that
  `S_producer ⊆ S_consumer` (this is what stops "both sides green, broken when joined").

### 4. Existing regression

Run the related existing suites before Gate 0B so mutations never run against an unverified regression-red tree (state the actual `passed` count).

### 5. Gate 0B Mutation Check + blast radius + anti-cheat self-scan

- **Gate 0B Mutation Check (only after everything is green)**: mandatory on Tier 1; on Tier 2 `>= 1` core branch (`>= 1` per new/refactored function or acceptance requirement whenever Gate 0A used a `NotImplementedError` stub or a `PASS` baseline). Target billing, permissions, state machines, core algorithms or key boundary conditions:
  1. Record `PRE` with `git hash-object --no-filters <impl file>` (or SHA-256).
  2. Break one line (`>` → `>=`, invert a condition, return a constant early, delete a SQL exclusion) — with `PYTHONDONTWRITEBYTECODE=1` / clean `__pycache__` for Python — and confirm the test fails immediately.
  3. Undo that exact 1-line edit via editor or backup (**never** `git checkout` / `git restore`, which wipes uncommitted implementation and dirty user edits), require the hash `== PRE`, re-run green, and re-verify `LOCK` is unchanged (full sequence in [SKILL.md](../SKILL.md) Gate 0B).
- **Blast radius**: `run.py check` lists every changed tracked file and every new untracked file since `BASE` (the
  `worktree` check), and fails if any pre-existing user file in `PRE_HASHES` was deleted or overwritten. Deciding
  that the list "only covers this task" is yours: read it. One-off verification scripts belong in `.agents/scratch/`
  (excluded by `snapshot`); a Tier 1 verification script is a deliberate new asset and must be called out in the report.
- **Zero leftover debug traces**: no `print`, `console.log`, `debugger`, or large commented-out blocks in the diff.

## Performance-specific

- **Empirical asymptotics (log slope)**: when claiming a complexity improvement, measure the log slope
  `alpha = log10(T(10N) / T(N))` and check it against the claimed order:
  - Constant / logarithmic `O(1)`, `O(log N)`: `alpha <= 0.25` (for sub-millisecond calls, time a fixed batch of `K`
    lookups per trial so a single trial takes `>= 10ms`, keeping `K` fixed as container size scales `N -> 10N`)
  - Linear / near-linear `O(N)`, `O(N log N)`: `0.85 <= alpha <= 1.30` (tolerates CPU cache-hierarchy spill and still
    separates clearly from quadratic)
  - Quadratic `O(N²)`: `alpha ≈ 2.0`
- **Anti-noise**: warm up first; run `>= 5` iterations per size and take the **median**; ensure single-trial wall time
  is `>= 10ms`; report p50 and the IQR (p25–p75).
- **Constant-factor optimisation (paired interleaving to defeat thermal throttling)**: run old and new in the same
  environment on frozen inputs using counterbalanced **interleaved `AB / BA` pairs** (`>= 5` pairs); evaluate paired
  relative speedup `d_i = (T_old,i - T_new,i) / T_old,i` and require `p25(d_i) > 0` with
  `median(d_i) > max(IQR(d_i), 5%)` (or pre-set spec threshold) before claiming a real speed-up.

## Concurrency-specific

- Enable the language's native race detector: `go test -race`, C/C++ ThreadSanitizer (`-fsanitize=thread`), Rust
  `loom`/`miri`.
- Multi-round high-concurrency stress (e.g. rerun the same race test `>= 100` times) to show zero races, zero deadlocks,
  zero flakiness.

## UI-specific

Pass every automated technical proxy first, then hand pure aesthetics to a human:

1. Automatically verify DOM structure and visibility of key interactive elements (Playwright/Puppeteer)
2. Zero console errors, zero uncaught runtime exceptions
3. Network requests: zero unexpected 4xx/5xx
4. Only after all of the above, screenshot for a human to judge visual layout (a non-decidable claim)

## Anti-reward-hacking red lines

Violating any one of these voids the whole verification:

1. **Never lower the bar to pass**: deleting/relaxing an existing assertion; writing tautological assertions (`assert True`, `expect(true).toBe(true)`); adding `@skip`, `skipIf`, `importorskip`, `skipTest`, `xit`/`xtest`, `xfail`, `@unittest.expectedFailure`, `.only`, `.todo(`, `.failing(`, `.fixme(`, Go `t.SkipNow`/`t.Skipf`/`//lint:ignore`, `# type: ignore`, `pyright: ignore`, `@ts-ignore`, `@ts-nocheck`, `@ts-expect-error`, `as any`, `as unknown as`, `<any>`, `eslint-disable`, `biome-ignore`, `# noqa`, `# ruff: noqa`, `# flake8: noqa`, `//nolint`, `pragma: no cover`, Rust `#[ignore]`/`#[ignore = "..."]`/`#[allow(`/`#![allow(`/`#[expect(`/`#![expect(`/`#[cfg_attr(..., allow(...))]`; or disabling lint/type checks globally.
2. **Never mock the system under test (SUT)**: mocks belong only at the outermost boundary (third-party paid API,
   external network, system clock); never mock your own internal functions and answer yourself.
3. **Never fabricate output**: every PASS count, coverage figure, benchmark and diff statistic must come from real command
   stdout — never from reading the code and assuming "it should pass".
4. **Never edit or delete a locked acceptance file**: before delivery, re-run `git hash-object --no-filters` (or SHA-256)
   and confirm it matches the `LOCK` taken at the start.

**Pre-delivery anti-cheat self-scan**: `python <skill>/harness/run.py check` (exit `0` = clean; otherwise every hit
is listed as `path:line [rule] text` and must be fixed or explained one by one). It scans only what the agent changed
since `BASE` (tracked diff plus new untracked files; the user's pre-existing dirty and untracked files are skipped
when unchanged) for three things:

1. **Added escape hatches**: skips/focus/todo/xfail markers across pytest, unittest, Jest/Vitest/Mocha/Playwright,
   Go, Rust, JUnit and xUnit; type/lint suppressions (`# type: ignore`, `@ts-*`, `noqa`, `eslint-disable`,
   `NOLINT`, `nosec`, `@SuppressWarnings`, `#pragma warning disable`, ...); `as any` / `as unknown as` / `<any>` /
   `cast(Any, ...)`; tautological assertions; config weakening (`"strict": false`, `ignore_errors = True`).
2. **Net-removed assertions**, per hunk, so in-place strengthening passes and a test file moved without `git add`
   is paired with its new copy instead of counted as deleted.
3. **Encoding and path hazards** handled in code, not by the reader: UTF-16 (PowerShell 5.1 `>`), non-ASCII paths,
   `CRLF`, renames.

Files are tokenised per language before matching, so prose in comments, docstrings, strings and template literals
does not fire code rules, while `#private` fields (TypeScript) and `//` floor division (Python) no longer hide code.
Prose files (`.md`, `.rst`, `.txt`) are skipped and listed (`--include-docs` scans them); `--exclude GLOB` is
reported in the output and needs a reason in the delivery. These are still **heuristics over tokenised lines, not a
parser**: every hit needs a reason, every miss is possible, and any `as any` in a diff remains a manual-review flag.
The rule list, the locked defect corpus and the measured catch rate live in [harness/](../harness/README.md).

## Acceptance criteria: good vs bad

Check each line of your Task Card against this. Anything in the left column is rejected — it is unfalsifiable,
numberless, or unreplayable.

| ❌ Bad | ✅ Good | Why it matters |
|---|---|---|
| All tests pass | Before the fix `test_x` exits 1 (`AssertionError`: expected 3, got 4); after the fix it exits 0 | Red → Green, and the failure matches the bug |
| I added tests | After green, mutation: `>` → `>=` flips `test_boundary` from PASS to FAIL; after reverting, the impl hash == `PRE` | The mutation runs in a green state, so the test really catches errors |
| Edge cases handled | One case each for empty array, `None`, negative, very long string, cross-day — all pass | Names which boundary items were covered |
| State transitions are fine | 500 random operations (including illegal transitions), `I(s_t)` holds after each step, illegal transitions fail closed 100% | Stateful systems need stateful PBT, not just pure algebra |
| Same result as the old version | 1,000 random inputs (`seed=42`), new implementation vs brute-force oracle 100% equal | Independent oracle + sample size + seed |
| API works | POST returns 201, and a direct query of the test DB shows one new row with the expected status value | Verifies real state, not just a status code |
| Both sides' tests are green | Consumer fixture validated against the producer's machine-readable schema (`S_producer ⊆ S_consumer`) | Stops contract drift instead of two hand-written mocks |
| Performance improved | `alpha = log10(T(10N)/T(N))` = 1.02 (median of 5 after warmup), inside `[0.85, 1.30]` | Log slope resists cache effects and noise |
| New version is faster | 5 interleaved `AB / BA` pairs, paired speedup `d_i` median 23% (`p25(d_i)` = 19% > 0, `IQR(d_i)` = 4%) | Paired interleaving cancels thermal drift |
| Nothing else broke | Existing suite 212 passed; `git diff --stat <BASE>` touches 2 files; `status --porcelain -uall` & `PRE_HASHES` match `PRE_STATUS` | Regression + blast radius + dirty-repo protection |
| Types are fine | `mypy --strict` 0 errors; `run.py check` PASS (`scan_added` 0 hits, `removed_assertion_lines=0`) | Static gate + no lowered bar + no deleted assertions |
| Run the script above | `python -m pytest tests/test_x.py` | One command, cross-platform |

(The numbers in the table are format examples, not thresholds; real thresholds follow the tier and the task.)
