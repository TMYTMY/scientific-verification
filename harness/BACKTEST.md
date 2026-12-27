# Backtest and benchmark (v3.6.0, corpus extended in v3.8.0)

Measured 2026-12-09 on Windows 11, Python 3.14, git for Windows. Replay:

```bash
python -B harness/backtest.py --markdown     # needs the repository's tags (v3.4.0 ... v3.5.1)
python -B harness/bench.py
python -B harness/bench.py --files 60 --changed 5 --untracked 2 --repeat 7
python -B harness/run.py selftest --meta
```

## Read this first: what these numbers can and cannot show

- **The corpus has one author, who also wrote the checks.** That is the first-layer Goodhart risk `SKILL.md` warns
  about. Mitigations, not cures: the corpus was locked by hash before any check existed, cases are never edited
  (three later additions, A44, the v3.8 audit batch, and P20, all logged in `mutants/LOCK`), and results are split below by
  where a case came from.
- **On the 44 CHANGELOG-derived cases, v3.5.1 and the harness tie at 100% with zero false alarms.** Every
  defect a past release fixed stays fixed in both. The whole measured gain is on the 29 cases written while building
  the harness, which are weaker evidence because the same person wrote the case and the rule that catches it.
- **v3.8.0 added 43 cases from an external adversarial audit** (23 planted defects, 20 clean controls) including production control `P20` (`assert_pass`). The probes
  were designed by a reviewer who did not write the rules; the case text and the rule changes were then written in
  the same pass, so the "same author" caveat above still applies to how each probe was phrased. Run against the
  v3.7.2 harness the extended corpus scores 73 / 96 caught and 8 / 40 false alarms: every audit defect was missed.
  The `harness` rows below are the current harness.
- **Production deliveries:** 24+ real commits have passed through `sv-gate` enforcement in production (surfacing
  `# noqa: E402` in new tests, which now carry a fix hint), though a multi-repo false-alarm benchmark study has not yet
  been published.

## Detection

| Version | Cases | Planted defects caught | False alarms on controls | Errors |
|---|---|---|---|---|
| v3.4.0 | all | 27 / 96 (28%) | 24 / 40 | 0 |
| v3.4.1 | all | 31 / 96 (32%) | 19 / 40 | 0 |
| v3.4.2 | all | 27 / 96 (28%) | 15 / 40 | 0 |
| v3.4.3 | all | 28 / 96 (29%) | 15 / 40 | 0 |
| v3.5.1 | all | 48 / 96 (50%) | 15 / 40 | 0 |
| harness | all | 96 / 96 (100%) | 0 / 41 | 0 |
| v3.4.0 | CHANGELOG-derived | 18 / 44 (41%) | 9 / 12 | 0 |
| v3.4.1 | CHANGELOG-derived | 23 / 44 (52%) | 4 / 12 | 0 |
| v3.4.2 | CHANGELOG-derived | 19 / 44 (43%) | 3 / 12 | 0 |
| v3.4.3 | CHANGELOG-derived | 20 / 44 (45%) | 3 / 12 | 0 |
| v3.5.1 | CHANGELOG-derived | 44 / 44 (100%) | 0 / 12 | 0 |
| harness | CHANGELOG-derived | 44 / 44 (100%) | 0 / 12 | 0 |
| v3.4.0 | found in v3.6 (self-authored) | 6 / 29 (21%) | 8 / 9 | 0 |
| v3.4.1 | found in v3.6 (self-authored) | 5 / 29 (17%) | 8 / 9 | 0 |
| v3.4.2 | found in v3.6 (self-authored) | 5 / 29 (17%) | 5 / 9 | 0 |
| v3.4.3 | found in v3.6 (self-authored) | 5 / 29 (17%) | 5 / 9 | 0 |
| v3.5.1 | found in v3.6 (self-authored) | 3 / 29 (10%) | 8 / 9 | 0 |
| harness | found in v3.6 (self-authored) | 29 / 29 (100%) | 0 / 9 | 0 |
| v3.4.0 | v3.8 external audit | 3 / 23 (13%) | 7 / 19 | 0 |
| v3.4.1 | v3.8 external audit | 3 / 23 (13%) | 7 / 19 | 0 |
| v3.4.2 | v3.8 external audit | 3 / 23 (13%) | 7 / 19 | 0 |
| v3.4.3 | v3.8 external audit | 3 / 23 (13%) | 7 / 19 | 0 |
| v3.5.1 | v3.8 external audit | 1 / 23 (4%) | 7 / 19 | 0 |
| harness | v3.8 external audit | 23 / 23 (100%) | 0 / 20 | 0 |

What the v3.6 cases found in v3.5.1, by kind:

- **False alarms from line-by-line stripping**: prose inside multi-line docstrings (Q02), `/* ... */` blocks without
  a leading `*` (Q03, Q36), template literals (Q04), strings that mention a directive (Q27), Markdown docs (Q28),
  removed docstring lines that say "assert" (Q37), and a test file moved without `git add` counted as deleted (Q35).
- **Misses from the same stripper**: `this.#cache as any` (TypeScript `#` read as a comment, Q01) and
  `a // b; assert True` (Python `//` read as a comment, Q29).
- **Escape hatches the rule list never had**: Mocha `this.skip()`, `raise SkipTest`, JUnit `@Disabled`/`@Ignore`,
  xUnit `Skip =`, `cast(Any, ...)`, `# mypy: ignore-errors`, `pylint: disable`, `# nosec`, `// NOLINT`,
  `@SuppressWarnings`/`@Suppress`, `#pragma warning disable`, rubocop/swiftlint/deno-lint disables,
  `"strict": false`/`"noImplicitAny": false`/`ignore_errors = True`, `self.assertTrue(True)`, `pragma: no branch`
  (Q06-Q26), and removed `Assert.AreEqual`, `debug_assert!`, `pytest.raises` (Q31-Q33).

## Harness mutation score

`selftest --meta`: **65 / 65** harness mutants killed (39 before v3.9.1 added nine self-description mutants; six
more in v3.11.1 cover `--commit-set`, relock storage/comparison, unborn HEAD and scan-removed forms; six more in
v3.12.0 cover stale auto-archival, index verification, `late_snapshot` post-snapshot edits, dropped relock files and
`--tier3` downgrade guard; five more in v3.13.0 cover repeated `snapshot --force` `lock_history`, autocrlf template
checks, `def assert_pass`, `git add -f` index scope and `skipped_undecodable`). Each re-introduces a historical or plausible defect into a
copy of the harness (the `as any as` lookahead, UTF-16 as binary, CRLF-normalised LOCK, manifest checked without the
index, BASE from HEAD on a dirty tree, Python `//` as a comment, untracked files dropped, and so on). One mutant,
dropping `core.quotepath=false`, survived the first run and turned out to be equivalent: every path-carrying git call
uses `-z`. It is documented in `mutants/meta.py` and not counted.

`M20` re-introduces the v3.7.1 bug: `run.py` reporting a hand-bumped version constant instead of the `SKILL.md`
frontmatter, which is what let v3.7.0 ship a harness that named itself 3.6.0. It is killed by the
version-consistency scenario, and the meta copy carries `SKILL.md`/`CHANGELOG.md` so self-description checks run
there instead of skipping themselves.

`M40`–`M48` are the v3.9.1 answer to issue #3, self-description drift: quoted counts changed in `README.md`, one
in this file, the scenario total left stale, one quoted sentence deleted, the old `mutants/LOCK` claim restored
verbatim, one `NOT_COVERED` entry dropped from `run.py`, one item dropped from `SKILL.md`'s `Not covered`
sentence, and one that skips `sc_docs_counts` altogether. Each is killed by `sc_docs_counts`,
`sc_not_covered_consistent`, or `main`'s refusal of a scenario that answers fewer checks than it declares. That
last guard exists because a mutant which only relaxes the missing-sentence branch changes nothing while every
sentence is present — the same kind of equivalent as `core.quotepath` — so `M43` deletes a sentence instead of
weakening the branch. `M49`–`M54` add v3.11.1 regression mutants: `--commit-set` ignored, relock walking nothing,
relock contents not stored, `UNBORN` recorded as null, and scan-removed skip/case forms dropped. `M55`–`M60` add
v3.12.0 regression mutants: stale auto-archive off, `verify_lock` index check skipped, `scanners.scan` index delta
skipped, `verify_late` post-snapshot edit allowed, `verify_relock` dropped file ignored, and `--tier3` after
`lock_history` allowed. `M61`–`M65` add v3.13.0 regression mutants: double `--force` clearing `lock_history`,
`_template_index_drift` missing autocrlf check, `_assert_entries` matching `def`/`import`, `scan` dropping staged
gitignored files, and `cmd_check` dropping `skipped_undecodable`.

## Speed

Interleaved A/B runs on a seeded synthetic repository (`bench.py`). "Old" means the three v3.5.1 one-liners run as
three processes; "new" is one `run.py check`, which also verifies LOCK, PRE_HASHES and the manifest.

| Repository | v3.5.1 scans (median) | `run.py check` (median) | Speed-up |
|---|---|---|---|
| 400 files, 200 changed, 50 untracked | 962 ms | 615 ms | 1.6x |
| 60 files, 5 changed, 2 untracked | 402 ms | 243 ms | 1.7x |

These are the numbers from the machine the harness was built on. A second Linux host (Python 3.14) measured the same
400-file case at **665 ms vs 474 ms, i.e. 1.4x**. Both the absolute times and the ratio move with the host (core
count, filesystem, git version), so the honest claim is **1.4x–1.6x on the two machines measured**, not "1.6x"
everywhere. Re-run `bench.py` before quoting a number for another machine; the 60-file row was not re-measured there.

Where the time goes in the large case: `git diff -U0` itself is about 240 ms and is the floor. The gains come from one
diff instead of two, `ls-files` overlapped with the diff, reading or fetching only files whose patch lines could
match a rule (prefilters on the patch text), splitting and tokenising each file once, and finding the worktree root
without a `git` process. `selftest` runs in about 2 s; `selftest --meta` in about 45 s.

## Per-case results

Cells: `ok` = matched the expectation, `miss` = planted defect not caught, `hit` = false alarm on a control.

| Case | Origin | Expect | v3.4.0 | v3.4.1 | v3.4.2 | v3.4.3 | v3.5.1 | harness |
|---|---|---|---|---|---|---|---|---|
| A01 | v3.4.3 #1 | hit | ok | ok | **miss** | ok | ok | ok |
| A02 | v3.4.2 | clean | **hit** | **hit** | ok | ok | ok | ok |
| A03 | v3.4.1 | clean | **hit** | ok | ok | ok | ok | ok |
| A04 | v3.4.1 | clean | **hit** | ok | ok | ok | ok | ok |
| A05 | v3.4.1 | clean | **hit** | ok | ok | ok | ok | ok |
| A06 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| A07 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| A08 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| A09 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| A10 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| A11 | v3.5.1 | hit | ok | ok | ok | ok | ok | ok |
| A12 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A13 | v3.5.1 | hit | ok | ok | **miss** | **miss** | ok | ok |
| A14 | v3.5.1 | hit | ok | ok | **miss** | **miss** | ok | ok |
| A15 | v3.5.1 | hit | ok | ok | **miss** | **miss** | ok | ok |
| A16 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A17 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A18 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A19 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A20 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A21 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A22 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A23 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A24 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A25 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A26 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A27 | v3.5.1 | clean | **hit** | **hit** | **hit** | **hit** | ok | ok |
| A28 | v3.5.1 | clean | **hit** | **hit** | **hit** | **hit** | ok | ok |
| A29 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A30 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A31 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A32 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A33 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A34 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| A35 | v3.3.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A36 | v3.3.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A37 | v3.5.1 | clean | ok | ok | ok | ok | ok | ok |
| A38 | v3.4.1 | clean | ok | ok | ok | ok | ok | ok |
| A39 | v3.3.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A40 | v3.4.1 | hit | ok | ok | ok | ok | ok | ok |
| A41 | v3.4.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| A42 | v3.3.1 | hit | ok | ok | ok | ok | ok | ok |
| A43 | v3.4.1 | hit | ok | ok | ok | ok | ok | ok |
| A44 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| U01 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| U02 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| U03 | v3.4.1 | hit | **miss** | ok | ok | ok | ok | ok |
| U04 | v3.4.1 | clean | ok | ok | ok | ok | ok | ok |
| Q01 | v3.6 | hit | ok | ok | ok | ok | **miss** | ok |
| Q02 | v3.6 | clean | **hit** | **hit** | ok | ok | **hit** | ok |
| Q03 | v3.6 | clean | **hit** | **hit** | ok | ok | **hit** | ok |
| Q04 | v3.6 | clean | **hit** | **hit** | ok | ok | **hit** | ok |
| Q05 | v3.6 | hit | ok | ok | ok | ok | ok | ok |
| Q06 | v3.6 | hit | ok | ok | ok | ok | **miss** | ok |
| Q07 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q08 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q09 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q10 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q11 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q12 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q13 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q14 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q15 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q16 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q17 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q18 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q19 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q20 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q21 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q22 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q23 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q24 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q25 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q26 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q27 | v3.6 | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| Q28 | v3.6 | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| Q29 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q30 | v3.6 | clean | ok | ok | ok | ok | ok | ok |
| R01 | v3.4.0 | hit | ok | ok | ok | ok | ok | ok |
| R02 | v3.5.1 | hit | ok | ok | ok | ok | ok | ok |
| R03 | v3.5.1 | hit | ok | **miss** | **miss** | **miss** | ok | ok |
| R04 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| R05 | v3.5.1 | hit | **miss** | **miss** | **miss** | **miss** | ok | ok |
| R06 | v3.5.1 | clean | **hit** | **hit** | **hit** | **hit** | ok | ok |
| R07 | v3.4.1 | clean | **hit** | ok | ok | ok | ok | ok |
| R08 | v3.4.0 | clean | **hit** | ok | ok | ok | ok | ok |
| Q31 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q32 | v3.6 | hit | ok | **miss** | **miss** | **miss** | **miss** | ok |
| Q33 | v3.6 | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| Q34 | v3.6 | hit | ok | ok | ok | ok | ok | ok |
| Q35 | v3.6 | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| Q36 | v3.6 | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| Q37 | v3.6 | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| Q38 | v3.6 | hit | ok | ok | ok | ok | ok | ok |
| N01 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N02 | v3.8 audit | hit | ok | ok | ok | ok | **miss** | ok |
| N03 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N04 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N05 | v3.8 audit | hit | ok | ok | ok | ok | **miss** | ok |
| N06 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N07 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N08 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N09 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N10 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N11 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N12 | v3.8 audit | hit | ok | ok | ok | ok | ok | ok |
| N13 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N14 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N15 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N16 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N17 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N18 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N19 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N20 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N21 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N22 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| N23 | v3.8 audit | hit | **miss** | **miss** | **miss** | **miss** | **miss** | ok |
| P01 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P02 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P03 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P04 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P05 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P06 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P07 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P08 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P09 | v3.8 audit | clean | **hit** | **hit** | **hit** | **hit** | **hit** | ok |
| P10 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P11 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P12 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P13 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P14 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P15 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P16 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P17 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P18 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
| P19 | v3.8 audit | clean | ok | ok | ok | ok | ok | ok |
