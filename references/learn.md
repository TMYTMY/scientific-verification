# Escaped-bug learning loop (references/learn.md)

Turn every bug caught manually after checks passed into a permanent guard so one-shot pass rate rises over time — without bloating context.

## Commands (`python <skill>/harness/run.py learn`)
- **One-shot pass**:
  ```bash
  python <skill>/harness/run.py learn --pass --domain web --note "market card tone tweak"
  ```
- **Bug escaped automated checks** (add a real Red→Green regression test FIRST, then record):
  ```bash
  python <skill>/harness/run.py learn --escaped --domain web --blindspot browser-only \
    --note "filter button clipped at 390px" --guard "tests/market.spec.ts" \
    --lesson "Verify 390px clipped controls after editing styles/tones.css"
  ```
- **Graduate an automated lesson** (retire prose once a lint/test enforces it):
  ```bash
  python <skill>/harness/run.py learn --graduate L01 --reason "covered by run.py web layout_and_overflow"
  ```
- **List / bi-weekly review**:
  ```bash
  python <skill>/harness/run.py learn --list
  python <skill>/harness/run.py learn --stats --days 14
  ```

## Blindspot tags (fixed enum)
`browser-only` | `mock-drift` | `reload-lost` | `integration-seam` | `sql-def` | `env-build` | `legal-gaming` | `edge-case`

## Anti-Context-Rot rules
1. `.agents/lessons.md` has a **hard cap of 15 active entries**. The 16th entry fails until you `--graduate` an old one.
2. Prose is temporary; executable checks are permanent. Whenever `--stats` flags a blindspot with `>= 2` hits in 14 days, automate a real check and graduate the prose rule.
3. All records stay local in `.agents/sv-ledger.jsonl` (zero telemetry).
