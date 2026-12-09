# Changelog

All notable changes to this skill. Version numbers follow the skill's own frontmatter `version`.

## v3.4.0

### Fixed — gate timing was wrong in v3.3

- **Gate 0 split into 0A / 0B.** v3.3 asked for a Mutation Check inside the same step that writes the reproduction test,
  i.e. while the suite is still Red. Mutating a Red state leaves it Red: the check carries zero information. 0A now
  writes every acceptance test (Gates 0/1/2) in one pass, proves it fails, and locks the fingerprint; 0B mutates only
  after the suite is green.
- **No more lock collisions.** Because Gates 1 and 2 tests are written inside 0A, adding an oracle or a property test
  later can no longer invalidate `LOCK` — which in v3.3 pushed those tests into throwaway scratch files.

### Fixed — self-healing stopped too eagerly

- The circuit-breaker no longer uses a scalar failure count (`E_t >= E_{t-1}`). A single-test run has `E_t ≡ 1` forever,
  and stage advancement (compile error → type errors → assertion errors) makes the count *grow* while the work is
  genuinely converging. Convergence is now measured with a lexicographic progress vector
  `V_t = (stage S_t, −failures E_t, fingerprint Sig_t)`, and a stall is only declared within the same stage on the same
  error fingerprint.

### Fixed — dirty worktrees and scan blind spots

- **`PRE_STATUS` + `git stash create` baseline.** `BASE` is now a snapshot of the worktree as found (`git stash create`,
  with `HEAD` as the fallback), so `git diff --stat BASE` shows only the agent's own changes and nothing invites
  `git checkout --` / `git clean` on the user's uncommitted work.
- **Anti-cheat scans rewritten in Python.** `git diff -G` matched deleted lines too (removing old `# type: ignore`
  false-positived) and missed modern escape hatches. Scans now read only added lines, cover `@ts-expect-error`,
  `.todo(`, `biome-ignore`, `pragma: no cover`, Rust `#[ignore]` / `#[allow(`, and run the same regex over new untracked
  files.
- **Added a deleted-assertion scan.** An added-lines-only scan is blind to a quietly removed `assert`; the third scan
  counts removed assertion lines and must come back zero or explained. (This one is not in v3.3 at all.)

### Fixed — portability

- The `.git/info/exclude` one-liner now pins `encoding='utf-8'` on `read_text`/`write_text`; on Traditional-Chinese
  Windows (`cp950`) the old version raised `UnicodeDecodeError` on any non-Big5 character.
- Typo fixed in the organisation-conventions bullet. Convention skills are discovered by the `*-conventions` name suffix,
  and an approved template is only auto-used when its approver field is not `TODO`.

### Added

- **Stateful property-based testing** for state machines (illegal transitions must fail closed with zero state
  mutation), plus a `Hypothesis` `database=None` note so `.hypothesis/` stops polluting the worktree.
- **Cross-layer contract parity**: consumer fixtures must come from the producer's machine-readable schema
  (`S_producer ⊆ S_consumer`), not hand-written mock JSON.
- **Log-slope complexity check** `alpha = log10(T(10N)/T(N))` with the `[0.85, 1.30]` band, replacing the brittle
  "ratio ≈ 10" rule that cache-hierarchy spill and `N log N` routinely break.
- **Interleaved benchmarking** (`old → new → old → new`, IQRs must not overlap) to defeat thermal throttling.
- README quickstart with a filled Task Card, plus an explicit "when NOT to use / what it costs" section.

## v3.3.1

- Content-hash acceptance lock (`LOCK`), the `PRE` hash after reverting a mutation, `.agents/scratch/` isolation through
  `.git/info/exclude`, cross-platform replay command rules, blast-radius double check, anti-reward-hacking red lines,
  the six data traps, and number provenance tagging (`[read]` / `[computed]` / `[estimated ± error]`).
