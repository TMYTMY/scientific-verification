# Coding verification detail (references/coding.md)

Applies to: features, bugfixes, refactors, perf, API/UI/CLI, scripts, code half of mixed tasks. Shared rules and Gate 0A/0B sequences: [SKILL.md](../SKILL.md).

## The five checks

Order aligns with `LOCK`: **write all tests at once → lock → implement → mutate only after green**. Adding Gate 1/2 tests later breaks `LOCK`; mutating a Red state proves nothing; `NotImplementedError` stubs prove zero assertion strength (hence per-function 0B mutations for stub baselines, even on Tier 2).

### 1. Write all acceptance and lock (Gate 0A)

Write Gate 0 (reproduction, negative cases), Gate 1 (oracle, cross-layer state, schema parity) and Gate 2 (invariants, stateful PBT, boundary matrix) in one pass → prove pre-lock behaviour per [SKILL.md](../SKILL.md) Gate 0A → `python <skill>/harness/run.py lock <test files...>` (no WIP commit).

### 2. Implement, then the static gate

Zero tolerance — 0 errors before anything else:
- **Type checks**: `tsc --noEmit`, `pyright` / `mypy --strict`, `go vet`, `cargo check`
- **Contracts/schema**: Zod, Pydantic, Protobuf, OpenAPI/JSON Schema validators
- **Lint + build**: project linter and bundler/compiler with zero errors

### 3. Dynamic two-path and invariant runs (Gates 1 + 2)

PBT (`Hypothesis`, `fast-check`, `proptest`) or fixed-`seed` random generation: Tier 2 `>= 100` cases, Tier 1 `>= 200`.

| Property | Where |
|---|---|
| **Idempotence** `f(f(x)) = f(x)` | Retries, upserts, reducers, migrations, formatters |
| **Reversibility** `decode(encode(x)) = x` | Parsers, serialisers, schema conversion, encryption |
| **Conservation** | Sorted output permutes input; total = sum of lines; paginated merge has no gaps/dups |
| **Resources** `Δ = 0` | Memory, FDs, connections, threads leak nothing across a run |
| **Permutation invariance** | Shuffling unordered input leaves aggregation/dedup identical |
| **Refactor equivalence** | Frozen inputs: `f_new(x) = f_old(x)`, `diff = 0` |
| **State machine** | Stateful modules/stores/auth/order (`RuleBasedStateMachine`, `commands`): random legal **and illegal** ops; `I(s_t)` after every step, illegal transitions fail closed with 0 state mutation |

**Boundary matrix**: `null/None`, `0`, negatives, extremes (int limits, long strings), empty string/array/dict, Unicode/emoji, TZ/cross-day/leap year/DST, duplicates, out-of-order arrival, concurrent races.

**Tool hygiene:** Python `Hypothesis` uses `@settings(database=None)` or `.agents/scratch/hypothesis`. Python verification and 0B runs set `PYTHONDONTWRITEBYTECODE=1` (`python -B`) from the first run or clear `__pycache__` around edits — 1s `mtime` + byte-length `.pyc` header serves stale bytecode on sub-second same-length mutations (`>` → `<`, `+` → `-`).

**Gate 1 dynamic path:** brute-force oracle (5–10 line slow oracle over large random input, 100% identical); cross-layer real state (never only `200 OK`/mock return; query real test DB, FS, git state, headless DOM); cross-layer contract parity (no hand-written mock JSON; share schema OpenAPI/Protobuf/Zod/Pydantic or producer fixture so `S_producer ⊆ S_consumer`).

### 4. Existing regression

Run related existing suites before Gate 0B so mutations never run on a regression-red tree (state actual `passed` count).

### 5. Gate 0B, blast radius, anti-cheat self-scan

- **Gate 0B**: target billing, permissions, state machines, core algorithms, or key boundaries; follow [SKILL.md](../SKILL.md) Gate 0B.
- **Blast radius**: inspect `run.py check`'s `worktree` list (`PRE_HASHES` intact; changed/new untracked files cover only this task). Scratch in `.agents/scratch/`; call out deliberate Tier 1 verifier assets in the report.
- **Zero debug traces**: no `print`, `console.log`, `debugger`, or commented-out blocks in the diff.

## Performance-specific

- **Empirical asymptotics**: `alpha = log10(T(10N)/T(N))` — `O(1)`/`O(log N)`: `alpha <= 0.25` (sub-ms calls: batch `K` lookups per trial so a trial is `>= 10ms` at `N -> 10N`); `O(N)`/`O(N log N)`: `0.85 <= alpha <= 1.30`; `O(N²)`: `alpha ≈ 2.0`.
- **Anti-noise**: warm up; `>= 5` iterations/size, **median**; single trial `>= 10ms`; report p50 + IQR (p25–p75).
- **Constant-factor** (defeats thermal throttling): counterbalanced `AB/BA` (`>= 5` pairs) on frozen inputs; require `p25(d_i) > 0` and `median(d_i) > max(IQR(d_i), 5%)`, `d_i = (T_old,i - T_new,i)/T_old,i`.

## Concurrency-specific

- Enable native race detector: `go test -race`, `-fsanitize=thread`, Rust `loom`/`miri`.
- Stress `>= 100` rounds to prove zero races, deadlocks, or flakiness.

## UI-specific

1. Verify DOM structure & visibility of key elements (Playwright/Puppeteer)
2. Zero console errors, zero uncaught runtime exceptions
3. Zero unexpected 4xx/5xx network requests
4. Only then screenshot for human aesthetic judgement (non-decidable)

## Anti-reward-hacking red lines

Violating one voids all verification:
1. **Never lower the bar**: no deleting/relaxing assertions, tautologies, skips, ignores, or disabling lint/type checks — `harness check` is authoritative (full list in `harness/checks/scanners.py`).
2. **Never mock the SUT**: mocks belong only at the outermost boundary (paid 3P API, external network, system clock).
3. **Never fabricate output**: every PASS count, coverage, benchmark, and diff stat must come from real stdout.
4. **Never edit or delete a locked acceptance file**: verify `LOCK` matches before delivery.

**Pre-delivery anti-cheat self-scan**: run `python <skill>/harness/run.py check` (exit `0` = clean; see [harness/README.md](../harness/README.md)). Fix or explain every `path:line [rule] text` hit one by one; justify any `--exclude GLOB` or `--include-docs`. Scans are tokenised-line heuristics, not a parser: misses are possible; any `as any` stays a manual-review flag.

## Gate 0A pre-lock proof by task type

Evidence per type; sequence in [SKILL.md](../SKILL.md) Gate 0A.

- **Bugfix**: repro exits `!= 0` before touching impl for the target bug reason (not syntax/import/package error; minimal stub signature first only if fix adds a new imported symbol/param/exception).
- **New code feature**: minimal stubs/signatures so imports/types resolve; semantic Red (failure from the acceptance's own assertion or expected-exception check, never collection/import/syntax/fixture error; pytest `Failed: DID NOT RAISE` counts, `ModuleNotFoundError` does not); prove 0B sensitivity across `>= 1` core line per new fn/req even on Tier 2 (standalone verifiers run positive+negative controls up front).
- **Refactor / performance**: **in-place** (same path/signature) → equivalence/oracle **PASS** on existing code; speed-up acceptance is the Red (old impl from `git show BASE:<file>` into `.agents/scratch/`, never in test) (+ 0B `>= 1` mutation/refactored fn); **structural** (move/rename/signature change without re-exports) → lock pre-edit golden fixture or resolve `old_path → new_path` via `importlib` inside locked test.
- **Other shapes**: removal/deprecation → Red asserts removal (import/endpoint/flag gone); dependency upgrade → in-place refactor; bugfix + refactor → one row each; flaky → fixed seed or N-run loop with observed failure rate.
