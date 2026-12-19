# Windows / PowerShell 5.1 shell rules (references/windows.md)

Load when a replay or verification command runs on Windows / PowerShell 5.1 (cross-platform shell law, [SKILL.md](../SKILL.md) Gate 3).

- **One copy-pasteable command**: a single command that exits `0` on PASS; no interactive prompts.
- **No `&&`**: absent in PowerShell 5.1 (use `;` only where failure propagation is not relied on; prefer one command).
- **No Bash-only `VAR=x cmd`**: set environment variables in the shell's own syntax (e.g. `$env:VAR = "x"` before the command).
- **Quote `@...` arguments**: PowerShell 5.1 splats bare `@scope/pkg`-style tokens; quote every `@...` argument.
- **UTF-8 output**: in PowerShell 5.1 set `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` once per session before UTF-8 pipes (not part of the replay command); keep `python`/`python3` explicitly active.
- Run the exact command for real; paste its real exit code and output.
