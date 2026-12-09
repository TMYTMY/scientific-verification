# Coding verification detail (references/coding.md)

Applies to: feature work, bugfixes, refactors, algorithms/performance, API, UI, CLI, automation scripts, and the code
half of mixed tasks (DAG/ETL/export programs).
Shared rules (three claim types, two-axis tiering, four gates, Task Card, bounded self-healing, HITL) live in
[SKILL.md](../SKILL.md); this file covers coding specifics only.

## The five checks (in order; you may not call it done before all pass)

### 1. Static gate (the static path of Gate 1)

Zero tolerance — 0 errors before anything else:

- **Type checks**: `tsc --noEmit`, `pyright` / `mypy --strict`, `go vet`, `cargo check`
- **Contracts/schema**: Zod, Pydantic, OpenAPI/JSON Schema validators
- **Lint + build**: the project's own linter and bundler/compiler with zero errors

### 2. Falsification and non-invasive locking (Gate 0)

- **Bugfix (Red → Green)**: run the reproduction test first and keep the FAIL stdout; confirm the failure reason matches
  the target bug description (not `ImportError`, a wrong path, or a syntax typo); it turns green only after the fix.
- **Mutation Check**: for billing, permissions, state machines, core algorithms or key boundary conditions, temporarily
  break one line of the implementation (e.g. `>` → `>=`, invert a condition, return a constant early); the test must fail
  immediately; revert after confirming. Mandatory on Tier 1, at least one spot on Tier 2.
  - **Revert verification**: before breaking, record `PRE` with `git hash-object <impl file>`; after reverting, the same
    command must equal `PRE` (see [SKILL.md](../SKILL.md) Gate 0).
- **Fingerprint lock**: once the tests exist and their ability to fail is proven, record the `LOCK` fingerprint with
  `git hash-object <test files...>` (or Python SHA-256) (see [SKILL.md](../SKILL.md) Gate 0). **Do not create a failing
  WIP git commit just to lock the tests.**

### 3. Invariants + boundary matrix (Gate 2)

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

**Boundary matrix** (pick what applies to the input types; every applicable item needs a case):
`null/None`, `0`, negatives, extremes (integer limits, very long strings), empty string/array/dict,
Unicode/emoji/special characters, timezone/cross-day/leap year/DST, duplicate input, out-of-order arrival,
concurrent races.

### 4. Independent verification (the dynamic path of Gate 1)

- **Brute-force oracle**: for a complex algorithm or an optimised version, write a 5–10 line obviously-correct slow
  version as the oracle and compare its output against the new one over a large volume of random input — 100% identical.
- **Cross-layer real-state evidence**: API/write/side-effect tasks may not assert only `200 OK` or a mock return value —
  query the real test DB, filesystem, git state or a headless browser DOM to confirm the side effect actually landed.

### 5. Regression + blast radius (including untracked new files)

- **Existing regression**: run the related existing suites and show that nothing broke (state the actual `passed` count).
- **Blast radius, both checks** (`git diff` does not see files that were never `git add`ed, so run both):
  1. `git diff --stat <BASE>` (`BASE` = `HEAD` before starting): confirm tracked changes only cover this task.
  2. `git status --short`: confirm the worktree holds **no unrelated untracked files** (temp verification scripts, `.bak`,
     test dumps). One-off multi-step verification scripts belong in `.agents/scratch/` (already excluded via
     `.git/info/exclude`, see [SKILL.md](../SKILL.md) Gate 3), never in the repo's `scripts/`; a Tier 1 verification
     script is a deliberate new asset and must be called out in the report.
- **Zero leftover debug traces**: no `print`, `console.log`, `debugger`, or large commented-out blocks in the diff.

## Performance-specific

- **Empirical asymptotics**: when claiming a complexity improvement, measure `T(10N) / T(N)` and check it matches the
  claimed order (`O(N)` ≈ 10, `O(N log N)` ≈ 11–12, `O(N²)` ≈ 100).
- **Anti-noise**: warm up first; run `>= 5` iterations per size and take the **median**; make `N` large enough that a
  single run takes `>= 10ms` so fixed startup cost cannot mask the real complexity; report p50/p99 or a range.
- **Constant-factor optimisation**: run old and new versions in the same environment on the same frozen input `>= 5`
  times each; report median improvement percentage and spread.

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

1. **Never lower the bar to pass**: deleting/relaxing an existing assertion; adding `@skip`, `xfail`, `.only`,
   `# type: ignore`, `@ts-ignore`, `@ts-nocheck`, `as any`, `eslint-disable`, `# noqa`; or disabling lint/type checks
   globally.
2. **Never mock the system under test (SUT)**: mocks belong only at the outermost boundary (third-party paid API,
   external network, system clock); never mock your own internal functions and answer yourself.
3. **Never fabricate output**: every PASS count, coverage figure, benchmark and diff statistic must come from real command
   stdout — never from reading the code and assuming "it should pass".
4. **Never edit a locked acceptance file**: before delivery, re-run `git hash-object` (or SHA-256) and confirm it matches
   the `LOCK` taken at the start.

**Pre-delivery anti-cheat self-scan** (must cover both tracked changes and new untracked files; output must be empty, or
every hit explained as legitimate in the report):

```bash
# 1) Scan tracked changes relative to BASE (works in PowerShell and bash)
git diff <BASE> --stat -G "skip\(|Skip\(|mark\.skip|xfail|\.only\(|type: ?ignore|ts-ignore|ts-nocheck|as any|eslint-disable|noqa"

# 2) Scan files added in this task (so new files cannot slip through)
git grep --no-index -n -E "skip\(|Skip\(|mark\.skip|xfail|\.only\(|type: ?ignore|ts-ignore|ts-nocheck|as any|eslint-disable|noqa" -- <new file paths...>
```

(Note: `git grep --no-index` returns `exit 1` when nothing matches — that is the normal "zero violations" result. The
regex deliberately uses `skip\(` and `mark\.skip` rather than the bare word `skip`, to avoid matching pandas'
`skipna=`/`skiprows=`; any remaining hit must be explained one by one.)

## Acceptance criteria: good vs bad

Check each line of your Task Card against this. Anything in the left column is rejected — it is unfalsifiable,
numberless, or unreplayable.

| ❌ Bad | ✅ Good | Why it matters |
|---|---|---|
| All tests pass | Before the fix `test_x` exits 1 (`AssertionError`: expected 3, got 4); after the fix it exits 0 | Red → Green, and the failure matches the bug |
| I added tests | Mutation: `>` → `>=` makes `test_boundary` exit 1; after reverting, the impl file hash == `PRE` | Proves the test actually catches errors |
| Edge cases handled | One case each for empty array, `None`, negative, very long string, cross-day — all pass | Names which boundary items were covered |
| Same result as the old version | 1,000 random inputs (`seed=42`), new implementation vs brute-force oracle 100% equal | Independent oracle + sample size + seed |
| API works | POST returns 201, and a direct query of the test DB shows one new row with the expected status value | Verifies real state, not just a status code |
| Performance improved | `T(10N)/T(N)` = 10.3 (median of 5 after warmup), consistent with O(N) | Ratio plus iteration count |
| Nothing else broke | Existing suite 212 passed; `git diff --stat` touches 2 files; `git status --short` clean | Regression + blast radius both quantified |
| Types are fine | `mypy --strict` 0 errors; the two anti-cheat scans return 0 hits | Static gate + no lowered bar |
| Run the script above | `python -m pytest tests/test_x.py` | One command, cross-platform |

(The numbers in the table are format examples, not thresholds; real thresholds follow the tier and the task.)
