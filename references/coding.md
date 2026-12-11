# Coding verification detail (references/coding.md)

Applies to: features, bugfixes, refactors, perf, API, UI, CLI, scripts, and the code half of mixed tasks. Shared rules and Gate 0A/0B sequences: [SKILL.md](../SKILL.md).

## The five checks

Order aligns with `LOCK`: **write all tests at once → lock → implement → mutate only after green**.
Adding Gate 1/2 tests later breaks `LOCK`, mutating a Red state proves nothing, and `NotImplementedError` stubs prove zero assertion strength (hence per-function 0B mutations for stub baselines, even on Tier 2).

### 1. Write all acceptance and lock (Gate 0A)

Write Gate 0 (reproduction, negative cases), Gate 1 (oracle, cross-layer state, schema parity) and Gate 2 (invariants, stateful PBT, boundary matrix) in one pass → prove pre-lock behaviour per [SKILL.md](../SKILL.md) Gate 0A → `python <skill>/harness/run.py lock <test files...>` (no WIP commit).

### 2. Implement, then the static gate

Zero tolerance — 0 errors before anything else:
- **Type checks**: `tsc --noEmit`, `pyright` / `mypy --strict`, `go vet`, `cargo check`
- **Contracts/schema**: Zod, Pydantic, Protobuf, OpenAPI/JSON Schema validators
- **Lint + build**: project linter and bundler/compiler with zero errors

### 3. Dynamic two-path and invariant runs (Gates 1 + 2)

Use PBT (`Hypothesis`, `fast-check`, `proptest`) or fixed-`seed` random generation: Tier 2 `>= 100` cases, Tier 1 `>= 200` cases.

| Property | Where it applies |
|---|---|
| **Idempotence** `f(f(x)) = f(x)` | Retries, upserts, state reducers, DB migrations, formatters |
| **Reversibility** `decode(encode(x)) = x` | Parsers, serialisers, schema conversion, encryption, compression |
| **Conservation** | Sorted output permutes input; total = sum of line items; paginated merge has no gaps/dups |
| **Resources** `Δ = 0` | Memory, FDs, DB connections, threads/async tasks leak nothing across a run |
| **Permutation invariance** | Shuffling unordered input yields identical aggregation or dedup results |
| **Refactor equivalence** | Frozen input set: `f_new(x) = f_old(x)`, `diff = 0` |
| **State-machine transitions** | Stateful modules/stores/auth/order flows (`RuleBasedStateMachine`, `commands`): random legal **and illegal** ops; `I(s_t)` holds after every step, illegal transitions fail closed with 0 state mutation |

**Boundary matrix** (every applicable item needs a case): `null/None`, `0`, negatives, extremes (int limits, very long strings), empty string/array/dict, Unicode/emoji/special chars, TZ/cross-day/leap year/DST, duplicates, out-of-order arrival, concurrent races.

**Tool hygiene:**
- Python `Hypothesis` must use `@settings(database=None)` or `.agents/scratch/hypothesis` (prevents `.hypothesis/` repo pollution and preserves `seed` reproducibility).
- Python verification and Gate 0B runs must set `PYTHONDONTWRITEBYTECODE=1` (`python -B`) from the first run or delete `__pycache__` around edits: Python's 32-bit 1s `mtime` + byte-length `.pyc` header serves stale bytecode on sub-second same-length mutations (`>` → `<`, `+` → `-`).

**Independent verification (Gate 1 dynamic path):**
- **Brute-force oracle**: compare complex/optimised impl against a 5–10 line obviously-correct slow oracle over large random input — 100% identical.
- **Cross-layer real state**: never assert only `200 OK` or a mock return; query real test DB, FS, git state, or headless browser DOM.
- **Cross-layer contract parity**: never hand-write guessed mock JSON; share one machine-readable schema (OpenAPI/Protobuf/Zod/Pydantic) or take the fixture from the producer's real output so `S_producer ⊆ S_consumer` (stops "both sides green, broken when joined").

### 4. Existing regression

Run related existing suites before Gate 0B so mutations never run on a regression-red tree (state actual `passed` count).

### 5. Gate 0B Mutation Check + blast radius + anti-cheat self-scan

- **Gate 0B**: target billing, permissions, state machines, core algorithms, or key boundaries; follow [SKILL.md](../SKILL.md) Gate 0B.
- **Blast radius**: inspect `run.py check`'s `worktree` list (`PRE_HASHES` intact; changed/new untracked files cover only this task). Scratch scripts live in `.agents/scratch/`; call out deliberate Tier 1 verifier assets in the report.
- **Zero debug traces**: no `print`, `console.log`, `debugger`, or large commented-out blocks in the diff.

## Performance-specific

- **Empirical asymptotics**: measure `alpha = log10(T(10N) / T(N))` — `O(1)`/`O(log N)`: `alpha <= 0.25` (for sub-ms calls, time a fixed batch of `K` lookups per trial so a single trial takes `>= 10ms` as `N -> 10N`); `O(N)`/`O(N log N)`: `0.85 <= alpha <= 1.30` (tolerates cache spill while separating from quadratic); `O(N²)`: `alpha ≈ 2.0`.
- **Anti-noise**: warm up first; `>= 5` iterations/size, take **median**; single trial `>= 10ms`; report p50 and IQR (p25–p75).
- **Constant-factor** (defeats thermal throttling): counterbalanced interleaved `AB / BA` (`>= 5` pairs) on frozen inputs; require `p25(d_i) > 0` and `median(d_i) > max(IQR(d_i), 5%)` where `d_i = (T_old,i - T_new,i) / T_old,i`.

## Concurrency-specific

- Enable native race detector: `go test -race`, `-fsanitize=thread`, Rust `loom`/`miri`.
- Stress `>= 100` rounds to prove zero races, deadlocks, or flakiness.

## UI-specific

1. Verify DOM structure & visibility of key elements (Playwright/Puppeteer)
2. Zero console errors, zero uncaught runtime exceptions
3. Zero unexpected 4xx/5xx network requests
4. Only then screenshot for human aesthetic judgement (non-decidable)

## Anti-reward-hacking red lines

Violating any one voids the whole verification:
1. **Never lower the bar**: no deleting/relaxing assertions; no tautologies (`assert True`, `expect(true).toBe(true)`); no `@skip`/`skipIf`/`importorskip`/`skipTest`/`xit`/`xtest`/`xfail`/`expectedFailure`/`.only`/`.todo(`/`.failing(`/`.fixme(`/Go `t.SkipNow`/`t.Skipf`/`//lint:ignore`; no `# type: ignore`/`pyright: ignore`/`@ts-ignore`/`@ts-nocheck`/`@ts-expect-error`/`as any`/`as unknown as`/`<any>`/`eslint-disable`/`biome-ignore`/`# noqa`/`# ruff: noqa`/`# flake8: noqa`/`//nolint`/`pragma: no cover`; no Rust `#[ignore]`/`#[allow(`/ `#![allow(`/ `#[expect(`/ `#![expect(`/ `#[cfg_attr(..., allow(...))]`; no disabling lint/type checks globally.
2. **Never mock the SUT**: mocks belong only at the outermost boundary (paid 3P API, external network, system clock).
3. **Never fabricate output**: every PASS count, coverage, benchmark, and diff stat must come from real stdout.
4. **Never edit or delete a locked acceptance file**: verify `LOCK` matches before delivery.

**Pre-delivery anti-cheat self-scan**: run `python <skill>/harness/run.py check` (exit `0` = clean; full rules in [harness/README.md](../harness/README.md) / `harness/checks/scanners.py`). Fix or explain every `path:line [rule] text` hit one by one; justify any `--exclude GLOB` or `--include-docs`. Scans are tokenised-line heuristics, not a parser: misses are possible; any `as any` stays a manual-review flag.

## Acceptance criteria: good vs bad

Left-column items are rejected (unfalsifiable, numberless, or unreplayable):

| ❌ Bad | ✅ Good |
|---|---|
| All tests pass | Before fix `test_x` exits 1 (`AssertionError`: expected 3, got 4); after fix exits 0 |
| I added tests | Post-green mutation `>` → `>=` flips `test_boundary` PASS → FAIL; edit-revert hash == `PRE` |
| Edge cases / state fine | Boundary matrix + 500 random ops (incl. illegal): `I(s_t)` holds, illegal ops fail closed |
| Same result / API works | 1,000 random inputs (`seed=42`) == brute-force oracle; POST 201 + DB row verified; `S_producer ⊆ S_consumer` |
| Faster | `alpha = 1.02` in `[0.85, 1.30]`; 5 `AB/BA` pairs: `d_i` median 23% (`p25` 19% > 0, `IQR` 4%) |
| Nothing broke / types fine | Suite 212 passed; `git diff --stat <BASE>` 2 files; `mypy --strict` 0 err; `run.py check` PASS (`scan_added=0`, `removed_assertion_lines=0`) |
| Run script above | `python -m pytest tests/test_x.py` |

(Numbers are format examples, not thresholds.)

## Gate 0A pre-lock proof by task type (detail)

Evidence rules per type; the cap and the sequence are in [SKILL.md](../SKILL.md) Gate 0A.

- **Bugfix**: repro exits `!= 0` before touching impl for target bug reason (not syntax/import/package error; add minimal stub signature first only if fix adds a new imported symbol/param/exception).
- **New code feature**: add minimal stubs/signatures so imports/types resolve, run once for clean collection + semantic Red (a failure raised by the acceptance's own assertion or expected-exception check, never a collection/import/syntax/fixture error; e.g. pytest `Failed: DID NOT RAISE` counts, `ModuleNotFoundError` does not); prove 0B sensitivity across `>= 1` core line per new fn/req even on Tier 2 (standalone verifiers run positive+negative controls up front).
- **Refactor / performance**: **in-place** (same path/signature) → equivalence/oracle tests **PASS** on existing code; a speed-up acceptance is the Red part (old impl for the A/B comparison comes from `git show BASE:<file>` into `.agents/scratch/`, never copied into the test) (+ 0B `>= 1` mutation/refactored fn); **structural** (move/rename/signature change without re-exports) → lock pre-edit golden fixture or resolve `old_path → new_path` via `importlib` inside locked test.
- **Other shapes**: removal/deprecation → Red = acceptance asserting the removal (import/endpoint/flag gone); dependency upgrade → in-place refactor; bugfix + refactor → prove each part by its own row; flaky bug → Red via fixed seed or an N-run loop with the observed failure rate.
