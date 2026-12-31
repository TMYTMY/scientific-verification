"""sv-gate — structural gate that forces the `scientific-verification` harness to run.

A ``pre_tool_call`` hook that blocks a real ``git commit`` unless this task has a live harness
snapshot that still matches HEAD and the harness ``check`` passes — or the repo is exempt /
the command carries an explicit ``[sv-skip: reason]``. One snapshot therefore covers exactly
one commit: a snapshot left over from an earlier commit is archived and blocks.
``git push`` is not gated (the code it ships was gated at commit).

Everything is read at call time so tests can redirect paths with env vars:

    SV_GATE_HARNESS    harness entry point (default: the scientific-verification skill)
    SV_GATE_LOG        commit-gate log  (default $HERMES_HOME/logs/sv-gate.jsonl)
    SV_GATE_CONFIG     exempt-repo list (default $HERMES_HOME/sv-gate.json, key ``exempt_repos``)

No third-party packages; stdlib only.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

logger = logging.getLogger("gateway.run")  # same sink the gateway plugins use

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))


_HOME_MISMATCH_LOGGED = False


def _inferred_hermes_home():
    # Infer profile home when installed at <profile>/plugins/sv-gate/__init__.py
    parent = os.path.dirname(_PLUGIN_DIR)
    if os.path.basename(parent) == "plugins":
        grandparent = os.path.dirname(parent)
        if grandparent and grandparent != parent:
            return grandparent
    return None


def _hermes_home() -> str:
    global _HOME_MISMATCH_LOGGED
    env_home = os.environ.get("HERMES_HOME")
    inferred = _inferred_hermes_home()
    if env_home:
        if inferred and not _HOME_MISMATCH_LOGGED:
            env_norm = os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(env_home))))
            inf_norm = os.path.normcase(os.path.realpath(os.path.abspath(inferred)))
            if env_norm != inf_norm:
                _HOME_MISMATCH_LOGGED = True
                logger.warning("sv-gate: home_mismatch env HERMES_HOME=%s inferred=%s", env_home, inferred)
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "result": "home_mismatch",
                    "env_home": env_home, "inferred_home": inferred,
                })
        return env_home
    if inferred:
        return inferred
    return os.path.expanduser("~/.hermes")


UNRESOLVED_MSG = "sv-gate: cannot tell which repo; re-run with workdir=<repo> or git -C <repo>"
EMPTY_SKIP_MSG = ("sv-gate: BLOCKED — [sv-skip: ] needs a reason; use [sv-skip: <why this commit "
                  "skips the scientific-verification gate>].")
NEXT_STEPS = ("Next: python3 %s snapshot → write acceptance → python3 %s lock <files> "
              "(or lock --tier3 for pure Tier 3) → python3 %s check → then run git commit in a separate "
              "terminal call. Or add [sv-skip: <reason>] to the command.")
DYNAMIC_REPO_MSG = ("sv-gate: BLOCKED — cannot verify a dynamic, missing, or not-yet-created repo path (%s); "
                    "create/resolve the repo first and run git commit in a separate terminal call with explicit "
                    "workdir=<repo> or git -C <repo>.")
UNPARSED_COMMIT_MSG = ("sv-gate: BLOCKED — unparsed wrapper or indirect invocation appears to contain "
                       "`git commit`; remove the wrapper or run `git commit` directly so it can be verified.")
PLUMBING_MSG = ("sv-gate: BLOCKED — `git %s` bypasses commit verification; use `git commit` instead "
                "(or add [sv-skip: <reason>]).")
CHAINED_PREP_NOTE = ("sv-gate: note — sv-gate checks state BEFORE this shell line executes, so `snapshot`/`lock` "
                     "chained with `&& git commit` have not run yet.")
CHAINED_MUTATION_MSG = ("sv-gate: BLOCKED — a file edit/delete/mutation is chained before `git commit` in the same "
                        "shell command. sv-gate checks state BEFORE execution, so chained mutations cannot be "
                        "verified. Run the edit first, run `harness check`, then run `git commit` in a separate call.")
STATE_TAMPER_MSG = ("sv-gate: BLOCKED — cannot delete or overwrite %s while a live snapshot exists; "
                    "use `run.py snapshot --rebase-pre` (for human edits only) or `run.py snapshot --force` "
                    "(recorded in lock_history).")
EXEC_CODE_MSG = "sv-gate: run git commit through the terminal tool so it can be verified."

# Only commits carry new code; push ships what the commit gate already approved.
GATED_SUBS = ("commit",)
BLOCKED_PLUMBING = ("commit-tree",)

STATE_REL = os.path.join(".agents", "scratch", "sv-state.json")

# Must stay below Hermes' plugins.hook_callback_timeout (default 30 s) so the hook's
# "blocked on timeout" verdict never races our own timeout message.
CHECK_TIMEOUT = 25
AUTO_SNAPSHOT_BUDGET = CHECK_TIMEOUT
UNBORN = "UNBORN"
DYNAMIC_ARG = "__SV_DYNAMIC_ARG__"
_SAFE_ENV_VARS = ("HOME", "HERMES_HOME", "TMPDIR", "USER")
_REDACT_PATTERNS = (
    (re.compile(r"(https?://)[^:@/\s]+:[^@/\s]+@"), r"\1***@"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{10,})\b"), "***REDACTED_TOKEN***"),
    (re.compile(r"\b(github_pat_[A-Za-z0-9_]{10,})\b"), "***REDACTED_TOKEN***"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-]{10,}"), r"\1***REDACTED***"),
)
_MAX_LOG_CMD = 1200

# ----------------------------------------------------------------------------- env / paths


def _harness_path() -> str:
    return os.environ.get("SV_GATE_HARNESS") or os.path.join(
        _hermes_home(), "skills", "productivity", "scientific-verification", "harness", "run.py")


def _log_path() -> str:
    return os.environ.get("SV_GATE_LOG") or os.path.join(_hermes_home(), "logs", "sv-gate.jsonl")


def _config_path() -> str:
    return os.environ.get("SV_GATE_CONFIG") or os.path.join(_hermes_home(), "sv-gate.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _redact_command(text: str, limit: int = _MAX_LOG_CMD) -> str:
    if not isinstance(text, str):
        return ""
    out = text
    for rx, repl in _REDACT_PATTERNS:
        out = rx.sub(repl, out)
    if len(out) > limit:
        out = out[:limit] + "...[truncated]"
    return out


def _next_steps() -> str:
    h = _harness_path()
    return NEXT_STEPS % (h, h, h)


def _no_snapshot_msg() -> str:
    return "sv-gate: no active snapshot for this task. " + _next_steps()


def _stale_msg(old_head: str) -> str:
    shown = (old_head or "")[:12] or "(unknown)"
    return ("sv-gate: the snapshot belongs to an earlier commit (%s); it has been archived. " % shown
            + _next_steps())


def _unreadable_msg(repo: str) -> str:
    return ("sv-gate: BLOCKED — %s is unreadable JSON, so the snapshot cannot be verified (fail "
            "closed; the file was left in place). " % os.path.join(repo, STATE_REL) + _next_steps())


def _append_jsonl(path: str, record: dict) -> None:
    """Best effort: a log that cannot be written must not change a gate verdict."""
    try:
        rec = dict(record)
        if "command" in rec and isinstance(rec["command"], str):
            rec["command"] = _redact_command(rec["command"])
        if "trigger" in rec and isinstance(rec["trigger"], str):
            rec["trigger"] = _redact_command(rec["trigger"], limit=240)
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    except Exception as exc:  # noqa: BLE001 - logging is never allowed to raise
        logger.warning("sv-gate: could not write %s (%s)", path, exc)


def _subprocess_env() -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return env


# ----------------------------------------------------------------------------- command parsing

_VALUE_GIT_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
_PREFIX_WRAPPERS = {
    "sudo": {
        "short_val": set("ugCDhprtU"),
        "long_val": {"user", "group", "close-from", "chdir", "host", "prompt", "role", "type", "other-user"},
        "short_flag": set("AbEeHiKkLlNnPSsVv"),
        "long_flag": {"askpass", "background", "preserve-env", "set-home", "login", "remove-timestamp",
                      "reset-timestamp", "non-interactive", "preserve-groups", "stdin", "shell", "edit",
                      "list", "validate", "version", "help"},
        "long_opt_val": {"preserve-env"},
        "env_assign": True,
    },
    "env": {
        "short_val": set("uCS"),
        "long_val": {"unset", "chdir", "split-string"},
        "short_flag": set("i0v"),
        "long_flag": {"ignore-environment", "null", "debug", "version", "help"},
        "split_string": True,
        "env_assign": True,
    },
    "time": {
        "short_val": set("fo"),
        "long_val": {"format", "output"},
        "short_flag": set("pav"),
        "long_flag": {"portability", "append", "verbose", "quiet", "version", "help"},
    },
    "timeout": {
        "short_val": set("sk"),
        "long_val": {"signal", "kill-after"},
        "short_flag": set("v"),
        "long_flag": {"foreground", "preserve-status", "verbose", "version", "help"},
        "positional": 1,  # duration argument before command
    },
    "nice": {
        "short_val": set("n"),
        "long_val": {"adjustment"},
        "short_flag": set(),
        "long_flag": {"version", "help"},
        "dash_digits": True,  # obsolete -N form
    },
    "ionice": {
        "short_val": set("cn"),
        "long_val": {"class", "classdata"},
        "short_flag": set("t"),
        "long_flag": {"ignore", "version", "help"},
    },
    "stdbuf": {
        "short_val": set("ioe"),
        "long_val": {"input", "output", "error"},
        "short_flag": set(),
        "long_flag": {"version", "help"},
    },
    "command": {
        "short_val": set(),
        "long_val": set(),
        "short_flag": set("p"),
        "long_flag": set(),
        "ignore_short": set("vV"),
    },
    "nohup": {
        "short_val": set(),
        "long_val": set(),
        "short_flag": set(),
        "long_flag": {"version", "help"},
    },
    "exec": {
        "short_val": set("a"),
        "long_val": set(),
        "short_flag": set("cl"),
        "long_flag": set(),
    },
    "builtin": {
        "short_val": set(),
        "long_val": set(),
        "short_flag": set(),
        "long_flag": set(),
    },
}
_XARGS_SPEC = {
    "short_val": set("nLIdPsaE"),
    "long_val": {"max-args", "max-lines", "replace", "delimiter", "max-procs", "max-chars", "arg-file", "eof"},
    "short_flag": set("0rtpx"),
    "long_flag": {"null", "no-run-if-empty", "verbose", "interactive", "exit", "show-limits", "open-tty",
                  "version", "help"},
    "long_opt_val": {"replace", "eof"},
}
_FIND_EXEC_FLAGS = {"-exec", "-execdir", "-ok", "-okdir"}
_GIT_WORD_RE = re.compile(r"\bgit\b", re.I)
_COMMIT_WORD_RE = re.compile(r"\bcommit\b", re.I)
_GIT_ALIAS_RE = re.compile(r"^alias\.([^=]+)=(.*)$", re.S)
_GIT_BUILTINS_FALLBACK = frozenset({
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bugreport", "bundle",
    "cat-file", "check-attr", "check-ignore", "check-mailmap", "check-ref-format", "checkout",
    "cherry", "cherry-pick", "clean", "clone", "column", "commit", "commit-graph", "commit-tree",
    "config", "count-objects", "credential", "describe", "diagnose", "diff", "diff-files",
    "diff-index", "diff-tree", "difftool", "fast-export", "fast-import", "fetch", "fmt-merge-msg",
    "for-each-ref", "format-patch", "fsck", "gc", "get-tar-commit-id", "grep", "hash-object", "help",
    "hook", "init", "interpret-trailers", "log", "ls-files", "ls-remote", "ls-tree", "mailinfo",
    "mailsplit", "maintenance", "merge", "merge-base", "merge-file", "merge-index", "merge-tree",
    "mergetool", "mktag", "mktree", "multi-pack-index", "mv", "name-rev", "notes", "pack-objects",
    "pack-refs", "patch-id", "prune", "prune-packed", "pull", "push", "range-diff", "read-tree",
    "rebase", "reflog", "remote", "repack", "replace", "request-pull", "rerere", "reset", "restore",
    "rev-list", "rev-parse", "revert", "rm", "send-email", "shortlog", "show", "show-branch",
    "show-index", "show-ref", "sparse-checkout", "stash", "status", "stripspace", "submodule",
    "switch", "symbolic-ref", "tag", "unpack-file", "unpack-objects", "update-index", "update-ref",
    "update-server-info", "var", "verify-commit", "verify-pack", "verify-tag", "version",
    "whatchanged", "worktree", "write-tree",
})
_GIT_BUILTINS_CACHE = None


def _get_git_builtins():
    global _GIT_BUILTINS_CACHE
    if _GIT_BUILTINS_CACHE is not None:
        return _GIT_BUILTINS_CACHE
    try:
        proc = subprocess.run(
            ["git", "--list-cmds=main,others"],
            capture_output=True, text=True, timeout=2, env=_subprocess_env(),
        )
        if proc.returncode == 0:
            cmds = {line.strip().lower() for line in proc.stdout.splitlines() if line.strip()}
            if cmds:
                _GIT_BUILTINS_CACHE = frozenset(cmds) | _GIT_BUILTINS_FALLBACK
                return _GIT_BUILTINS_CACHE
    except Exception:  # noqa: BLE001 - fall back to static builtin list
        pass
    _GIT_BUILTINS_CACHE = _GIT_BUILTINS_FALLBACK
    return _GIT_BUILTINS_CACHE


def _safe_shlex_split(text: str) -> list:
    try:
        return shlex.split(text, posix=True, comments=False)
    except ValueError:
        return text.split()


_SHELL_NAMES = {"sh", "bash", "zsh", "dash"}
_SKIP_RE = re.compile(r"\[sv-skip:([^\]]*)\]")
_EXEC_CODE_GIT_COMMIT_RE = re.compile(r"\bgit\b[^\n]*\bcommit\b")
_VAR_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_DYNAMIC_CHARS_RE = re.compile(r"[`$*?]")


_HEREDOC_OP_RE = re.compile(r"<<(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z0-9_.\-]+))")
_REDIR_TOKEN_RE = re.compile(r"^(?:\d*|&)(?:>>?|<&?|<<-?)\S*$|^\d*>&\d+$|^\d*<&-?$")
_REDIR_OP_ONLY = {">", ">>", "<", "<<", "<<-", "<<<", "&>", "&>>", "1>", "1>>", "2>", "2>>", "<>"}
_REDIR_UNQUOTED_STRIP_RE = re.compile(r"(?:\d*|&)(?:>>?|<<-?|<<<|<&?|>&)\s*(?:'[^']*'|\"[^\"]*\"|[^\s;|&]+)")


def _heredoc_delim(s: str, i: int):
    """If ``s[i:]`` starts a heredoc operator ``<<[-]?WORD``, return ``(delim, strip_tabs, end_idx)``."""
    m = _HEREDOC_OP_RE.match(s, i)
    if not m:
        return None
    strip_tabs = bool(m.group(1))
    delim = m.group(2) or m.group(3) or m.group(4)
    return delim, strip_tabs, m.end()


def _skip_heredoc_bodies(command: str, pos: int, pending: list) -> int:
    """Skip opaque heredoc body lines starting right after a newline."""
    n = len(command)
    for delim, strip_tabs in pending:
        while pos < n:
            nl = command.find("\n", pos)
            if nl == -1:
                line = command[pos:]
                pos = n
            else:
                line = command[pos:nl]
                pos = nl + 1
            cmp_line = line.lstrip("\t") if strip_tabs else line
            if cmp_line.rstrip("\r") == delim:
                break
    pending.clear()
    return pos


def _extract_paren_sub(command: str, i: int):
    """Given ``command[i:i+2] == '$('``, return ``(inner, next_idx)`` handling quotes, nesting, and heredocs."""
    depth = 1
    j = i + 2
    n = len(command)
    quote = None
    heredocs = []
    while j < n and depth > 0:
        ch = command[j]
        if quote == "'":
            if ch == "'":
                quote = None
            j += 1
            continue
        if quote == '"':
            if ch == "\\" and j + 1 < n:
                j += 2
                continue
            if ch == '"':
                quote = None
            j += 1
            continue
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "<" and j + 1 < n and command[j + 1] == "<" and (j + 2 >= n or command[j + 2] != "<"):
            hd = _heredoc_delim(command, j)
            if hd:
                heredocs.append((hd[0], hd[1]))
                j = hd[2]
                continue
        elif ch == "\n" and heredocs:
            j = _skip_heredoc_bodies(command, j + 1, heredocs)
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return command[i + 2:j], j + 1
        j += 1
    return command[i + 2:], n


def _extract_backtick(command: str, i: int):
    """Given ``command[i] == '`'``, return ``(inner, next_idx)`` respecting backslash escapes."""
    out = []
    j = i + 1
    n = len(command)
    while j < n:
        ch = command[j]
        if ch == "\\" and j + 1 < n and command[j + 1] in ("`", "\\", "$"):
            out.append(command[j + 1])
            j += 2
            continue
        if ch == "`":
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    return "".join(out), n


def _scan_shell(command: str, _depth: int = 0) -> list:
    """Quote-, heredoc-, and subshell-aware splitter returning ``('enter',)|('exit',)|('seg', raw, unquoted)``."""
    if _depth > 8:
        return []
    items = []
    raw_buf, unq_buf = [], []
    nested = []
    heredocs = []
    quote = None
    i = 0
    n = len(command)

    def flush():
        raw = "".join(raw_buf).strip()
        unq = "".join(unq_buf).strip()
        raw_buf.clear()
        unq_buf.clear()
        if raw:
            items.append(("seg", raw, unq))
        if nested:
            for sub_cmd in nested:
                items.append(("enter",))
                items.extend(_scan_shell(sub_cmd, _depth + 1))
                items.append(("exit",))
            nested.clear()

    while i < n:
        ch = command[i]
        if quote == "'":
            raw_buf.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                raw_buf.append(command[i:i + 2])
                i += 2
                continue
            if ch == "$" and i + 1 < n and command[i + 1] == "(":
                inner, nxt = _extract_paren_sub(command, i)
                raw_buf.append(command[i:nxt])
                nested.append(inner)
                i = nxt
                continue
            if ch == "`":
                inner, nxt = _extract_backtick(command, i)
                raw_buf.append(command[i:nxt])
                nested.append(inner)
                i = nxt
                continue
            raw_buf.append(ch)
            if ch == '"':
                quote = None
            i += 1
            continue
        # Outside quotes
        if ch == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                i += 2
                continue
            raw_buf.append(command[i:i + 2])
            unq_buf.append(command[i:i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            raw_buf.append(ch)
            i += 1
            continue
        if ch == "#" and (not raw_buf or raw_buf[-1].isspace()):
            while i < n and command[i] != "\n":
                i += 1
            continue
        if ch == "<" and i + 1 < n and command[i + 1] == "<" and (i + 2 >= n or command[i + 2] != "<"):
            hd = _heredoc_delim(command, i)
            if hd:
                raw_buf.append(command[i:hd[2]])
                unq_buf.append(command[i:hd[2]])
                heredocs.append((hd[0], hd[1]))
                i = hd[2]
                continue
        if ch == "$" and i + 1 < n and command[i + 1] == "(":
            inner, nxt = _extract_paren_sub(command, i)
            raw_buf.append(command[i:nxt])
            unq_buf.append(DYNAMIC_ARG)
            nested.append(inner)
            i = nxt
            continue
        if ch == "`":
            inner, nxt = _extract_backtick(command, i)
            raw_buf.append(command[i:nxt])
            unq_buf.append(DYNAMIC_ARG)
            nested.append(inner)
            i = nxt
            continue
        if ch == "(":
            flush()
            items.append(("enter",))
            i += 1
            continue
        if ch == ")":
            flush()
            items.append(("exit",))
            i += 1
            continue
        if ch == "\n":
            flush()
            if heredocs:
                i = _skip_heredoc_bodies(command, i + 1, heredocs)
                continue
            i += 1
            continue
        if ch == ";":
            flush()
            i += 1
            continue
        if ch == "&" and i + 1 < n and command[i + 1] == "&":
            flush()
            i += 2
            continue
        if ch == "|" and i + 1 < n and command[i + 1] == "|":
            flush()
            i += 2
            continue
        if ch == "|":
            flush()
            i += 1
            continue
        if ch == "&":
            prev_ch = unq_buf[-1] if unq_buf else ""
            next_ch = command[i + 1] if i + 1 < n else ""
            # Redirections (`2>&1`, `>&2`, `<&0`, `&>file`) are not background separators.
            if prev_ch in (">", "<") or next_ch == ">":
                raw_buf.append(ch)
                unq_buf.append(ch)
                i += 1
                continue
            flush()
            i += 1
            continue
        raw_buf.append(ch)
        unq_buf.append(ch)
        i += 1
    flush()
    return items


def _segments(command: str) -> list:
    return [raw for item in _scan_shell(command) if item[0] == "seg" for raw in (item[1],)]


def _tokenize_with_quotes(segment: str) -> list:
    """Split *segment* into ``(token_text, is_quoted_or_non_redir)`` pairs preserving unquoted redir starts."""
    seg = segment.strip().lstrip("{").rstrip("}").strip()
    out, buf = [], []
    had_quote, in_tok, starts_redir = False, False, False
    quote = None
    i, n = 0, len(seg)
    while i < n:
        ch = seg[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n and seg[i + 1] in ('"', "\\", "$", "`", "\n"):
                if seg[i + 1] != "\n":
                    buf.append(seg[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch.isspace():
            if in_tok:
                out.append(("".join(buf), had_quote and not starts_redir))
                buf.clear()
                had_quote, in_tok, starts_redir = False, False, False
            i += 1
            continue
        if not in_tok:
            in_tok = True
            starts_redir = ch in "<>&" or (ch.isdigit() and i + 1 < n and seg[i + 1] in "<>&")
        elif not had_quote and not starts_redir and ch in "<>":
            pass
        if ch in ("'", '"'):
            had_quote = True
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if seg[i + 1] != "\n":
                buf.append(seg[i + 1])
            i += 2
            continue
        buf.append(ch)
        i += 1
    if in_tok:
        out.append(("".join(buf), had_quote and not starts_redir))
    return out


def _strip_redirections(tok_pairs: list) -> list:
    """Drop unquoted shell redirection operators (``2>&1``, ``>file``, ``<<'EOF'``, etc.)."""
    out = []
    i, n = 0, len(tok_pairs)
    while i < n:
        tok, quoted = tok_pairs[i]
        if not quoted:
            if tok in _REDIR_OP_ONLY:
                i += 2
                continue
            if _REDIR_TOKEN_RE.match(tok):
                i += 1
                continue
        out.append(tok)
        i += 1
    return out


def _consume_wrapper_opts(toks: list, spec: dict, inline_env: dict):
    """Strip wrapper options according to *spec*; return ``(rest, info_updates)``."""
    info = {}
    i = 1
    n = len(toks)
    short_val = spec.get("short_val", set())
    long_val = spec.get("long_val", set())
    short_flag = spec.get("short_flag", set())
    long_flag = spec.get("long_flag", set())
    long_opt_val = spec.get("long_opt_val", set())
    ignore_short = spec.get("ignore_short", set())
    dash_digits = spec.get("dash_digits", False)
    split_string = spec.get("split_string", False)
    allow_env_assign = spec.get("env_assign", False)
    positional = spec.get("positional", 0)
    seen_ddash = False

    while i < n:
        tok = toks[i]
        if not seen_ddash:
            if tok == "--":
                seen_ddash = True
                i += 1
                continue
            if dash_digits and len(tok) > 1 and tok[0] == "-" and tok[1:].isdigit():
                i += 1
                continue
            if tok.startswith("--") and len(tok) > 2:
                name, has_eq, val = tok[2:].partition("=")
                if split_string and name == "split-string":
                    if has_eq:
                        info["exec_string"] = val
                        i += 1
                    elif i + 1 < n:
                        info["exec_string"] = toks[i + 1]
                        i += 2
                    else:
                        info["unparsed"] = True
                        return toks[i:], info
                    if i < n:
                        info["exec_string"] += " " + " ".join(shlex.quote(t) for t in toks[i:])
                    return [], info
                if name in long_opt_val:
                    i += 1
                    continue
                if name in long_val:
                    if has_eq:
                        i += 1
                    elif i + 1 < n:
                        i += 2
                    else:
                        info["unparsed"] = True
                        return toks[i:], info
                    continue
                if name in long_flag and not has_eq:
                    i += 1
                    continue
                info["unparsed"] = True
                return toks[i:], info
            if tok.startswith("-") and len(tok) > 1:
                j = 1
                while j < len(tok):
                    ch = tok[j]
                    if ch in ignore_short:
                        info["ignore"] = True
                        return [], info
                    if split_string and ch == "S":
                        if j + 1 < len(tok):
                            sval = tok[j + 1:]
                            i += 1
                        elif i + 1 < n:
                            sval = toks[i + 1]
                            i += 2
                        else:
                            info["unparsed"] = True
                            return toks[i:], info
                        if i < n:
                            sval += " " + " ".join(shlex.quote(t) for t in toks[i:])
                        info["exec_string"] = sval
                        return [], info
                    if ch in short_val:
                        if j + 1 < len(tok):
                            i += 1
                        elif i + 1 < n:
                            i += 2
                        else:
                            info["unparsed"] = True
                            return toks[i:], info
                        j = len(tok)
                        break
                    if ch in short_flag:
                        j += 1
                        if j == len(tok):
                            i += 1
                        continue
                    info["unparsed"] = True
                    return toks[i:], info
                continue
        if positional > 0:
            positional -= 1
            i += 1
            continue
        if allow_env_assign:
            m = _VAR_ASSIGN_RE.match(tok)
            if m:
                inline_env[m.group(1)] = m.group(2)
                i += 1
                continue
        break
    return toks[i:], info


def _extract_find_execs(toks: list) -> list:
    """Extract command token lists from ``find ... -exec/-execdir/-ok/-okdir CMD ... ;|+``."""
    cmds = []
    i = 1
    n = len(toks)
    while i < n:
        if toks[i] in _FIND_EXEC_FLAGS:
            i += 1
            cmd = []
            while i < n and toks[i] not in (";", "+"):
                cmd.append(toks[i])
                i += 1
            if cmd:
                cmds.append(cmd)
        i += 1
    return cmds


def _tokens_and_env_info(segment: str):
    """Return ``(tokens_without_prefix_or_redirs, inline_env_dict, wrapper_info)``."""
    raw_pairs = _tokenize_with_quotes(segment)
    toks = _strip_redirections(raw_pairs)
    inline_env = {}
    info = {}
    while toks:
        base = os.path.basename(toks[0])
        if base in _PREFIX_WRAPPERS:
            toks, upd = _consume_wrapper_opts(toks, _PREFIX_WRAPPERS[base], inline_env)
            if upd.get("ignore"):
                info["ignore"] = True
                return [], inline_env, info
            if upd.get("exec_string") is not None:
                info["exec_string"] = upd["exec_string"]
                return [], inline_env, info
            if upd.get("unparsed"):
                info["unparsed"] = True
                return toks, inline_env, info
            continue
        if base == "xargs":
            toks, upd = _consume_wrapper_opts(toks, _XARGS_SPEC, inline_env)
            info["dynamic_argv"] = True
            if upd.get("unparsed"):
                info["unparsed"] = True
                return toks, inline_env, info
            continue
        if base == "find":
            find_cmds = _extract_find_execs(toks)
            if find_cmds:
                info["find_cmds"] = find_cmds
                info["dynamic_argv"] = True
            break
        m = _VAR_ASSIGN_RE.match(toks[0])
        if m:
            inline_env[m.group(1)] = m.group(2)
            toks = toks[1:]
            continue
        break
    return toks, inline_env, info


def _tokens_and_env(segment: str):
    """Return ``(tokens_without_prefix_or_redirs, inline_env_dict)``."""
    toks, inline_env, _ = _tokens_and_env_info(segment)
    return toks, inline_env


def _tokens(segment: str) -> list:
    return _tokens_and_env(segment)[0]


def _raw_tokens(segment: str) -> list:
    seg = segment.strip().lstrip("{").rstrip("}").strip()
    try:
        return shlex.split(seg, posix=True, comments=False)
    except ValueError:
        return seg.split()


def _expand_path(raw_path: str, local_vars: dict):
    """Expand ``$VAR``/``${VAR}`` from *local_vars* and safe env vars plus ``~``; return ``(path, dynamic)``."""
    def repl(match):
        name = match.group(1) or match.group(2)
        if name in local_vars:
            return local_vars[name]
        if name in _SAFE_ENV_VARS and name in os.environ:
            return os.environ[name]
        return match.group(0)

    expanded = _VAR_REF_RE.sub(repl, raw_path)
    expanded = os.path.expanduser(expanded)
    has_dyn = (DYNAMIC_ARG in expanded or "$" in expanded or bool(_DYNAMIC_CHARS_RE.search(expanded)))
    return expanded, has_dyn


def _shell_c_command(tokens: list):
    """Return inner command string if *tokens* invokes ``sh/bash/zsh/dash -c <cmd>``, else None."""
    if not tokens or os.path.basename(tokens[0]) not in _SHELL_NAMES:
        return None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return None
        if tok in ("-o", "+o"):
            i += 2
            continue
        if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
            return tokens[i + 1] if i + 1 < len(tokens) else None
        if not tok.startswith("-"):
            return None
        i += 1
    return None


def _git_c_aliases(tokens: list) -> dict:
    """Return ``{alias_name_lower: expansion}`` for ``-c alias.name=val`` options before the subcommand."""
    aliases = {}
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        val = None
        if tok == "-c":
            if i + 1 < len(tokens):
                val = tokens[i + 1]
            i += 2
        elif tok.startswith("-c") and len(tok) > 2:
            val = tok[2:]
            i += 1
        elif tok in _VALUE_GIT_OPTS:
            i += 2
        elif tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in _VALUE_GIT_OPTS:
            i += 1
        elif tok.startswith("-"):
            i += 1
        else:
            break
        if val:
            m = _GIT_ALIAS_RE.match(val)
            if m:
                aliases[m.group(1).strip().lower()] = m.group(2)
    return aliases


def _git_sub_args(tokens: list):
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _VALUE_GIT_OPTS:
            i += 2
            continue
        if tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in _VALUE_GIT_OPTS:
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tokens[i], tokens[i + 1:]
    return None, []


def _git_invocation(tokens: list, inline_env=None, _depth: int = 0):
    """``(subcommand, dash_c_dirs, argv, git_dir, work_tree)`` when *tokens* starts git, else None."""
    if not tokens or _depth > 4:
        return None
    if os.path.basename(tokens[0]).lower() not in ("git", "git.exe"):
        return None
    sub, argv = _git_sub_args(tokens)
    if sub is None:
        return None
    dash_c = []
    aliases = {}
    git_dir = (inline_env or {}).get("GIT_DIR")
    work_tree = (inline_env or {}).get("GIT_WORK_TREE")
    sub_idx = None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "-C":
            dash_c.append(tokens[i + 1] if i + 1 < len(tokens) else "")
            i += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            dash_c.append(tok[2:])
            i += 1
            continue
        if tok == "-c":
            if i + 1 < len(tokens):
                m = _GIT_ALIAS_RE.match(tokens[i + 1])
                if m:
                    aliases[m.group(1).strip().lower()] = m.group(2)
            i += 2
            continue
        if tok.startswith("-c") and len(tok) > 2:
            m = _GIT_ALIAS_RE.match(tok[2:])
            if m:
                aliases[m.group(1).strip().lower()] = m.group(2)
            i += 1
            continue
        if tok == "--git-dir":
            git_dir = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
            continue
        if tok.startswith("--git-dir="):
            git_dir = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--work-tree":
            work_tree = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
            continue
        if tok.startswith("--work-tree="):
            work_tree = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in _VALUE_GIT_OPTS:
            i += 2
            continue
        if tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in _VALUE_GIT_OPTS:
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok == sub:
            sub_idx = i
            break
        i += 1
    if sub.lower() in aliases:
        exp = aliases[sub.lower()].strip()
        if not exp.startswith("!") and sub_idx is not None:
            exp_toks = _safe_shlex_split(exp)
            if exp_toks:
                # Replace the alias subcommand in place so -C/--git-dir/--work-tree and argv stay intact,
                # dropping matching alias.* -c entries to avoid re-expanding infinitely.
                prefix = []
                j = 0
                while j < sub_idx:
                    t = tokens[j]
                    if t == "-c" and j + 1 < sub_idx:
                        m = _GIT_ALIAS_RE.match(tokens[j + 1])
                        if m and m.group(1).strip().lower() == sub.lower():
                            j += 2
                            continue
                        prefix.extend([t, tokens[j + 1]])
                        j += 2
                        continue
                    if t.startswith("-c") and len(t) > 2:
                        m = _GIT_ALIAS_RE.match(t[2:])
                        if m and m.group(1).strip().lower() == sub.lower():
                            j += 1
                            continue
                    prefix.append(t)
                    j += 1
                rebuilt = prefix + exp_toks + tokens[sub_idx + 1:]
                return _git_invocation(rebuilt, inline_env, _depth + 1)
    return sub, dash_c, argv, git_dir, work_tree


def _strip_cd_flags(args: list) -> list:
    i = 0
    while i < len(args):
        if args[i] == "--":
            return args[i + 1:]
        if args[i] in ("-P", "-L", "-e", "-@"):
            i += 1
            continue
        break
    return args[i:]


def _is_harness_prep(tokens: list, local_vars: dict = None) -> bool:
    if not tokens:
        return False
    lv = local_vars or {}
    for idx, tok in enumerate(tokens):
        exp, _ = _expand_path(tok, lv)
        if os.path.basename(exp) == "run.py":
            rest = tokens[idx + 1:]
            if "snapshot" in rest or "lock" in rest:
                return True
    return False


def _is_harness_snapshot_cmd(tokens: list, local_vars: dict = None) -> bool:
    if not tokens:
        return False
    lv = local_vars or {}
    for idx, tok in enumerate(tokens):
        exp, _ = _expand_path(tok, lv)
        if os.path.basename(exp) == "run.py":
            return "snapshot" in tokens[idx + 1:]
    return False


def _walk_shell(command: str, base_dir: str = None):
    """Unified scope-, var-, cd/pushd/popd-, and ``sh -c``-aware iterator over shell segments."""
    base = os.path.abspath(os.path.expanduser(base_dir)) if base_dir else os.getcwd()
    scope_stack = []
    cd_dir, prev_cd, dir_stack, cd_unresolved = None, None, [], False
    local_vars = {}

    def walk(items):
        nonlocal cd_dir, prev_cd, dir_stack, cd_unresolved, local_vars
        for item in items:
            kind = item[0]
            if kind == "enter":
                scope_stack.append((cd_dir, prev_cd, list(dir_stack), cd_unresolved, dict(local_vars)))
                continue
            if kind == "exit":
                if scope_stack:
                    cd_dir, prev_cd, dir_stack, cd_unresolved, local_vars = scope_stack.pop()
                continue
            raw, unquoted = item[1], item[2]
            rtoks = _raw_tokens(raw)
            if rtoks:
                if rtoks[0] == "export":
                    for assign in rtoks[1:]:
                        m = _VAR_ASSIGN_RE.match(assign)
                        if m:
                            val, dyn = _expand_path(m.group(2), local_vars)
                            if not dyn:
                                local_vars[m.group(1)] = val
                    continue
                if all(_VAR_ASSIGN_RE.match(t) for t in rtoks):
                    for assign in rtoks:
                        m = _VAR_ASSIGN_RE.match(assign)
                        val, dyn = _expand_path(m.group(2), local_vars)
                        if not dyn:
                            local_vars[m.group(1)] = val
                        else:
                            local_vars.pop(m.group(1), None)
                    continue
            toks, inline_env, winfo = _tokens_and_env_info(raw)
            if winfo.get("ignore"):
                continue
            if winfo.get("exec_string") is not None:
                yield from walk([("enter",)] + _scan_shell(winfo["exec_string"]) + [("exit",)])
                continue
            if winfo.get("find_cmds"):
                for fcmd in winfo["find_cmds"]:
                    f_raw = " ".join(shlex.quote(t) for t in fcmd)
                    f_toks, f_env, f_info = _tokens_and_env_info(f_raw)
                    if f_info.get("ignore"):
                        continue
                    if f_info.get("exec_string") is not None:
                        yield from walk([("enter",)] + _scan_shell(f_info["exec_string"]) + [("exit",)])
                        continue
                    if f_toks:
                        yield dict(
                            raw=f_raw, unquoted=f_raw, toks=f_toks, inline_env=f_env,
                            cd_dir=cd_dir, cd_unresolved=cd_unresolved, local_vars=local_vars, base=base,
                            dynamic_argv=True, unparsed=bool(f_info.get("unparsed")), unparsed_commit=False,
                        )
                continue
            if not toks:
                continue
            if winfo.get("unparsed"):
                unparsed_commit = bool(_GIT_WORD_RE.search(raw) and _COMMIT_WORD_RE.search(raw))
                yield dict(
                    raw=raw, unquoted=unquoted, toks=toks, inline_env=inline_env,
                    cd_dir=cd_dir, cd_unresolved=cd_unresolved, local_vars=local_vars, base=base,
                    dynamic_argv=bool(winfo.get("dynamic_argv")), unparsed=True, unparsed_commit=unparsed_commit,
                )
                continue
            # A7: expand command name token via local_vars / safe env vars.
            exp0, dyn0 = _expand_path(toks[0], local_vars)
            if dyn0:
                if any(_COMMIT_WORD_RE.search(t) for t in toks[1:]):
                    yield dict(
                        raw=raw, unquoted=unquoted, toks=toks, inline_env=inline_env,
                        cd_dir=cd_dir, cd_unresolved=cd_unresolved, local_vars=local_vars, base=base,
                        dynamic_argv=bool(winfo.get("dynamic_argv")), unparsed=True, unparsed_commit=True,
                    )
                    continue
            elif exp0 != toks[0]:
                toks = [exp0] + toks[1:]
            # A6: recursively scan `eval` arguments; fail closed on dynamic string containing `commit`.
            if toks[0] == "eval":
                ev_args = toks[2:] if len(toks) > 1 and toks[1] == "--" else toks[1:]
                joined = " ".join(ev_args)
                ev_exp, _ = _expand_path(joined, local_vars)
                if ("$" in ev_exp or "`" in ev_exp) and _COMMIT_WORD_RE.search(ev_exp):
                    yield dict(
                        raw=raw, unquoted=unquoted, toks=toks, inline_env=inline_env,
                        cd_dir=cd_dir, cd_unresolved=cd_unresolved, local_vars=local_vars, base=base,
                        dynamic_argv=True, unparsed=True, unparsed_commit=True,
                    )
                    continue
                if ev_exp.strip():
                    yield from walk([("enter",)] + _scan_shell(ev_exp) + [("exit",)])
                continue
            inner = _shell_c_command(toks)
            if inner is not None:
                yield from walk([("enter",)] + _scan_shell(inner) + [("exit",)])
                continue
            if toks[0] in ("cd", "pushd"):
                cd_args = _strip_cd_flags(toks[1:])
                target = cd_args[0] if cd_args else "~"
                if toks[0] == "pushd" and cd_dir is not None:
                    dir_stack.append(cd_dir)
                if target == "-":
                    if prev_cd is None:
                        cd_unresolved = True
                        cd_dir = "-"
                    else:
                        cd_dir, prev_cd = prev_cd, cd_dir
                        cd_unresolved = False
                    continue
                expanded, dyn = _expand_path(target, local_vars)
                if dyn:
                    cd_unresolved = True
                    cd_dir = target
                elif os.path.isabs(expanded):
                    prev_cd = cd_dir
                    cd_dir = os.path.normpath(expanded)
                    cd_unresolved = False
                elif cd_unresolved:
                    cd_dir = os.path.join(cd_dir or "", expanded)
                else:
                    prev_cd = cd_dir
                    cur = cd_dir if cd_dir is not None else base
                    cd_dir = os.path.normpath(os.path.join(cur, expanded))
                    cd_unresolved = False
                continue
            if toks[0] == "popd":
                if dir_stack:
                    prev_cd = cd_dir
                    cd_dir = dir_stack.pop()
                    cd_unresolved = False
                else:
                    cd_unresolved = True
                continue
            yield dict(
                raw=raw, unquoted=unquoted, toks=toks, inline_env=inline_env,
                cd_dir=cd_dir, cd_unresolved=cd_unresolved, local_vars=local_vars, base=base,
                dynamic_argv=bool(winfo.get("dynamic_argv")), unparsed=False, unparsed_commit=False,
            )

    yield from walk(_scan_shell(command))


def _resolve_parts(parts: list, cur, local_vars: dict):
    """Resolve sequential relative/absolute path parts; return ``(resolved_path, is_dynamic)``."""
    for part in parts:
        if not part:
            return part, True
        exp, dyn = _expand_path(part, local_vars)
        if dyn:
            return part, True
        if os.path.isabs(exp):
            cur = os.path.normpath(exp)
        elif cur is None:
            return part, True
        else:
            cur = os.path.normpath(os.path.join(cur, exp))
    return cur, False


def _git_dir_to_repo(path: str):
    """Infer repo root from a ``--git-dir`` / ``GIT_DIR`` path when it exists."""
    p = os.path.normpath(path)
    if os.path.basename(p) == ".git":
        return os.path.dirname(p)
    if os.path.isdir(p):
        return p
    return None


def _is_safe_branch_checkout(sub: str, argv: list) -> bool:
    """Allow ``git checkout -b/-B <branch>`` and ``git switch -c/-C <branch>`` (no file overwrite)."""
    if sub == "checkout":
        return bool(argv) and argv[0] in ("-b", "-B")
    if sub == "switch":
        return bool(argv) and argv[0] in ("-c", "-C")
    return False


def _is_benign_pre_commit_git(sub: str, argv: list) -> bool:
    if sub in ("add", "config", "status", "diff", "log", "show", "rev-parse", "ls-files", "branch", "tag", "fetch"):
        return True
    if sub == "checkout" and argv and argv[0] == "-q" and len(argv) >= 2 and argv[1] in ("-b", "-B"):
        return True
    return _is_safe_branch_checkout(sub, argv)


def _lookup_repo_alias(repo_dir: str, sub: str):
    """Return ``(status, value)`` where status is ``ok``/``none``/``timeout``."""
    try:
        proc = subprocess.run(
            ["git", "-C", repo_dir, "config", "--get", "alias.%s" % sub],
            capture_output=True, text=True, timeout=2, env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return "timeout", None
    except Exception:  # noqa: BLE001 - missing git binary etc.
        return "none", None
    if proc.returncode == 0:
        val = proc.stdout.strip()
        return ("ok", val) if val else ("none", None)
    return "none", None


def _git_calls(command: str, base_dir: str = None, _depth: int = 0) -> list:
    """Every git invocation in *command* with scope-accurate ``cd``, ``-C``, ``--git-dir``, and mutation tracking."""
    if _depth > 4:
        return []
    calls = []
    saw_repo_create = False
    saw_harness_prep = False
    saw_mutation = False

    for seg in _walk_shell(command, base_dir=base_dir):
        toks = seg["toks"]
        lv = seg["local_vars"]
        dyn_argv = bool(seg.get("dynamic_argv"))
        if seg.get("unparsed_commit"):
            calls.append({
                "sub": "commit",
                "dash_c": None,
                "cd": seg["cd_dir"],
                "segment": seg["raw"],
                "argv": [],
                "unresolved_path": seg["cd_unresolved"],
                "saw_repo_create": saw_repo_create,
                "saw_harness_prep": saw_harness_prep,
                "saw_mutation": saw_mutation,
                "dynamic_argv": True,
                "unparsed_commit": True,
            })
            continue
        if seg.get("unparsed"):
            continue
        if _is_harness_prep(toks, lv):
            saw_harness_prep = True
            continue
        found = _git_invocation(toks, seg["inline_env"])
        if found:
            sub, dash_c_list, argv, git_dir_raw, work_tree_raw = found
            if sub in ("init", "clone"):
                saw_repo_create = True
            cur = None if seg["cd_unresolved"] else (seg["cd_dir"] if seg["cd_dir"] is not None else seg["base"])
            dash_c_resolved, dash_c_dyn = None, False
            if dash_c_list:
                dash_c_resolved, dash_c_dyn = _resolve_parts(dash_c_list, cur, lv)
                if not dash_c_dyn:
                    cur = dash_c_resolved
            git_dir_dyn = False
            override_dir = None
            if work_tree_raw is not None:
                wt, wt_dyn = _resolve_parts([work_tree_raw], cur, lv)
                if wt_dyn:
                    git_dir_dyn = True
                    override_dir = work_tree_raw
                else:
                    override_dir = wt
            elif git_dir_raw is not None:
                gd, gd_dyn = _resolve_parts([git_dir_raw], cur, lv)
                if gd_dyn:
                    git_dir_dyn = True
                    override_dir = git_dir_raw
                else:
                    override_dir = _git_dir_to_repo(gd) or gd
            unresolved = (dash_c_dyn if dash_c_list else seg["cd_unresolved"]) or git_dir_dyn
            target_dir = override_dir if override_dir is not None else (dash_c_resolved if dash_c_list else None)
            # A8: check !-prefixed inline `-c alias.<sub>=!...` shell aliases.
            c_aliases = _git_c_aliases(toks)
            c_exp = c_aliases.get(sub.lower(), "").strip() if c_aliases else ""
            if c_exp.startswith("!"):
                alias_calls = _git_calls(c_exp[1:], base_dir=target_dir or cur, _depth=_depth + 1)
                for ac in alias_calls:
                    ac.setdefault("dash_c", target_dir)
                    if target_dir is not None and ac.get("dash_c") is None:
                        ac["dash_c"] = target_dir
                    ac["dynamic_argv"] = ac.get("dynamic_argv") or dyn_argv
                    ac["saw_repo_create"] = ac.get("saw_repo_create") or saw_repo_create
                    ac["saw_harness_prep"] = ac.get("saw_harness_prep") or saw_harness_prep
                    ac["saw_mutation"] = ac.get("saw_mutation") or saw_mutation
                    calls.append(ac)
                continue
            # A9: for unrecognized subcommands, resolve configured repo aliases iteratively
            # (zero overhead on normal paths; bounded hops + cycle detection fail closed).
            alias_handled = False
            seen_aliases = set()
            max_alias_hops = 8
            while (sub not in GATED_SUBS and sub not in BLOCKED_PLUMBING
                    and sub not in _GIT_WRITE_SUBS and not _is_benign_pre_commit_git(sub, argv)
                    and sub.lower() not in _get_git_builtins()):
                probe_dir = target_dir or cur
                if not (probe_dir and not unresolved and os.path.isdir(probe_dir)):
                    break
                sub_key = sub.lower()
                if sub_key in seen_aliases or len(seen_aliases) >= max_alias_hops:
                    calls.append({
                        "sub": "commit",
                        "dash_c": target_dir,
                        "cd": seg["cd_dir"],
                        "segment": seg["raw"],
                        "argv": list(argv or []),
                        "unresolved_path": unresolved,
                        "saw_repo_create": saw_repo_create,
                        "saw_harness_prep": saw_harness_prep,
                        "saw_mutation": saw_mutation,
                        "dynamic_argv": True,
                        "unparsed_commit": True,
                    })
                    alias_handled = True
                    break
                seen_aliases.add(sub_key)
                astat, aval = _lookup_repo_alias(probe_dir, sub)
                if astat == "timeout":
                    calls.append({
                        "sub": "commit",
                        "dash_c": target_dir,
                        "cd": seg["cd_dir"],
                        "segment": seg["raw"],
                        "argv": list(argv or []),
                        "unresolved_path": unresolved,
                        "saw_repo_create": saw_repo_create,
                        "saw_harness_prep": saw_harness_prep,
                        "saw_mutation": saw_mutation,
                        "dynamic_argv": True,
                        "unparsed_commit": True,
                    })
                    alias_handled = True
                    break
                if astat != "ok" or not aval:
                    break
                if aval.startswith("!"):
                    alias_calls = _git_calls(aval[1:], base_dir=probe_dir, _depth=_depth + 1)
                    for ac in alias_calls:
                        if target_dir is not None and ac.get("dash_c") is None:
                            ac["dash_c"] = target_dir
                        ac["dynamic_argv"] = ac.get("dynamic_argv") or dyn_argv
                        ac["saw_repo_create"] = ac.get("saw_repo_create") or saw_repo_create
                        ac["saw_harness_prep"] = ac.get("saw_harness_prep") or saw_harness_prep
                        ac["saw_mutation"] = ac.get("saw_mutation") or saw_mutation
                        calls.append(ac)
                    alias_handled = True
                    break
                exp_toks = _safe_shlex_split(aval)
                exp_found = _git_invocation(["git"] + exp_toks + list(argv or []), seg["inline_env"])
                if not exp_found:
                    break
                sub = exp_found[0]
                argv = exp_found[2]
            if alias_handled:
                continue
            if sub in GATED_SUBS or sub in BLOCKED_PLUMBING:
                calls.append({
                    "sub": sub,
                    "dash_c": target_dir,
                    "cd": seg["cd_dir"],
                    "segment": seg["raw"],
                    "argv": list(argv or []),
                    "unresolved_path": unresolved,
                    "saw_repo_create": saw_repo_create,
                    "saw_harness_prep": saw_harness_prep,
                    "saw_mutation": saw_mutation,
                    "dynamic_argv": dyn_argv,
                })
            else:
                if not _is_benign_pre_commit_git(sub, argv) and sub in _GIT_WRITE_SUBS:
                    saw_mutation = True
                calls.append({
                    "sub": sub,
                    "dash_c": target_dir,
                    "cd": seg["cd_dir"],
                    "segment": seg["raw"],
                    "argv": list(argv or []),
                    "unresolved_path": unresolved,
                    "saw_repo_create": saw_repo_create,
                    "saw_harness_prep": saw_harness_prep,
                    "saw_mutation": saw_mutation,
                    "dynamic_argv": dyn_argv,
                })
        elif _is_write_segment(toks, seg["unquoted"]):
            saw_mutation = True

    return calls


def _abs(path: str, base: str) -> str:
    return os.path.abspath(os.path.join(base, os.path.expanduser(path)))


def _resolve_dir(call: dict, args: dict):
    """Repo directory in brief order: ``git -C`` / ``--work-tree`` / ``--git-dir``, last ``cd``, then ``args["workdir"]``."""
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else ""
    base = os.path.abspath(os.path.expanduser(workdir)) if workdir else os.getcwd()
    if call.get("dash_c") is not None:
        return _abs(call["dash_c"], base), "git -C"
    if call.get("cd") is not None:
        return _abs(call["cd"], base), "cd"
    if workdir:
        return os.path.abspath(os.path.expanduser(workdir)), "workdir"
    return None, ""


def _toplevel(repo_dir: str):
    """Worktree root. Walks up for a `.git` directory first (zero subprocesses); falls back to git."""
    if not os.path.isdir(repo_dir):
        return None
    d = os.path.abspath(repo_dir)
    while True:
        git_entry = os.path.join(d, ".git")
        if os.path.isdir(git_entry):
            return os.path.realpath(d)
        if os.path.isfile(git_entry):
            break  # worktree / submodule: ask git
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    try:
        proc = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=15, env=_subprocess_env(),
        )
    except Exception as exc:  # noqa: BLE001 - missing git binary etc. = not a repo
        logger.warning("sv-gate: rev-parse probe failed in %s (%s)", repo_dir, exc)
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip().splitlines()
    return os.path.realpath(top[0]) if top else None


def _skip_reason(command: str):
    """``None`` = no marker, ``""`` = marker with an empty reason, else the reason text."""
    match = _SKIP_RE.search(command)
    if match is None:
        return None
    return match.group(1).strip()


def _norm_repo(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path.strip()))))


def _exempt_repos() -> set:
    try:
        with open(_config_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return set()
    except Exception as exc:  # noqa: BLE001 - a broken config must not silently exempt anything
        logger.warning("sv-gate: cannot read %s (%s) — treating as no exemptions", _config_path(), exc)
        return set()
    repos = raw.get("exempt_repos") if isinstance(raw, dict) else None
    if not isinstance(repos, list):
        return set()
    return {_norm_repo(item) for item in repos if isinstance(item, str) and item.strip()}


def _fast_repos() -> set:
    """Repos opted into stateless `run.py scan` on commit (no auto-snapshot, Strict on high-risk or LOCK)."""
    out = set()
    try:
        with open(_config_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        repos = raw.get("fast_repos") if isinstance(raw, dict) else None
        if isinstance(repos, list):
            for item in repos:
                if isinstance(item, str) and item.strip():
                    out.add(_norm_repo(item))
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001 - broken config must not silently widen fast mode
        logger.warning("sv-gate: cannot read %s (%s) — ignoring fast_repos", _config_path(), exc)
    env_val = os.environ.get("SV_FAST_REPOS", "")
    if env_val.strip():
        for item in env_val.split(os.pathsep):
            if item.strip():
                out.add(_norm_repo(item))
    return out



# ----------------------------------------------------------------------------- snapshot state


def _state_path(repo: str) -> str:
    return os.path.join(repo, STATE_REL)


def _read_state(repo: str):
    """``(status, state)`` with status ``ok`` / ``missing`` / ``invalid``.

    ``invalid`` covers unreadable JSON and a state without a ``head``: both fail closed, and
    neither is ever renamed away (the file is evidence).
    """
    path = _state_path(repo)
    if not os.path.isfile(path):
        return "missing", None
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return "invalid", None
    if not isinstance(state, dict) or not isinstance(state.get("head"), str) or not state["head"].strip():
        return "invalid", None
    return "ok", state


def _current_head(repo: str, timeout: float = 15):
    """Return HEAD commit SHA, ``""`` for confirmed unborn repo, or ``None`` on timeout/error."""
    try:
        proc = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", "HEAD^{commit}"],
                              capture_output=True, text=True, timeout=timeout, env=_subprocess_env())
    except Exception:  # noqa: BLE001 - timeout or probe error must be distinct from unborn
        return None
    if proc.returncode == 0:
        return proc.stdout.strip()
    if proc.returncode == 1:
        return ""
    return None


def _archive_state(repo: str):
    """Rename the state file to ``sv-state.<UTC yyyymmddTHHMMSS>.json``; never deletes."""
    src = _state_path(repo)
    if not os.path.isfile(src):
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    folder = os.path.dirname(src)
    dest = os.path.join(folder, "sv-state.%s.json" % stamp)
    counter = 1
    while os.path.exists(dest):
        dest = os.path.join(folder, "sv-state.%s.%d.json" % (stamp, counter))
        counter += 1
    os.replace(src, dest)
    return dest


# ----------------------------------------------------------------------------- harness


_COMMIT_VALUE_LONG = {"message", "file", "reuse-message", "reedit-message", "author", "date", "template",
                      "fixup", "squash", "cleanup", "trailer", "untracked-files", "gpg-sign"}
_COMMIT_FLAG_LONG = {"all", "include", "only", "amend", "quiet", "verbose", "no-verify", "signoff",
                     "no-signoff", "allow-empty", "allow-empty-message", "no-edit", "edit", "gpg-sign",
                     "no-gpg-sign", "reset-author", "no-post-rewrite", "dry-run", "short", "branch",
                     "porcelain", "long", "status", "no-status", "no-renames", "wait", "no-wait",
                     "pathspec-file-nul", "untracked-files"}
_COMMIT_BAD_LONG = {"pathspec-from-file"}
_COMMIT_VALUE_SHORT = set("mFCctu")
_COMMIT_FLAG_SHORT = set("aioqvensS")


def _parse_commit_args(argv: list) -> dict:
    out = dict(all=False, include=False, only=False, pathspecs=[], bad=False, interactive=False)
    i, after_dash = 0, False
    while i < len(argv):
        tok = argv[i]
        i += 1
        if after_dash:
            out["pathspecs"].append(tok)
            continue
        if tok == "--":
            after_dash = True
            continue
        if tok.startswith("--"):
            name, has_eq, _ = tok[2:].partition("=")
            if name in _COMMIT_BAD_LONG:
                out["bad"] = True
                if not has_eq and i < len(argv):
                    i += 1
                continue
            if name in _COMMIT_VALUE_LONG and name not in _COMMIT_FLAG_LONG:
                if not has_eq:
                    if i >= len(argv):
                        out["bad"] = True
                    else:
                        i += 1
                continue
            if name in _COMMIT_FLAG_LONG:
                if name == "all":
                    out["all"] = True
                elif name == "include":
                    out["include"] = True
                elif name == "only":
                    out["only"] = True
                continue
            out["bad"] = True
            continue
        if tok.startswith("-") and len(tok) > 1:
            j = 1
            while j < len(tok):
                ch = tok[j]
                if ch in _COMMIT_FLAG_SHORT:
                    if ch == "a":
                        out["all"] = True
                    elif ch == "i":
                        out["include"] = True
                    elif ch == "o":
                        out["only"] = True
                    j += 1
                    continue
                if ch in _COMMIT_VALUE_SHORT:
                    if ch == "u":
                        # `-u` may be standalone or take a mode (`-uno`, `-unormal`, `-uall`).
                        j = len(tok)
                        continue
                    if j + 1 < len(tok):
                        j = len(tok)
                    elif i < len(argv):
                        i += 1
                        j = len(tok)
                    else:
                        out["bad"] = True
                        j = len(tok)
                    continue
                out["bad"] = True
                j += 1
            continue
        out["pathspecs"].append(tok)
    return out


def _interactive_add(argv: list) -> bool:
    for tok in argv:
        if tok in ("-p", "--patch", "-i", "--interactive", "-e", "--edit"):
            return True
        if tok.startswith("-") and not tok.startswith("--") and any(c in tok[1:] for c in "pie"):
            return True
    return False


def _git_path(repo: str, name: str) -> str:
    proc = subprocess.run(["git", "-C", repo, "rev-parse", "--git-path", name], capture_output=True,
                          text=True, timeout=15, env=_subprocess_env())
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "rev-parse --git-path failed")
    out = proc.stdout.strip()
    return out if os.path.isabs(out) else os.path.abspath(os.path.join(repo, out))


def _sim_env(repo: str, index_file: str, obj_dir: str) -> dict:
    env = _subprocess_env()
    env["GIT_INDEX_FILE"] = index_file
    env["GIT_OBJECT_DIRECTORY"] = obj_dir
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = _git_path(repo, "objects")
    return env


def _sim_add(repo: str, cwd: str, argv: list, env: dict, timeout=10) -> bool:
    try:
        proc = subprocess.run(["git", *argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)
    except Exception:  # noqa: BLE001 - unassessable command: caller falls back to ALL
        return False
    return proc.returncode == 0


def _changed_in_index(repo: str, env: dict, pathspecs=None, current_head=None) -> list:
    head = _current_head(repo) if current_head is None else current_head
    if head is None:
        raise RuntimeError("cannot determine HEAD for commit-set")
    args = ["diff", "--cached", "--name-only", "-z", "HEAD"] if head else ["ls-files", "-z"]
    if pathspecs:
        args += ["--", *pathspecs]
    proc = subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True,
                          text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "cannot list simulated index changes")
    return sorted(p for p in proc.stdout.split("\0") if p)


def _commit_set_file(repo: str, calls: list, idx: int, args: dict, current_head=None):
    tmp = tempfile.mkdtemp(prefix="sv-gate-commitset-")
    try:
        opts = _parse_commit_args(calls[idx].get("argv") or [])
        commit_cwd, _ = _resolve_dir(calls[idx], args)
        commit_cwd = commit_cwd or repo
        prior_adds = []
        for prev in calls[:idx]:
            if prev.get("sub") != "add":
                continue
            prev_cwd, _ = _resolve_dir(prev, args)
            if prev_cwd and _toplevel(prev_cwd) != repo:
                continue
            prior_adds.append((prev_cwd or repo, prev.get("argv") or []))

        dyn_argv = bool(calls[idx].get("dynamic_argv"))
        if not prior_adds and not opts["all"] and not opts["pathspecs"] and not opts["bad"] and not dyn_argv:
            # Fast path: commit takes the real index as-is — no index copy or simulation needed.
            paths = _changed_in_index(repo, _subprocess_env(), current_head=current_head)
            out = os.path.join(tmp, "commit-set.json")
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(dict(paths=paths, all=False), fh, ensure_ascii=True)
            return out, tmp

        real_index = _git_path(repo, "index")
        index_file = os.path.join(tmp, "index")
        if os.path.isfile(real_index):
            shutil.copyfile(real_index, index_file)
        obj_dir = os.path.join(tmp, "objects")
        os.makedirs(obj_dir, exist_ok=True)
        env = _sim_env(repo, index_file, obj_dir)
        ok = True
        for add_cwd, argv in prior_adds:
            if _interactive_add(argv):
                ok = False
                break
            if not _sim_add(repo, add_cwd, ["add", *argv], env):
                ok = False
                break
        all_sentinel = bool(opts["bad"] or not ok or dyn_argv)
        if not all_sentinel:
            if opts["all"]:
                ok = _sim_add(repo, repo, ["add", "-u"], env)
                if not ok:
                    all_sentinel = True
            if opts["pathspecs"]:
                if not _sim_add(repo, commit_cwd, ["add", "-A", "--", *opts["pathspecs"]], env):
                    all_sentinel = True
        if all_sentinel:
            _sim_add(repo, repo, ["add", "-u"], env)
            paths = _changed_in_index(repo, env, current_head=current_head)
        elif opts["pathspecs"] and not opts["include"]:
            paths = _changed_in_index(repo, env, opts["pathspecs"], current_head=current_head)
        else:
            paths = _changed_in_index(repo, env, current_head=current_head)
        out = os.path.join(tmp, "commit-set.json")
        with open(out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(dict(paths=paths, all=all_sentinel, index=index_file, objects=obj_dir), fh, ensure_ascii=True)
        return out, tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _run_check(repo: str, harness: str, commit_set=None):
    """``(exit_code, stdout, stderr, seconds)``; exit_code ``"timeout"`` on TimeoutExpired."""
    started = time.time()
    argv = [sys.executable, "-B", harness, "check", "--json"]
    if commit_set:
        argv += ["--commit-set", commit_set]
    try:
        proc = subprocess.run(
            argv, cwd=repo, capture_output=True, text=True, timeout=CHECK_TIMEOUT, env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return "timeout", "", "check timed out after %ss" % CHECK_TIMEOUT, time.time() - started
    return proc.returncode, proc.stdout, proc.stderr, time.time() - started


def _json_report(stdout: str):
    """Parse ``check --json``; returns the report dict or None."""
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        report = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            report = json.loads(text[start:end + 1])
        except ValueError:
            return None
    return report if isinstance(report, dict) else None


def _fail_lines(report: dict) -> list:
    """One line per failed check, straight from the JSON report (name + reason)."""
    checks = report.get("checks") if isinstance(report.get("checks"), dict) else {}
    failed = report.get("failed")
    if not isinstance(failed, list):
        failed = [name for name, value in checks.items()
                  if isinstance(value, dict) and value.get("status") == "fail"]
    lines = []
    for name in failed:
        check = checks.get(name)
        if not isinstance(check, dict):
            check = {}
        reason = check.get("reason")
        if not reason and isinstance(check.get("reasons"), list) and check["reasons"]:
            reason = "; ".join(str(r) for r in check["reasons"][:5])
        hits = check.get("hits") if isinstance(check.get("hits"), list) else []
        if not reason and hits:
            parts = []
            for hit in hits[:5]:
                if not isinstance(hit, dict):
                    continue
                ln = hit.get("line") if hit.get("line") is not None else hit.get("old_line")
                rule = hit.get("rule")
                loc = "%s:%s" % (hit.get("path"), ln if ln is not None else "?")
                parts.append("%s [%s]" % (loc, rule) if rule else loc)
            reason = "%d hit(s): %s" % (len(hits), ", ".join(parts))
            hint = next((hit.get("hint") for hit in hits
                         if isinstance(hit, dict) and hit.get("hint")), None)
            if hint:
                reason += " — hint: %s" % hint
        violations = check.get("violations") if isinstance(check.get("violations"), list) else []
        if not reason and violations:
            label = {"worktree": "PRE violation(s)", "relock": "relock violation(s)",
                     "late_snapshot": "late path(s)"}.get(name, "violation(s)")
            reason = "%d %s: %s" % (len(violations), label, ", ".join(
                str(item.get("path")) for item in violations[:5] if isinstance(item, dict)))
        mismatch = check.get("mismatch") if isinstance(check.get("mismatch"), list) else []
        if not reason and mismatch:
            reason = "LOCK mismatch: " + ", ".join(
                str(item.get("path")) for item in mismatch[:5] if isinstance(item, dict))
        lines.append("FAIL %s: %s" % (name, reason or "(no reason in report)"))
    return lines


def _raw_lines(stdout: str, stderr: str) -> list:
    """Fallback when the report cannot be parsed: first 20 lines of stdout+stderr."""
    text = "\n".join(part for part in (stdout or "", stderr or "") if part)
    return [line.rstrip() for line in text.strip().splitlines()[:20]]


def _block_message(repo: str, code, elapsed: float, lines: list) -> str:
    header = ("sv-gate: BLOCKED — the scientific-verification check did not pass for %s "
              "(harness exit %s, %.0fs)" % (repo, code, elapsed))
    parts = [header]
    if lines:
        parts.append("\n".join(lines))
    parts.append(_next_steps())
    return "\n\n".join(parts)


# ----------------------------------------------------------------------------- auto-snapshot

_WRITE_TOOLS = ("write_file", "patch")
_WRITE_CMDS = {"tee", "cp", "mv", "rm", "touch", "mkdir", "rmdir", "patch", "install", "truncate"}
_GIT_WRITE_SUBS = {"apply", "checkout", "restore", "stash", "rm", "mv", "revert", "cherry-pick",
                   "merge", "rebase", "reset", "am", "clean"}
_DEVNULL_REDIRECT_RE = re.compile(r"(?:\d*|&)>>?\s*/dev/null\b")
_WRITE_REDIRECT_RE = re.compile(r"(?<![<>=&-])>>?(?![&-])")
_PATCH_FILE_RE = re.compile(
    r"^(?:\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+(.+?)\s*$|\+\+\+\s+[bB]/(.+?)\s*$)", re.M)
_STATE_TAMPER_RE = re.compile(
    r"(?:\.agents|scratch|sv-state|sv-lock-history|\brm\b|\brmdir\b|\bmv\b|\bclean\b|\bpython)", re.I)


def _is_write_segment(toks: list, unquoted: str) -> bool:
    cleaned = _DEVNULL_REDIRECT_RE.sub("", unquoted)
    if _WRITE_REDIRECT_RE.search(cleaned):
        return True
    if not toks:
        return False
    base = os.path.basename(toks[0])
    if base in _WRITE_CMDS:
        return True
    if base == "sed":
        for tok in toks[1:]:
            if tok == "--in-place" or tok.startswith("--in-place="):
                return True
            if tok.startswith("-") and not tok.startswith("--") and "i" in tok[1:]:
                return True
        return False
    if base.lower() in ("git", "git.exe"):
        found = _git_invocation(toks)
        return bool(found and found[0] in _GIT_WRITE_SUBS)
    return False


def _is_write_command(command: str) -> bool:
    return any(_is_write_segment(_tokens(item[1]), item[2])
               for item in _scan_shell(command) if item[0] == "seg")


def _write_repos(command: str, args: dict) -> list:
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else ""
    base = os.path.abspath(os.path.expanduser(workdir)) if workdir else os.getcwd()
    repos, seen = [], set()

    for seg in _walk_shell(command, base_dir=workdir or None):
        toks = seg["toks"]
        if _is_harness_snapshot_cmd(toks, seg["local_vars"]):
            continue
        if not _is_write_segment(toks, seg["unquoted"]):
            continue
        found = _git_invocation(toks, seg["inline_env"])
        repo_dir = None
        if found and found[0] in _GIT_WRITE_SUBS:
            sub, dash_c_list, _, git_dir_raw, work_tree_raw = found
            cur = None if seg["cd_unresolved"] else (seg["cd_dir"] if seg["cd_dir"] is not None else seg["base"])
            ok_dir = True
            if dash_c_list:
                cur, dyn = _resolve_parts(dash_c_list, cur, seg["local_vars"])
                ok_dir = not dyn
            if ok_dir and work_tree_raw is not None:
                cur, dyn = _resolve_parts([work_tree_raw], cur, seg["local_vars"])
                ok_dir = not dyn
            elif ok_dir and git_dir_raw is not None:
                gd, dyn = _resolve_parts([git_dir_raw], cur, seg["local_vars"])
                ok_dir = not dyn
                if ok_dir:
                    cur = _git_dir_to_repo(gd) or gd
            if ok_dir:
                repo_dir = cur
        elif seg["cd_unresolved"]:
            repo_dir = None
        elif seg["cd_dir"] is not None:
            repo_dir = _abs(seg["cd_dir"], base)
        elif workdir:
            repo_dir = os.path.abspath(os.path.expanduser(workdir))
        if repo_dir:
            top = _toplevel(repo_dir)
            if top and top not in seen:
                seen.add(top)
                repos.append(top)
    return repos


def _patch_paths(args: dict) -> list:
    paths = []
    single = args.get("path")
    if isinstance(single, str) and single.strip():
        paths.append(single.strip())
    for key in ("patch", "diff"):
        blob = args.get(key)
        if isinstance(blob, str) and blob:
            for m in _PATCH_FILE_RE.finditer(blob):
                p = (m.group(1) or m.group(2) or "").strip()
                if p and p != "/dev/null" and p not in paths:
                    paths.append(p)
    return paths


def _repo_for_path(path: str, args: dict):
    raw = os.path.expanduser(path.strip())
    if not os.path.isabs(raw):
        workdir = args.get("workdir")
        base = workdir if isinstance(workdir, str) and workdir.strip() else os.getcwd()
        raw = os.path.join(os.path.expanduser(base), raw)
    cur = os.path.abspath(raw)
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    while cur and not os.path.isdir(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return _toplevel(cur) if os.path.isdir(cur) else None


def _auto_snapshot(repo: str, session_id: str, tool_name: str, deadline=None, trigger: str = "") -> None:
    """Take a fresh snapshot before the first write; never blocks, never raises, never archives on timeout."""
    if _norm_repo(repo) in _fast_repos():
        return
    started = time.monotonic()
    if deadline is None:
        deadline = started + AUTO_SNAPSHOT_BUDGET
    try:
        status, state = _read_state(repo)
        remaining = deadline - time.monotonic()
        if status == "invalid":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
                "via": tool_name, "trigger": trigger, "exit": "invalid",
                "error": "state file invalid; left in place",
                "ms": int((time.monotonic() - started) * 1000),
            })
            return
        if remaining <= 0:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
                "via": tool_name, "trigger": trigger, "exit": "timeout",
                "error": "auto-snapshot budget exhausted before HEAD probe (%ss)" % AUTO_SNAPSHOT_BUDGET,
                "ms": int((time.monotonic() - started) * 1000),
            })
            return
        current = _current_head(repo, timeout=max(0.05, min(15, remaining)))
        if current is None:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
                "via": tool_name, "trigger": trigger, "exit": "timeout",
                "error": "cannot determine HEAD; live state left intact",
                "ms": int((time.monotonic() - started) * 1000),
            })
            return
        if status == "ok":
            head = state["head"].strip()
            if (current and head == current) or (not current and head == UNBORN):
                return
        archived = None
        if status == "ok" and os.path.isfile(_state_path(repo)):
            archived = _archive_state(repo)
        remaining = deadline - time.monotonic()
        code, note = "error", ""
        if remaining <= 0:
            code, note = "timeout", "auto-snapshot budget exhausted after %ss" % AUTO_SNAPSHOT_BUDGET
        else:
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", _harness_path(), "snapshot"], cwd=repo, capture_output=True,
                    text=True, timeout=remaining, env=_subprocess_env(),
                )
                code = proc.returncode
                if proc.returncode != 0:
                    note = (proc.stderr or proc.stdout or "").strip()[:300]
            except subprocess.TimeoutExpired:
                code = "timeout"
                note = "snapshot timed out after %ss" % AUTO_SNAPSHOT_BUDGET
            except Exception as exc:
                note = "%s: %s" % (type(exc).__name__, exc)
        record = {"ts": _now_iso(), "session_id": session_id, "repo": repo,
                  "result": "auto-snapshot", "via": tool_name, "trigger": trigger, "exit": code,
                  "archived": archived, "head": current,
                  "ms": int((time.monotonic() - started) * 1000)}
        if note:
            record["error"] = note
        _append_jsonl(_log_path(), record)
    except Exception as exc:
        logger.warning("sv-gate: auto-snapshot failed (%s: %s)", type(exc).__name__, exc)
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
            "via": tool_name, "trigger": trigger, "exit": "error",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "ms": int((time.monotonic() - started) * 1000),
        })


# ----------------------------------------------------------------------------- commit gate hook


def _gate_terminal(command: str, args: dict, session_id: str, via=None, calls=None):
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
    if calls is None:
        calls = _git_calls(command, base_dir=workdir)
    for idx, call in enumerate(calls):
        if call.get("unparsed_commit"):
            reason = _skip_reason(command)
            if reason == "":
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": command,
                    "result": "blocked", "reason": "empty skip marker", "via": via or "terminal",
                })
                return {"action": "block", "message": EMPTY_SKIP_MSG}
            if reason:
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": command,
                    "reason": reason, "result": "skip", "via": via or "terminal",
                })
                return None
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "unparsed wrapper or indirect commit", "via": via or "terminal",
            })
            return {"action": "block", "message": UNPARSED_COMMIT_MSG}
        if call["sub"] in BLOCKED_PLUMBING:
            reason = _skip_reason(command)
            if reason == "":
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": command,
                    "result": "blocked", "reason": "empty skip marker", "via": via or "terminal",
                })
                return {"action": "block", "message": EMPTY_SKIP_MSG}
            if reason:
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": command,
                    "reason": reason, "result": "skip", "via": via or "terminal",
                })
                return None
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "blocked plumbing: %s" % call["sub"], "via": via or "terminal",
            })
            return {"action": "block", "message": PLUMBING_MSG % call["sub"]}
        if call["sub"] not in GATED_SUBS:
            continue
        repo_dir, source = _resolve_dir(call, args)
        source = via or source
        prep_prefix = (CHAINED_PREP_NOTE + "\n\n") if call.get("saw_harness_prep") else ""
        if repo_dir is None:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "cannot resolve repo", "via": source,
            })
            return {"action": "block", "message": prep_prefix + UNRESOLVED_MSG}
        if call.get("unresolved_path") or call.get("saw_repo_create") or not os.path.isdir(repo_dir):
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "unresolved or uncreated repo path", "via": source,
            })
            return {"action": "block", "message": prep_prefix + (DYNAMIC_REPO_MSG % repo_dir)}
        repo = _toplevel(repo_dir)
        if repo is None:  # existing directory that is not a git repository: nothing to gate
            continue

        reason = _skip_reason(command)
        if reason == "":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "empty skip marker", "via": source,
            })
            return {"action": "block", "message": EMPTY_SKIP_MSG}
        if reason:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "reason": reason, "result": "skip", "via": source,
            })
            return None
        if call.get("saw_mutation"):
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "chained mutation before commit", "via": source,
            })
            return {"action": "block", "message": prep_prefix + CHAINED_MUTATION_MSG}
        if _norm_repo(repo) in _exempt_repos():
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "exempt", "via": source,
            })
            continue

        status, state = _read_state(repo)
        if _norm_repo(repo) in _fast_repos():
            if status == "invalid":
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                    "result": "blocked", "reason": "unreadable state file", "via": source,
                })
                return {"action": "block", "message": prep_prefix + _unreadable_msg(repo)}
            if not (status == "ok" and (state or {}).get("lock")):
                fast_head = _current_head(repo)
                if fast_head is None:
                    _append_jsonl(_log_path(), {
                        "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                        "result": "blocked", "reason": "cannot determine HEAD", "via": source,
                    })
                    return {"action": "block", "message": prep_prefix + (
                        "sv-gate: BLOCKED — cannot determine HEAD for %s (fail closed)." % repo)}
                tmp_fast = None
                t_fast = time.monotonic()
                try:
                    commit_set, tmp_fast = _commit_set_file(repo, calls, idx, args, current_head=fast_head)
                    cmd = [sys.executable, "-B", _harness_path(), "--repo", repo, "scan", "--json"]
                    if commit_set:
                        cmd.extend(["--commit-set", commit_set])
                    proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True,
                                          timeout=CHECK_TIMEOUT, env=_subprocess_env())
                    elapsed = time.monotonic() - t_fast
                except subprocess.TimeoutExpired:
                    _append_jsonl(_log_path(), {
                        "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                        "result": "blocked", "reason": "fast scan timeout", "via": source,
                    })
                    return {"action": "block", "message": prep_prefix + (
                        "sv-gate: BLOCKED — fast scan timed out after %ss in %s." % (CHECK_TIMEOUT, repo))}
                finally:
                    if tmp_fast:
                        shutil.rmtree(tmp_fast, ignore_errors=True)
                report = _json_report(proc.stdout)
                if proc.returncode == 0 and isinstance(report, dict) and report.get("verdict") == "pass":
                    _append_jsonl(_log_path(), {
                        "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                        "result": "fast-pass", "via": source, "ms": int(elapsed * 1000),
                    })
                    continue
                if isinstance(report, dict) and report.get("verdict") == "escalate":
                    targets = list(report.get("escalate_paths") or []) + list(report.get("template_touched") or [])
                    _append_jsonl(_log_path(), {
                        "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                        "result": "fast-escalated", "via": source, "ms": int(elapsed * 1000),
                        "paths": targets[:20],
                    })
                    return {"action": "block", "message": prep_prefix + (
                        "sv-gate: ESCALATED to Strict — high-risk path(s): %s\n"
                        "Next: run Strict gates (`run.py snapshot` -> write acceptance -> `run.py lock <files>` -> `run.py check`) "
                        "then commit in a separate call. Or add [sv-skip: <reason>]." % ", ".join(targets[:8])
                    )}
                lines = _fail_lines(report) if isinstance(report, dict) else _raw_lines(proc.stdout, proc.stderr)
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                    "result": "fast-blocked", "via": source, "exit": proc.returncode,
                    "ms": int(elapsed * 1000), "failed": lines[:20],
                })
                return {"action": "block", "message": prep_prefix + (
                    "sv-gate: fast scan BLOCKED in %s:\n%s\n"
                    "Fix the issue (no escape hatches or deleted tests) and retry, or add [sv-skip: <reason>]."
                    % (repo, "\n".join("  - " + ln for ln in lines[:10]))
                )}
        if status == "missing":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "no active snapshot", "via": source,
            })
            return {"action": "block", "message": prep_prefix + _no_snapshot_msg()}
        if status == "invalid":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "unreadable state file", "via": source,
            })
            return {"action": "block", "message": prep_prefix + _unreadable_msg(repo)}

        old_head = state["head"].strip()
        current_head = _current_head(repo)
        if current_head is None:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "cannot determine HEAD", "via": source,
            })
            return {"action": "block", "message": prep_prefix + (
                "sv-gate: BLOCKED — cannot determine HEAD for %s (fail closed; live state left intact)." % repo)}
        if current_head and current_head != old_head:
            archived = _archive_state(repo)
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "stale-archived", "via": source, "old_head": old_head,
                "current_head": current_head, "archived": archived,
            })
            return {"action": "block", "message": prep_prefix + _stale_msg(old_head)}

        tmp = None
        try:
            commit_set, tmp = _commit_set_file(repo, calls, idx, args, current_head=current_head)
            code, stdout, stderr, elapsed = _run_check(repo, _harness_path(), commit_set)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        report = _json_report(stdout) if code != "timeout" else None
        rebased_paths = []
        if isinstance(report, dict):
            pre_hist = ((report.get("checks") or {}).get("worktree") or {}).get("pre_history") or []
            rebased_paths = sorted({p for h in pre_hist if isinstance(h, dict)
                                    for p in (h.get("changed_paths") or [])})
        if code == 0:
            rec = {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "pass", "via": source, "ms": int(elapsed * 1000),
            }
            if rebased_paths:
                rec["rebased_paths"] = rebased_paths
            _append_jsonl(_log_path(), rec)
            continue

        lines = _fail_lines(report) if report else _raw_lines(stdout, stderr)
        message = prep_prefix + _block_message(repo, code, elapsed, lines)
        rec = {
            "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
            "result": "blocked", "via": source, "exit": code, "ms": int(elapsed * 1000),
            "failed": lines[:20],
        }
        if rebased_paths:
            rec["rebased_paths"] = rebased_paths
        _append_jsonl(_log_path(), rec)
        return {"action": "block", "message": message}
    return None


def _docstring_ids(tree) -> set:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                ids.add(id(body[0].value))
    return ids


_MOD_SPEC_RE = re.compile(r"%(?:\([^)]+\))?[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[diouxXeEfFgGcrsa]")
_FMT_SPEC_RE = re.compile(r"\{[^{}]*\}")
_CMD_HEAD_NAMES = {"git", "git.exe"} | _SHELL_NAMES
_NON_EXEC_FUNCS = {"print", "len", "repr", "str", "bytes", "ValueError", "RuntimeError", "KeyError", "TypeError"}
_NON_EXEC_MODS = {"re", "json", "logging", "logger", "log", "warnings"}
_NON_EXEC_STR_METHODS = {"startswith", "endswith", "find", "rfind", "index", "rindex", "count",
                         "replace", "split", "rsplit", "strip", "lstrip", "rstrip", "lower", "upper",
                         "match", "search", "findall", "sub"}


def _is_non_exec_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _NON_EXEC_FUNCS
    if isinstance(func, ast.Attribute):
        if isinstance(func.value, ast.Name) and func.value.id in _NON_EXEC_MODS:
            return True
        if func.attr in _NON_EXEC_STR_METHODS:
            return True
    return False


def _single_const_vars(tree) -> dict:
    """Map variable names assigned exactly once to a string literal (excluding reassigned/bound names)."""
    counts, values = {}, {}

    def bump(name):
        counts[name] = counts.get(name, 0) + 1

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    bump(t.id)
                    if (len(node.targets) == 1
                            and isinstance(node.value, ast.Constant)
                            and isinstance(node.value.value, str)):
                        values[t.id] = node.value.value
                else:
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name):
                            bump(sub.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bump(node.target.id)
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                values[node.target.id] = node.value.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            bump(node.target.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                bump(a.arg)
            if node.args.vararg:
                bump(node.args.vararg.arg)
            if node.args.kwarg:
                bump(node.args.kwarg.arg)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            for sub in ast.walk(node.target):
                if isinstance(sub, ast.Name):
                    bump(sub.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars:
                    for sub in ast.walk(item.optional_vars):
                        if isinstance(sub, ast.Name):
                            bump(sub.id)
    return {k: v for k, v in values.items() if counts.get(k) == 1}


def _eval_str_expr(node, const_vars: dict, skip: set):
    if id(node) in skip:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in const_vars:
        return const_vars[node.id]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                ev = _eval_str_expr(v.value, const_vars, skip)
                parts.append(ev if ev is not None else DYNAMIC_ARG)
            else:
                parts.append(DYNAMIC_ARG)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_str_expr(node.left, const_vars, skip)
        right = _eval_str_expr(node.right, const_vars, skip)
        if left is None and right is None:
            return None
        return (left if left is not None else DYNAMIC_ARG) + (right if right is not None else DYNAMIC_ARG)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        left = _eval_str_expr(node.left, const_vars, skip)
        if left is not None:
            return _MOD_SPEC_RE.sub(DYNAMIC_ARG, left)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"):
        base = _eval_str_expr(node.func.value, const_vars, skip)
        if base is not None:
            return _FMT_SPEC_RE.sub(DYNAMIC_ARG, base)
    return None


def _single_const_lists(tree, const_vars: dict, skip: set) -> dict:
    """Map variable names initialized once to a list/tuple and modified only via append/extend/+=."""
    init_counts, values, tainted = {}, {}, set()

    def bump(name):
        init_counts[name] = init_counts.get(name, 0) + 1

    def eval_list_elts(node):
        if isinstance(node, (ast.List, ast.Tuple)):
            parts = []
            for elt in node.elts:
                ev = _eval_str_expr(elt, const_vars, skip)
                parts.append(ev if ev is not None else DYNAMIC_ARG)
            return parts
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    bump(t.id)
                    if len(node.targets) == 1:
                        elts = eval_list_elts(node.value)
                        if elts is not None:
                            values[t.id] = elts
                        else:
                            tainted.add(t.id)
                else:
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name):
                            bump(sub.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bump(node.target.id)
            if node.value is not None:
                elts = eval_list_elts(node.value)
                if elts is not None:
                    values[node.target.id] = elts
                else:
                    tainted.add(node.target.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if not (isinstance(node.op, ast.Add) and eval_list_elts(node.value) is not None):
                tainted.add(node.target.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                bump(a.arg)
            if node.args.vararg:
                bump(node.args.vararg.arg)
            if node.args.kwarg:
                bump(node.args.kwarg.arg)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            for sub in ast.walk(node.target):
                if isinstance(sub, ast.Name):
                    bump(sub.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars:
                    for sub in ast.walk(item.optional_vars):
                        if isinstance(sub, ast.Name):
                            bump(sub.id)

    result = {k: list(v) for k, v in values.items() if init_counts.get(k) == 1 and k not in tainted}
    if not result:
        return result

    # Walk statements in source order to apply append / extend / += mutations.
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for stmt in body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
                    name = call.func.value.id
                    if name in result:
                        if call.func.attr == "append" and len(call.args) == 1 and not call.keywords:
                            ev = _eval_str_expr(call.args[0], const_vars, skip)
                            result[name].append(ev if ev is not None else DYNAMIC_ARG)
                        elif call.func.attr == "extend" and len(call.args) == 1 and not call.keywords:
                            elts = eval_list_elts(call.args[0])
                            if elts is not None:
                                result[name].extend(elts)
                            else:
                                result.pop(name, None)
            elif (isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name)
                  and isinstance(stmt.op, ast.Add) and stmt.target.id in result):
                elts = eval_list_elts(stmt.value)
                if elts is not None:
                    result[stmt.target.id].extend(elts)
                else:
                    result.pop(stmt.target.id, None)
    return result


def _eval_cmd_list(node, const_vars: dict, skip: set, const_lists: dict = None):
    if isinstance(node, ast.Name) and const_lists and node.id in const_lists:
        return list(const_lists[node.id])
    if isinstance(node, (ast.List, ast.Tuple)):
        parts = []
        for elt in node.elts:
            ev = _eval_str_expr(elt, const_vars, skip)
            parts.append(ev if ev is not None else DYNAMIC_ARG)
        return parts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_cmd_list(node.left, const_vars, skip, const_lists)
        right = _eval_cmd_list(node.right, const_vars, skip, const_lists)
        if left is not None and right is not None:
            return left + right
    return None


def _extract_call_cwd(call_node: ast.Call, const_vars: dict, skip: set):
    for kw in call_node.keywords:
        if kw.arg == "cwd":
            val = _eval_str_expr(kw.value, const_vars, skip)
            if val is not None and DYNAMIC_ARG not in val:
                return val
    return None


def _is_exec_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        mod, attr = func.value.id, func.attr
        if mod == "subprocess":
            return True
        if mod == "os" and (attr in ("system", "popen") or attr.startswith("exec")):
            return True
        if mod == "pty" and attr == "spawn":
            return True
    return False


def _is_pure_constant_node(node) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_is_pure_constant_node(e) for e in node.elts)
    return False


def _has_dynamic_exec_git_commit(code: str) -> bool:
    """Fallback: True if code has a non-constant exec call AND string literals contain both git and commit."""
    tree = ast.parse(code)
    skip = _docstring_ids(tree)
    has_dyn_exec = False
    has_git = False
    has_commit = False
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Call) and _is_exec_call(node):
            if any(not _is_pure_constant_node(a) for a in node.args):
                has_dyn_exec = True
            for kw in node.keywords:
                if kw.arg == "args" and not _is_pure_constant_node(kw.value):
                    has_dyn_exec = True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            if not has_git and _GIT_WORD_RE.search(s):
                has_git = True
            if not has_commit and _COMMIT_WORD_RE.search(s):
                has_commit = True
    return has_dyn_exec and has_git and has_commit


def _literal_commands(code: str) -> list:
    """Return ``[(cmd_str, cwd_or_none), ...]`` for command-like expressions inside executable AST contexts."""
    tree = ast.parse(code)
    skip = _docstring_ids(tree)
    const_vars = _single_const_vars(tree)
    const_lists = _single_const_lists(tree, const_vars, skip)
    out = []

    def visit(node, in_exec_call=False, call_cwd=None):
        if id(node) in skip:
            return
        if isinstance(node, (ast.Compare, ast.Subscript, ast.Assert, ast.Raise)):
            return
        if isinstance(node, ast.Call):
            if _is_non_exec_call(node):
                return
            cwd = _extract_call_cwd(node, const_vars, skip)
            for arg in node.args:
                visit(arg, in_exec_call=True, call_cwd=cwd)
            for kw in node.keywords:
                if kw.arg != "cwd":
                    visit(kw.value, in_exec_call=True, call_cwd=cwd)
            return
        if isinstance(node, ast.Name) and in_exec_call and node.id in const_lists:
            parts = const_lists[node.id]
            if parts and any(p != DYNAMIC_ARG and os.path.basename(p).lower() in _CMD_HEAD_NAMES for p in parts):
                out.append((" ".join(shlex.quote(p) for p in parts), call_cwd))
                return
        if isinstance(node, (ast.List, ast.Tuple)):
            parts = _eval_cmd_list(node, const_vars, skip, const_lists)
            if parts and any(p != DYNAMIC_ARG and os.path.basename(p).lower() in _CMD_HEAD_NAMES for p in parts):
                out.append((" ".join(shlex.quote(p) for p in parts), call_cwd))
                return
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = _eval_cmd_list(node, const_vars, skip, const_lists)
            if parts and any(p != DYNAMIC_ARG and os.path.basename(p).lower() in _CMD_HEAD_NAMES for p in parts):
                out.append((" ".join(shlex.quote(p) for p in parts), call_cwd))
                return
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            if in_exec_call:
                text = _eval_str_expr(node, const_vars, skip)
                if text is not None:
                    out.append((text, call_cwd))
                    return
        if isinstance(node, ast.Dict):
            return
        if isinstance(node, ast.Assign):
            # Inspect direct string/list RHS so `cmd = "git commit -m x"; terminal(cmd)` is caught,
            # while data dicts like `row = {"command": "git commit -m x"}` are ignored.
            visit(node.value, in_exec_call=not isinstance(node.value, ast.Dict), call_cwd=call_cwd)
            return
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            visit(node.value, in_exec_call=not isinstance(node.value, ast.Dict), call_cwd=call_cwd)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_exec_call=in_exec_call, call_cwd=call_cwd)

    visit(tree, in_exec_call=False, call_cwd=None)
    return out


_PY_STATE_TARGET_RE = re.compile(r"(?:sv-state\.json|sv-lock-history)")
_PY_WRITE_OPS_RE = re.compile(
    r"(?:os\.(?:remove|unlink|replace|rename)|shutil\.rmtree|\.unlink\s*\(|\.write_(?:text|bytes)\s*\("
    r"|open\s*\([^)]*,\s*['\"][^'\"]*[wax+])")


def _is_py_agents_dir_literal(val: str) -> bool:
    """Return True if *val* normalizes to a ``.agents`` or ``.agents/scratch`` directory path."""
    s = val.strip().replace("\\", "/")
    if not s:
        return False
    while s.endswith("/") and s != "/":
        s = s[:-1]
    parts = [p for p in s.split("/") if p and p != "."]
    if not parts:
        return False
    if parts[-1].lower() == ".agents":
        return True
    if len(parts) >= 2 and parts[-2].lower() == ".agents" and parts[-1].lower() == "scratch":
        return True
    return False


def _python_code_tampers_state(code: str):
    """Best-effort check returning ``(True, literal_paths)`` if *code* writes/deletes sv-state or lock-history."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        if _PY_STATE_TARGET_RE.search(code) and _PY_WRITE_OPS_RE.search(code):
            return True, []
        return False, []
    skip = _docstring_ids(tree)
    literals = []
    dir_literals = []
    has_target = False
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _PY_STATE_TARGET_RE.search(node.value):
                has_target = True
                literals.append(node.value)
            elif _is_py_agents_dir_literal(node.value):
                dir_literals.append(node.value)
    if not has_target and not dir_literals:
        return False, []
    has_write = False
    has_dir_remove = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            mode_node = node.args[1] if len(node.args) >= 2 else None
            if mode_node is None:
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode_node = kw.value
                        break
            if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
                if any(ch in mode_node.value for ch in ("w", "a", "x", "+")):
                    has_write = True
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            if attr == "rmdir":
                has_write = True
                has_dir_remove = True
            elif attr == "unlink" or attr.startswith("write_"):
                has_write = True
            elif isinstance(func.value, ast.Name):
                if func.value.id == "os" and attr in ("remove", "unlink", "replace", "rename"):
                    has_write = True
                elif func.value.id == "shutil" and attr == "rmtree":
                    has_write = True
                    has_dir_remove = True
    if has_target and has_write:
        return True, literals
    if dir_literals and has_dir_remove:
        return True, dir_literals
    return False, []


def _gate_execute_code_regex(code: str, session_id: str):
    """Fallback when the code is not parseable Python: the old text match, blanket refusal."""
    match = _EXEC_CODE_GIT_COMMIT_RE.search(code)
    if match is None:
        return None
    reason = _skip_reason(code)
    if reason == "":
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "command": code[:400],
            "result": "blocked", "reason": "empty skip marker", "via": "execute_code",
        })
        return {"action": "block", "message": EMPTY_SKIP_MSG}
    if reason:
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "command": code[:400],
            "reason": reason, "result": "skip", "via": "execute_code",
        })
        return None
    _append_jsonl(_log_path(), {
        "ts": _now_iso(), "session_id": session_id, "command": code[:400],
        "result": "blocked", "reason": "git commit inside execute_code", "via": "execute_code",
    })
    return {"action": "block", "message": EXEC_CODE_MSG}


def _check_python_state_tamper(code: str, base_dir: str, session_id: str, via: str):
    is_tamper, lits = _python_code_tampers_state(code)
    if not is_tamper:
        return None
    candidates = []
    for lit in lits:
        if os.path.isabs(lit):
            candidates.append(lit)
        elif base_dir:
            candidates.append(os.path.join(base_dir, lit))
    if base_dir:
        candidates.append(base_dir)
    seen = set()
    for cand in candidates:
        repo = _repo_for_path(cand, {"workdir": base_dir} if base_dir else {})
        if not repo or repo in seen:
            continue
        seen.add(repo)
        if _repo_has_live_state(repo):
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": code[:400],
                "result": "blocked", "reason": "direct state tamper (python)", "via": via,
            })
            return {"action": "block", "message": STATE_TAMPER_MSG % os.path.join(repo, STATE_REL)}
    return None


def _gate_execute_code(code: str, session_id: str, args=None):
    """Parse Python string/list expressions, then run the real gate only for real commits."""
    args = args if isinstance(args, dict) else {}
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else os.getcwd()
    tamper = _check_python_state_tamper(code, workdir, session_id, via="execute_code")
    if tamper is not None:
        return tamper
    try:
        literals = _literal_commands(code)
    except (SyntaxError, ValueError):
        return _gate_execute_code_regex(code, session_id)
    commands = []
    for literal, cwd in literals:
        if any(call["sub"] in GATED_SUBS or call["sub"] in BLOCKED_PLUMBING or call.get("unparsed_commit")
               for call in _git_calls(literal, base_dir=cwd)):
            commands.append((literal, cwd))
    if not commands:
        if _has_dynamic_exec_git_commit(code):
            reason = _skip_reason(code)
            if reason == "":
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": code[:400],
                    "result": "blocked", "reason": "empty skip marker", "via": "execute_code",
                })
                return {"action": "block", "message": EMPTY_SKIP_MSG}
            if reason:
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "command": code[:400],
                    "reason": reason, "result": "skip", "via": "execute_code",
                })
                return None
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": code[:400],
                "result": "blocked", "reason": "dynamic exec with git+commit in execute_code", "via": "execute_code",
            })
            return {"action": "block", "message": EXEC_CODE_MSG}
        return None
    reason = _skip_reason(code)
    if reason == "":
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "command": code[:400],
            "result": "blocked", "reason": "empty skip marker", "via": "execute_code",
        })
        return {"action": "block", "message": EMPTY_SKIP_MSG}
    if reason:
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "command": code[:400],
            "reason": reason, "result": "skip", "via": "execute_code",
        })
        return None
    for command, cwd in commands:
        call_args = dict(args, workdir=cwd) if cwd else args
        result = _gate_terminal(command, call_args, session_id, via="execute_code")
        if result is not None:
            return result
    return None


_STATE_PARENT_KEYWORDS = ("sv-state", "sv-lock-history", ".agents")
_DESTRUCTIVE_WRITE_CMDS = {"rm", "rmdir", "mv", "truncate"}
_PYTHON_BIN_RE = re.compile(r"^python3?(?:\.\d+)?(?:\.exe)?$", re.I)


def _repo_has_live_state(repo: str) -> bool:
    status, state = _read_state(repo)
    if status != "ok":
        return False
    old_head = state["head"].strip()
    cur_head = _current_head(repo)
    return cur_head is None or (cur_head and cur_head == old_head) or (not cur_head and old_head == UNBORN)


def _is_protected_path(target_path: str, repo: str, destructive: bool = False) -> bool:
    repo_r = os.path.normcase(os.path.realpath(repo))
    t_r = os.path.normcase(os.path.realpath(target_path))
    sv_agents = os.path.normcase(os.path.realpath(os.path.join(repo, ".agents")))
    sv_scratch = os.path.normcase(os.path.realpath(os.path.join(repo, ".agents", "scratch")))
    sv_state = os.path.normcase(os.path.realpath(os.path.join(repo, STATE_REL)))
    sv_history = os.path.normcase(os.path.realpath(os.path.join(repo, ".agents", "scratch", "sv-lock-history")))
    if t_r == sv_state:
        return True
    if t_r == sv_history or t_r.startswith(sv_history + os.sep):
        return True
    if t_r == sv_scratch or t_r == sv_agents:
        return True
    if destructive and (t_r == repo_r or repo_r.startswith(t_r + os.sep)):
        return True
    return False


def _extract_redirect_targets(segment: str) -> list:
    targets = []
    pairs = _tokenize_with_quotes(segment)
    i, n = 0, len(pairs)
    while i < n:
        tok, quoted = pairs[i]
        if not quoted:
            if tok in (">", ">>", "&>", "&>>", "1>", "1>>", "2>", "2>>", "<>"):
                if i + 1 < n:
                    targets.append(pairs[i + 1][0])
                i += 2
                continue
            m = re.match(r"^(?:\d*|&)>>?(.+)$", tok)
            if m and not m.group(1).startswith("&"):
                targets.append(m.group(1))
        i += 1
    return targets


def _is_blocked_git_clean(argv: list) -> bool:
    has_x = False
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            break
        if tok in ("-n", "--dry-run"):
            return False
        if tok == "-e":
            if i + 1 < len(argv):
                pat = argv[i + 1].strip().rstrip("/\\")
                if pat in (".agents", ".agents/scratch"):
                    return False
                i += 2
                continue
        if tok.startswith("-e") and len(tok) > 2:
            pat = tok[2:].strip().rstrip("/\\")
            if pat in (".agents", ".agents/scratch"):
                return False
            i += 1
            continue
        if tok.startswith("--exclude="):
            pat = tok.split("=", 1)[1].strip().rstrip("/\\")
            if pat in (".agents", ".agents/scratch"):
                return False
            i += 1
            continue
        if tok.startswith("-") and not tok.startswith("--"):
            flags = tok[1:]
            if "n" in flags:
                return False
            if "x" in flags or "X" in flags:
                has_x = True
            if "e" in flags:
                idx_e = flags.index("e")
                pat = flags[idx_e + 1:].strip().rstrip("/\\")
                if not pat and i + 1 < len(argv):
                    pat = argv[i + 1].strip().rstrip("/\\")
                    i += 1
                if pat in (".agents", ".agents/scratch"):
                    return False
        i += 1
    return has_x


def _python_c_code(toks: list):
    if not toks:
        return None
    if not _PYTHON_BIN_RE.match(os.path.basename(toks[0])):
        return None
    i = 1
    while i < len(toks):
        tok = toks[i]
        if tok == "-c":
            return toks[i + 1] if i + 1 < len(toks) else None
        if tok.startswith("-c") and len(tok) > 2:
            return tok[2:]
        if tok == "--" or not tok.startswith("-"):
            return None
        if tok in ("-W", "-X"):
            i += 2
            continue
        i += 1
    return None


def _check_state_tamper(command: str, args: dict, session_id: str):
    """Block direct rm/mv/overwrite, git clean -x/-X, or python -c writes of live state or parent dirs."""
    if not _STATE_TAMPER_RE.search(command):
        return None
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
    for seg in _walk_shell(command, base_dir=workdir):
        toks = seg["toks"]
        lv = seg["local_vars"]
        if _is_harness_snapshot_cmd(toks, lv):
            continue
        base_dir = seg["cd_dir"] if (not seg["cd_unresolved"] and seg["cd_dir"] is not None) else (workdir or os.getcwd())

        # B4: git clean -x / -X while live state exists (unless -n/--dry-run or -e .agents).
        found = _git_invocation(toks, seg["inline_env"])
        if found and found[0] == "clean":
            if _is_blocked_git_clean(found[2]):
                cur = None if seg["cd_unresolved"] else (seg["cd_dir"] if seg["cd_dir"] is not None else seg["base"])
                dash_c_list = found[1]
                if dash_c_list:
                    cur, dyn = _resolve_parts(dash_c_list, cur, lv)
                    if dyn:
                        cur = None
                if cur:
                    repo = _toplevel(cur)
                    if repo and _repo_has_live_state(repo):
                        _append_jsonl(_log_path(), {
                            "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                            "result": "blocked", "reason": "git clean -x/-X on live state", "via": "terminal",
                        })
                        return {"action": "block", "message": STATE_TAMPER_MSG % os.path.join(repo, STATE_REL)}
            continue

        # B5: python[3] -c writing/deleting sv-state.json or sv-lock-history (best effort).
        py_code = _python_c_code(toks)
        if py_code is not None:
            tamper = _check_python_state_tamper(py_code, base_dir, session_id, via="terminal")
            if tamper is not None:
                return tamper
            continue

        if not _is_write_segment(toks, seg["unquoted"]):
            continue
        # Do not treat non-clean git subcommands (e.g. git rm foo.py) as shell rm path wipes.
        if found:
            continue

        if seg["cd_unresolved"] and any(k in seg["raw"] for k in _STATE_PARENT_KEYWORDS):
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "unresolved cd with state path", "via": "terminal",
            })
            return {"action": "block", "message": STATE_TAMPER_MSG % STATE_REL}

        cmd_base = os.path.basename(toks[0]).lower() if toks else ""
        destructive = cmd_base in _DESTRUCTIVE_WRITE_CMDS
        targets = _extract_redirect_targets(seg["raw"])
        for tok in toks[1:]:
            if tok == "--":
                continue
            if tok.startswith("-") and tok != "-":
                continue
            targets.append(tok)
        if not targets:
            continue

        repo = _toplevel(base_dir)
        for t in targets:
            exp, _ = _expand_path(t, lv)
            if not exp:
                continue
            abs_t = exp if os.path.isabs(exp) else os.path.join(base_dir, exp)
            t_repo = repo or _repo_for_path(abs_t, {"workdir": base_dir})
            if not t_repo:
                continue
            if _is_protected_path(abs_t, t_repo, destructive=destructive) and _repo_has_live_state(t_repo):
                _append_jsonl(_log_path(), {
                    "ts": _now_iso(), "session_id": session_id, "repo": t_repo, "command": command,
                    "result": "blocked", "reason": "direct state tamper", "via": "terminal",
                })
                return {"action": "block", "message": STATE_TAMPER_MSG % os.path.join(t_repo, STATE_REL)}
    return None


def _gate(tool_name: str, args, session_id: str):
    if not isinstance(args, dict):
        return None
    if tool_name == "execute_code":
        code = args.get("code")
        return _gate_execute_code(code, session_id, args) if isinstance(code, str) else None
    if tool_name in _WRITE_TOOLS:
        paths = _patch_paths(args) if tool_name == "patch" else (
            [args["path"].strip()] if isinstance(args.get("path"), str) and args["path"].strip() else [])
        if paths:
            raw_workdir = args.get("workdir")
            base = os.path.expanduser(raw_workdir.strip()) if isinstance(raw_workdir, str) and raw_workdir.strip() else os.getcwd()
            # B1: block direct write_file/patch to live state, lock history, or parent dirs BEFORE auto-snapshot.
            for p in paths:
                repo = _repo_for_path(p, args)
                if not repo:
                    continue
                exp = os.path.expanduser(p.strip())
                abs_p = exp if os.path.isabs(exp) else os.path.join(base, exp)
                if _is_protected_path(abs_p, repo, destructive=False) and _repo_has_live_state(repo):
                    _append_jsonl(_log_path(), {
                        "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": p,
                        "result": "blocked", "reason": "direct state tamper", "via": tool_name,
                    })
                    return {"action": "block", "message": STATE_TAMPER_MSG % os.path.join(repo, STATE_REL)}
            started = time.monotonic()
            deadline = started + AUTO_SNAPSHOT_BUDGET
            seen = set()
            for p in paths:
                repo = _repo_for_path(p, args)
                if repo and repo not in seen:
                    seen.add(repo)
                    _auto_snapshot(repo, session_id, tool_name, deadline=deadline, trigger=p)
        return None
    if tool_name != "terminal":
        return None
    command = args.get("command")
    if not isinstance(command, str):
        return None
    tamper = _check_state_tamper(command, args, session_id)
    if tamper is not None:
        return tamper
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
    cmd_low = command.lower()
    calls = _git_calls(command, base_dir=workdir) if any(k in cmd_low for k in ("git", "commit", "eval")) else []
    if any(call["sub"] in GATED_SUBS or call["sub"] in BLOCKED_PLUMBING or call.get("unparsed_commit")
           for call in calls):
        return _gate_terminal(command, args, session_id, calls=calls)
    if _is_write_command(command):
        started = time.monotonic()
        deadline = started + AUTO_SNAPSHOT_BUDGET
        for repo in _write_repos(command, args):
            _auto_snapshot(repo, session_id, tool_name, deadline=deadline, trigger=command)
    return None


def _fail_closed(exc: Exception, tool_name: str, args, session_id: str) -> dict:
    _append_jsonl(_log_path(), {
        "ts": _now_iso(), "session_id": session_id,
        "command": (args or {}).get("command") if isinstance(args, dict) else "",
        "result": "error", "error": "%s: %s" % (type(exc).__name__, exc),
    })
    logger.warning("sv-gate: internal error, blocking (fail closed)", exc_info=True)
    return {
        "action": "block",
        "message": "sv-gate: internal error, blocked to fail closed — %s: %s" % (type(exc).__name__, exc),
    }


def on_pre_tool_call(tool_name: str = "", args=None, session_id: str = "", **_kwargs):
    """Block a `git commit` that has no live, passing scientific-verification snapshot."""
    try:
        return _gate(tool_name, args, session_id or "")
    except Exception as exc:  # noqa: BLE001 - the hook must never raise into the agent loop
        return _fail_closed(exc, tool_name, args, session_id or "")


# ----------------------------------------------------------------------------- registration


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    logger.info("sv-gate: hooks registered (pre_tool_call)")
