# Coding verification detail (references/coding.md)

Applies to: feature work, bugfixes, refactors, algorithms/performance, API, UI, CLI, automation scripts, and the code
half of mixed tasks (DAG/ETL/export programs).
Shared rules (three claim types, two-axis tiering, four gates, Task Card, bounded self-healing, HITL) live in
[SKILL.md](../SKILL.md); this file covers coding specifics only. The full commands for `PRE` revert verification, the
`LOCK` fingerprint and the `.git/info/exclude` setup stay in [SKILL.md](../SKILL.md) Gate 0A / Gate 0B / Gate 3 and are
not repeated here.

## The five checks (in order; you may not call it done before all pass)

The order is deliberately aligned with `LOCK`: **write every test at once → lock → implement → mutate only after green**.
That avoids both "adding Gate 1/2 tests later blows up the LOCK" and "mutating a Red half-finished state proves nothing".

### 1. Write all acceptance and lock (Gate 0A)

Write, in one pass, the tests needed by Gate 0 (reproduction, positive/negative controls), Gate 1 (brute-force oracle,
cross-layer real state, two-path queries) and Gate 2 (invariants, boundary matrix); then run the controls for real; then
record the `LOCK` fingerprint (commands in [SKILL.md](../SKILL.md) Gate 0A).

- **Bugfix (Red → Green)**: run the reproduction test first and keep the FAIL stdout; confirm the failure reason matches
  the target bug description (not `ImportError`, a wrong path, or a syntax typo); it turns green only after the fix.
- **New feature**: both a positive control (knowingly invalid input must fail) and a negative control (known-good input
  raises zero false alarms), each with a real run recorded.
- **Fingerprint lock**: once the tests exist and their ability to fail is proven, record `LOCK` with
  `git hash-object <test files...>` (or Python SHA-256). **Do not create a failing WIP git commit just to lock them.**

### 2. Implement, then the static gate

Zero tolerance — 0 errors before anything else:

- **Type checks**: `tsc --noEmit`, `pyright` / `mypy --strict`, `go vet`, `cargo check`
- **Contracts/schema**: Zod, Pydantic, OpenAPI/JSON Schema validators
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

> **Tool hygiene**: Python `Hypothesis` must run with `@settings(database=None)` (or point the directory at
> `.agents/scratch/hypothesis`). Otherwise a `.hypothesis/` cache appears in the repo root, dirties `git status` and
> breaks `seed` reproducibility.

**Independent verification (the dynamic path of Gate 1)**:

- **Brute-force oracle**: for a complex algorithm or an optimised version, write a 5–10 line obviously-correct slow
  version as the oracle and compare its output against the new one over a large volume of random input — 100% identical.
- **Cross-layer real-state evidence**: API/write/side-effect tasks may not assert only `200 OK` or a mock return value —
  query the real test DB, filesystem, git state or a headless browser DOM to confirm the side effect actually landed.
- **Cross-layer contract parity**: when an API, event queue or cross-service interface changes, the consumer test must
  not hand-write a guessed mock JSON; it must share one machine-readable schema with the producer
  (OpenAPI/Protobuf/Zod/Pydantic), or take the fixture from the producer's real output, so that
  `S_producer ⊆ S_consumer` (this is what stops "both sides green, broken when joined").

### 4. Gate 0B Mutation Check (only after everything is green)

Mandatory on Tier 1, at least one spot on Tier 2. Target billing, permissions, state machines, core algorithms or key
boundary conditions:

1. Record `PRE` with `git hash-object <impl file>` (or SHA-256).
2. Break one line (`>` → `>=`, invert a condition, return a constant early, delete a SQL exclusion) and confirm the test
   fails immediately.
3. Restore the file and require the hash `== PRE`; re-run to confirm green; finally re-verify the `LOCK` fingerprint is
   unchanged (full sequence in [SKILL.md](../SKILL.md) Gate 0B).

### 5. Regression + blast radius + anti-cheat self-scan

- **Existing regression**: run the related existing suites and show that nothing broke (state the actual `passed` count).
- **Blast radius, both checks** (`git diff` does not see files that were never `git add`ed, so run both):
  1. `git diff --stat <BASE>` (`BASE` = the pre-work commit, or a `git stash create` snapshot when the worktree was
     dirty): confirm tracked changes only cover this task.
  2. `git status --short`: compare against the opening `PRE_STATUS` and confirm **no unrelated untracked files were
     added** (temp scripts, `.bak`, test dumps) and **no pre-existing user change was deleted or reverted**. One-off
     verification scripts belong in `.agents/scratch/` (setup in [SKILL.md](../SKILL.md) Gate 3); a Tier 1 verification
     script is a deliberate new asset and must be called out in the report.
- **Zero leftover debug traces**: no `print`, `console.log`, `debugger`, or large commented-out blocks in the diff.

## Performance-specific

- **Empirical asymptotics (log slope)**: when claiming a complexity improvement, measure the log slope
  `alpha = log10(T(10N) / T(N))` and check it against the claimed order:
  - Linear / near-linear `O(N)`, `O(N log N)`: `0.85 <= alpha <= 1.30` (tolerates CPU cache-hierarchy spill and still
    separates clearly from quadratic)
  - Quadratic `O(N²)`: `alpha ≈ 2.0`
- **Anti-noise**: warm up first; run `>= 5` iterations per size and take the **median**; make `N` large enough that a
  single run takes `>= 10ms`; report p50 and the IQR (p25–p75).
- **Constant-factor optimisation (interleave to defeat thermal throttling)**: run old and new in the same environment on
  the same frozen input **interleaved** (`old → new → old → new`, at least 5 pairs); the two versions' IQRs (p25–p75)
  must not overlap (or the median improvement must exceed `2 × IQR`) before claiming a real speed-up.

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

1. **Never lower the bar to pass**: deleting/relaxing an existing assertion; adding `@skip`, `xfail`, `.only`, `.todo(`,
   `# type: ignore`, `@ts-ignore`, `@ts-nocheck`, `@ts-expect-error`, `as any`, `eslint-disable`, `biome-ignore`,
   `# noqa`, `pragma: no cover`, Rust `#[ignore]`/`#[allow(`; or disabling lint/type checks globally.
2. **Never mock the system under test (SUT)**: mocks belong only at the outermost boundary (third-party paid API,
   external network, system clock); never mock your own internal functions and answer yourself.
3. **Never fabricate output**: every PASS count, coverage figure, benchmark and diff statistic must come from real command
   stdout — never from reading the code and assuming "it should pass".
4. **Never edit or delete a locked acceptance file**: before delivery, re-run `git hash-object` (or SHA-256) and confirm
   it matches the `LOCK` taken at the start.

**Pre-delivery anti-cheat self-scan** (run all three; output must be empty / exit 0, or every hit explained in the
report):

```bash
# 1) Scan added code lines relative to BASE (only "+"; removing old tech debt no longer false-positives; prints hits, exit 1)
python -c "import subprocess,re,sys;pat=re.compile(r'skip\(|Skip\(|mark\.skip|xfail|\.only\(|\.todo\(|type:\s*ignore|ts-ignore|ts-nocheck|ts-expect-error|as any|eslint-disable|biome-ignore|#\s*noqa|pragma:\s*no\s*cover|#\[ignore\]|#\[allow\(');diff=subprocess.check_output(['git','diff','-U0',sys.argv[1]],text=True,encoding='utf-8',errors='replace');hits=[l for l in diff.splitlines() if l.startswith('+') and not l.startswith('+++') and pat.search(l)];print('\n'.join(hits)) if hits else None;sys.exit(1 if hits else 0)" <BASE>

# 2) Scan files added in this task (pass the new file paths; prints hits, exit 1)
python -c "import pathlib,re,sys;pat=re.compile(r'skip\(|Skip\(|mark\.skip|xfail|\.only\(|\.todo\(|type:\s*ignore|ts-ignore|ts-nocheck|ts-expect-error|as any|eslint-disable|biome-ignore|#\s*noqa|pragma:\s*no\s*cover|#\[ignore\]|#\[allow\(');hits=[f'{f}:{i}:{l.strip()}' for f in sys.argv[1:] for i,l in enumerate(pathlib.Path(f).read_text(encoding='utf-8',errors='replace').splitlines(),1) if pat.search(l)];print('\n'.join(hits)) if hits else None;sys.exit(1 if hits else 0)" <new file paths...>

# 3) Deleted-assertion check (keyword scans cannot see "assert removed"; removal count must be 0 or explained line by line)
python -c "import subprocess,sys;d=subprocess.check_output(['git','diff','-U0',sys.argv[1]],text=True,encoding='utf-8',errors='replace');rm=[l for l in d.splitlines() if l.startswith('-') and not l.startswith('---') and ('assert' in l or 'expect(' in l or 'should' in l)];print('\n'.join(rm)) if rm else None;print(f'removed_assertion_lines={len(rm)}');sys.exit(1 if rm else 0)" <BASE>
```

(Notes: scans 1 and 2 deliberately use `skip\(` and `mark\.skip` rather than the bare word `skip`, so pandas'
`skipna=`/`skiprows=` do not false-positive. Scan 3 exists because an added-lines-only scan is blind to a quietly deleted
assertion — it counts removed lines and must be explained if non-zero. Any remaining hit must be explained individually.)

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
| New version is faster | 5 interleaved old/new pairs, median 23% better, IQRs do not overlap | Interleaving defeats thermal throttling |
| Nothing else broke | Existing suite 212 passed; `git diff --stat` touches 2 files; `git status --short` shows zero new junk vs `PRE_STATUS` | Regression + blast radius + dirty-repo protection |
| Types are fine | `mypy --strict` 0 errors; all three anti-cheat scans clean, `removed_assertion_lines=0` | Static gate + no lowered bar + no deleted assertions |
| Run the script above | `python -m pytest tests/test_x.py` | One command, cross-platform |

(The numbers in the table are format examples, not thresholds; real thresholds follow the tier and the task.)
