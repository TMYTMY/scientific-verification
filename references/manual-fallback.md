# Manual fallback (references/manual-fallback.md)

Load this only when `harness/run.py` cannot run (a rules-only install without the `harness/` directory, or no
Python). Everything here is what the harness does for you; doing it by hand is slower and easier to get wrong.

## Snapshot (instead of `run.py snapshot`)

1. `git -c core.quotepath=false status --porcelain -uall` → `PRE_STATUS` (`-uall` expands untracked directories;
   `quotepath=false` keeps non-ASCII paths readable).
2. `git hash-object --no-filters <each pre-existing untracked file>` → `PRE_HASHES` (`git stash create` never
   snapshots untracked files).
3. `BASE`: clean or untracked-only → `git rev-parse --short HEAD`; dirty tracked files → `git stash create`; if
   `git stash create` exits non-zero (`git add -N`, unmerged entries) → `BASE=HEAD` and hash every dirty file into
   `PRE_HASHES`; only an unborn `HEAD` gives `BASE=N/A`. Also record `git hash-object --no-filters` of every dirty
   tracked file (`PRE_DIRTY`): at delivery, one that now equals its `HEAD` blob was reverted, which is a violation.
   Never reset, stash-push, revert or clean what existed before you started.
4. Scratch exclude (never the repo `.gitignore`); then `git check-ignore -q .agents/scratch/x` must exit 0:

   ```bash
   python -c "import subprocess,pathlib;p=pathlib.Path(subprocess.check_output(['git','rev-parse','--git-path','info/exclude'],text=True,encoding='utf-8').strip());b=p.read_bytes() if p.exists() else b'';t=b.decode('utf-16' if b[:2] in (b'\xff\xfe',b'\xfe\xff') else 'utf-8-sig',errors='replace');p.parent.mkdir(parents=True,exist_ok=True);pat='**/.agents/scratch/';pat in t.splitlines() or p.write_text(t+('' if t.endswith('\n') or not t else '\n')+pat+'\n',encoding='utf-8')"
   ```

## LOCK (instead of `run.py lock`)

- With git: `git hash-object --no-filters <acceptance files...>` (`--no-filters` so `core.autocrlf` cannot hide an
  `LF ↔ CRLF` change).
- Without git: `python -c "import hashlib,sys;sys.stdout.reconfigure(encoding='utf-8',errors='replace');[print(hashlib.sha1(b'blob %d\0'%len(d)+d).hexdigest(),f) for f in sys.argv[1:] for d in [open(f,'rb').read()]]" <files...>`
  (the same value `git hash-object --no-filters` prints).

## Delivery checks (instead of `run.py check`)

- `LOCK`: re-hash and compare 100%.
- Blast radius: `git diff --stat <BASE>` (when `BASE != N/A`) and `git -c core.quotepath=false status --porcelain -uall`
  against `PRE_STATUS`; re-hash every `PRE_HASHES` file.
- Manifest: all three commands must exit `0`, and `Approved-by` is not `TODO`:
  ```bash
  git ls-files --error-unmatch .agents/verification-templates/tier1-scope.md
  git diff --exit-code HEAD -- .agents/verification-templates/tier1-scope.md
  git diff --cached --exit-code -- .agents/verification-templates/tier1-scope.md
  ```
- Anti-cheat scans: there is no manual equivalent worth trusting. The v3.5.1 one-liners (tag `v3.5.1`,
  `references/coding.md`) caught 47 of 73 locked defects with 8 false alarms in 21 controls
  ([BACKTEST.md](../harness/BACKTEST.md)). Clone the skill and run the harness, or write **"anti-cheat scans not run"**
  in the report. Never claim a clean scan you did not run.
