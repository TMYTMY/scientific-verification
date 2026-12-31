# Coding verification detail (references/coding.md)

Pure code & code half of mixed tasks. Shared rules / Gate 0A–0B: [SKILL.md](./strict.md).

## The five checks

Order matches `LOCK`: **write tests → lock → impl → mutate after green**. Adding tests later breaks `LOCK`; mutating Red proves nothing; `NotImplementedError` stubs prove zero strength (so per-fn 0B even on T2).

### 1. Write required acceptance and lock (Gate 0A)

Write all required acceptance in one pass (Tier 1: Gate 0 + Gate 1 + Gate 2; Tier 2: Gate 0 + Gate 1 or Gate 2) → prove pre-lock behaviour per [SKILL.md](./strict.md) Gate 0A → `python <skill>/harness/run.py lock <test files...>` (no WIP commit).

### 2. Static gate (0 errors)

- **Types**: `tsc --noEmit`, `pyright`/`mypy --strict`, `go vet`, `cargo check`
- **Contracts**: Zod, Pydantic, Protobuf, OpenAPI/JSON Schema
- **Lint + build**: linter and bundler/compiler, zero errors

### 3. Dynamic two-path & invariant runs (Tier 1: Gates 1 + 2; Tier 2: >= 1)

PBT (`Hypothesis`, `fast-check`, `proptest`) or fixed-`seed` random input: Tier 2 `>= 100`, Tier 1 `>= 200`.

| Property | Where |
|---|---|
| **Idempotence** `f(f(x))=f(x)` | Retries, upserts, reducers, migrations, formatters |
| **Reversibility** `decode(encode(x))=x` | Parsers, serialisers, conversion, crypto |
| **Conservation** | Sorted permutes input; total = sum of lines; merge has no gaps/dups |
| **Resources** `Δ=0` | Memory, FDs, DB conns, threads/tasks leak nothing |
| **Permutation** | Shuffling unordered input keeps aggregation/dedup equal |
| **Refactor equiv.** | Frozen inputs: `f_new(x)=f_old(x)`, `diff=0` |
| **State machine** | Stateful stores/auth/orders (`RuleBasedStateMachine`, `commands`): legal **+ illegal** ops; `I(s_t)` holds, illegal fails closed (0 mutation) |

**Boundary matrix**: `null/None`, `0`, negatives, extremes (limits, long strings), empty str/list/dict, Unicode/emoji, TZ/cross-day/leap/DST, duplicates, out-of-order, races.

**Tool hygiene:** Python `Hypothesis`: `@settings(database=None)` or `.agents/scratch/hypothesis`. Python/0B runs: set `PYTHONDONTWRITEBYTECODE=1` (`python -B`) or clear `__pycache__` — 1s `mtime` + length `.pyc` header serves stale bytecode on same-length edits (`>`→`<`, `+`→`-`).

**Gate 1 dynamic path:** brute-force oracle (5–10 line slow oracle, 100% match on random input); real cross-layer state (never only `200 OK`/mock; query real test DB/FS/git/DOM); shared contract schema (OpenAPI/Protobuf/Zod/Pydantic or producer fixture so `S_producer ⊆ S_consumer`, no guessed mock JSON).

### 4. Existing regression

Run related suites before 0B (report real `passed` count).

### 5. Gate 0B, blast radius, anti-cheat scan

- **0B**: target billing, auth, state machines, core algos, boundaries ([SKILL.md](./strict.md) Gate 0B).
- **Blast radius**: check `run.py check` `worktree` list (`PRE_HASHES` ok; task files only). Scratch in `.agents/scratch/`; note deliberate T1 verifiers.
- **No debug traces**: no `print`, `console.log`, `debugger`, or commented-out blocks.

## Performance

- **Asymptotics**: `alpha = log10(T(10N)/T(N))` — `O(1)`/`O(log N)`: `alpha <= 0.25` (sub-ms: batch `K` calls so trial `>= 10ms`); `O(N)`/`O(N log N)`: `0.85 <= alpha <= 1.30`; `O(N²)`: `alpha ≈ 2.0`.
- **Anti-noise**: warm up; `>= 5` runs/size, **median**; trial `>= 10ms`; report p50 + IQR (p25–p75).
- **Constant-factor**: interleaved `AB/BA` (`>= 5` pairs) on frozen inputs; require `p25(d_i) > 0`, `median(d_i) > max(IQR(d_i), 5%)`, `d_i = (T_old,i - T_new,i)/T_old,i`.

## Concurrency

- Native race detector: `go test -race`, `-fsanitize=thread`, Rust `loom`/`miri`.
- Stress `>= 100` rounds: zero races, deadlocks, flakiness.

## UI

1. DOM structure & visibility (Playwright/Puppeteer)
2. Zero console errors / uncaught exceptions
3. Zero unexpected 4xx/5xx requests
4. Then screenshot for human aesthetics (non-decidable)

## Anti-reward-hacking red lines

Violating one voids verification:
1. **Never lower the bar**: no deleting/relaxing asserts, tautologies, skips, ignores, or disabling lint/types — `harness check` is authoritative (`harness/checks/scanners.py`).
2. **Never mock the SUT**: mock only outermost boundaries (3P API, network, clock).
3. **Never fabricate output**: every count, coverage, benchmark, diff comes from real stdout.
4. **Never edit/delete locked files**: verify `LOCK` before delivery.

Scan: `python <skill>/harness/run.py check` ([harness/README.md](../harness/README.md)). Fix/explain every hit; justify `--exclude`/`--include-docs`. Heuristic scan (not a parser): misses possible; review `as any` manually.

## Gate 0A pre-lock proof by task type

- **Bugfix**: repro exits `!= 0` for target bug (not syntax/import error; stub only for new imported symbol/param/exception).
- **New feature**: minimal stubs so imports/types resolve; semantic Red (own assertion/expected-exception, e.g. `DID NOT RAISE`, not `ModuleNotFoundError`); 0B on `>= 1` line per new fn/req even on T2 (verifiers run pos+neg controls up front).
- **Refactor / perf**: **in-place** → equivalence/oracle **PASS** on old code; speed-up is Red (old impl via `git show BASE:<file>` into `.agents/scratch/`, never in test) + 0B per refactored fn; **structural** → pre-edit golden fixture or `importlib` old→new inside locked test.
- **Other**: removal → Red asserts gone; dep upgrade → in-place refactor; bugfix+refactor → one row each; flaky → fixed seed or N-run failure rate.
- **Retroactive / post-delivery gate**: when code was already committed before `snapshot`, prove falsifiability via Gate 0B **and** run `run.py check --paths <deliverable files>` so existing app code is scanned (not only newly added tests).
- **Live-service Gate 0B**: mutate an isolated copy (`.agents/scratch/` or `/tmp`) only if tests genuinely execute against that copy and flip Green → Red → Green.
