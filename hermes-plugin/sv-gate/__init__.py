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

_HOME = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
DEFAULT_HARNESS = os.path.join(_HOME, "skills", "productivity", "scientific-verification", "harness", "run.py")
DEFAULT_LOG = os.path.join(_HOME, "logs", "sv-gate.jsonl")
DEFAULT_CONFIG = os.path.join(_HOME, "sv-gate.json")

UNRESOLVED_MSG = "sv-gate: cannot tell which repo; re-run with workdir=<repo> or git -C <repo>"
EMPTY_SKIP_MSG = ("sv-gate: BLOCKED — [sv-skip: ] needs a reason; use [sv-skip: <why this commit "
                  "skips the scientific-verification gate>].")
NEXT_STEPS = ("Next: python3 %s snapshot → write acceptance → python3 %s lock <files> "
              "(or lock --tier3 for pure Tier 3) → python3 %s check → then run git commit in a separate "
              "terminal call. Or add [sv-skip: <reason>] to the command.")
DYNAMIC_REPO_MSG = ("sv-gate: BLOCKED — cannot verify a dynamic, missing, or not-yet-created repo path (%s); "
                    "create/resolve the repo first and run git commit in a separate terminal call with explicit "
                    "workdir=<repo> or git -C <repo>.")
CHAINED_PREP_NOTE = ("sv-gate: note — sv-gate checks state BEFORE this shell line executes, so `snapshot`/`lock` "
                     "chained with `&& git commit` have not run yet.")
EXEC_CODE_MSG = "sv-gate: run git commit through the terminal tool so it can be verified."

# Only commits carry new code; push ships what the commit gate already approved.
GATED_SUBS = ("commit",)

STATE_REL = os.path.join(".agents", "scratch", "sv-state.json")

# Must stay below Hermes' plugins.hook_callback_timeout (default 30 s) so the hook's
# "blocked on timeout" verdict never races our own timeout message.
CHECK_TIMEOUT = 25
AUTO_SNAPSHOT_BUDGET = CHECK_TIMEOUT
UNBORN = "UNBORN"
DYNAMIC_ARG = "__SV_DYNAMIC_ARG__"
_SAFE_ENV_VARS = ("HOME", "HERMES_HOME", "TMPDIR", "USER")

# ----------------------------------------------------------------------------- env / paths


def _harness_path() -> str:
    return os.environ.get("SV_GATE_HARNESS") or DEFAULT_HARNESS


def _log_path() -> str:
    return os.environ.get("SV_GATE_LOG") or DEFAULT_LOG


def _config_path() -> str:
    return os.environ.get("SV_GATE_CONFIG") or DEFAULT_CONFIG


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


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
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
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
_PREFIX_WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "builtin"}
_SHELL_NAMES = {"sh", "bash", "zsh", "dash"}
_SKIP_RE = re.compile(r"\[sv-skip:([^\]]*)\]")
_EXEC_CODE_GIT_COMMIT_RE = re.compile(r"\bgit\b[^\n]*\bcommit\b")
_VAR_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_DYNAMIC_CHARS_RE = re.compile(r"[`$*?]")


def _extract_paren_sub(command: str, i: int):
    """Given ``command[i:i+2] == '$('``, return ``(inner, next_idx)`` handling quotes and nesting."""
    depth = 1
    j = i + 2
    n = len(command)
    quote = None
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
    """Quote- and subshell-aware splitter returning ``('enter',)|('exit',)|('seg', raw, unquoted)`` items."""
    if _depth > 8:
        return []
    items = []
    raw_buf, unq_buf = [], []
    nested = []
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
        if ch == "\n" or ch == ";":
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


def _tokens(segment: str) -> list:
    seg = segment.strip().lstrip("{").rstrip("}").strip()
    try:
        toks = shlex.split(seg, posix=True, comments=False)
    except ValueError:
        toks = seg.split()
    # drop `sudo` / `env FOO=1` style prefixes so `env git commit` is still seen
    while toks:
        if toks[0] in _PREFIX_WRAPPERS:
            toks = toks[1:]
            continue
        if _VAR_ASSIGN_RE.match(toks[0]):
            toks = toks[1:]
            continue
        break
    return toks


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


def _git_sub_args(tokens: list):
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _VALUE_GIT_OPTS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tokens[i], tokens[i + 1:]
    return None, []


def _git_invocation(tokens: list):
    """``(subcommand, dash_c_dirs, argv)`` when *tokens* starts a git command, else None.

    ``git log --grep commit`` → ``("log", [], ["--grep", "commit"])``: the subcommand walk is what keeps a
    grep pattern from being mistaken for a commit. Multiple ``-C`` directories are returned in order.
    """
    if not tokens:
        return None
    if os.path.basename(tokens[0]) not in ("git", "git.exe"):
        return None
    sub, argv = _git_sub_args(tokens)
    if sub is None:
        return None
    dash_c = []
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
        if tok in _VALUE_GIT_OPTS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok == sub:
            break
        i += 1
    return sub, dash_c, argv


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


def _is_harness_prep(tokens: list) -> bool:
    if not tokens:
        return False
    for idx, tok in enumerate(tokens):
        base = os.path.basename(tok)
        if base == "run.py" or base.endswith("/harness/run.py"):
            rest = tokens[idx + 1:]
            if "snapshot" in rest or "lock" in rest:
                return True
    return False


def _git_calls(command: str, base_dir: str = None) -> list:
    """Every git invocation in *command* with scope-accurate ``cd``, ``-C``, and var tracking."""
    base = os.path.abspath(os.path.expanduser(base_dir)) if base_dir else os.getcwd()
    calls = []
    scope_stack = []
    cd_dir, prev_cd, dir_stack, cd_unresolved = None, None, [], False
    local_vars = {}
    saw_repo_create = False
    saw_harness_prep = False

    def walk(items):
        nonlocal cd_dir, prev_cd, dir_stack, cd_unresolved, local_vars, saw_repo_create, saw_harness_prep
        for item in items:
            kind = item[0]
            if kind == "enter":
                scope_stack.append((cd_dir, prev_cd, list(dir_stack), cd_unresolved, dict(local_vars)))
                continue
            if kind == "exit":
                if scope_stack:
                    cd_dir, prev_cd, dir_stack, cd_unresolved, local_vars = scope_stack.pop()
                continue
            raw = item[1]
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
            toks = _tokens(raw)
            if not toks:
                continue
            inner = _shell_c_command(toks)
            if inner is not None:
                walk([("enter",)] + _scan_shell(inner) + [("exit",)])
                continue
            if toks[0] in ("cd", "pushd"):
                args = _strip_cd_flags(toks[1:])
                target = args[0] if args else "~"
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
            if _is_harness_prep(toks):
                saw_harness_prep = True
            found = _git_invocation(toks)
            if found:
                sub, dash_c_list, argv = found
                if sub in ("init", "clone"):
                    saw_repo_create = True
                dash_c_resolved, dash_c_dyn = None, False
                if dash_c_list:
                    cur = None if cd_unresolved else (cd_dir if cd_dir is not None else base)
                    for part in dash_c_list:
                        if part == "":
                            dash_c_dyn = True
                            dash_c_resolved = part
                            break
                        exp, dyn = _expand_path(part, local_vars)
                        if dyn:
                            dash_c_dyn = True
                            dash_c_resolved = part
                            break
                        if os.path.isabs(exp):
                            cur = os.path.normpath(exp)
                        elif cur is None:
                            dash_c_dyn = True
                            dash_c_resolved = part
                            break
                        else:
                            cur = os.path.normpath(os.path.join(cur, exp))
                    if not dash_c_dyn:
                        dash_c_resolved = cur
                unresolved = dash_c_dyn if dash_c_list else cd_unresolved
                calls.append({
                    "sub": sub,
                    "dash_c": dash_c_resolved if dash_c_list else None,
                    "cd": cd_dir,
                    "segment": raw,
                    "argv": list(argv or []),
                    "unresolved_path": unresolved,
                    "saw_repo_create": saw_repo_create,
                    "saw_harness_prep": saw_harness_prep,
                })

    walk(_scan_shell(command))
    return calls


def _abs(path: str, base: str) -> str:
    return os.path.abspath(os.path.join(base, os.path.expanduser(path)))


def _resolve_dir(call: dict, args: dict):
    """Repo directory in brief order: ``git -C``, last ``cd``, then ``args["workdir"]``."""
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
    """``git rev-parse --show-toplevel`` from *repo_dir*, or None when it is not a git repo."""
    if not os.path.isdir(repo_dir):
        return None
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
    out = set()
    for item in repos:
        if isinstance(item, str) and item.strip():
            out.add(os.path.realpath(os.path.abspath(os.path.expanduser(item.strip()))))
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


def _current_head(repo: str, timeout: float = 15) -> str:
    try:
        proc = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=timeout, env=_subprocess_env())
    except Exception:  # noqa: BLE001 - an unreadable HEAD only means "cannot compare"
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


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
                      "fixup", "squash", "cleanup", "trailer"}
_COMMIT_FLAG_LONG = {"all", "include", "only", "amend", "quiet", "verbose", "no-verify", "signoff",
                     "no-signoff", "allow-empty", "allow-empty-message", "no-edit", "edit", "gpg-sign",
                     "no-gpg-sign", "reset-author", "no-post-rewrite", "dry-run", "short", "branch",
                     "porcelain", "long", "status", "no-status", "no-renames", "wait", "no-wait",
                     "pathspec-file-nul"}
_COMMIT_BAD_LONG = {"pathspec-from-file"}
_COMMIT_VALUE_SHORT = set("mFCct")
_COMMIT_FLAG_SHORT = set("aioqvens")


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
            if name in _COMMIT_VALUE_LONG:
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


def _changed_in_index(repo: str, env: dict, pathspecs=None) -> list:
    head = _current_head(repo)
    args = ["diff", "--cached", "--name-only", "-z", "HEAD"] if head else ["ls-files", "-z"]
    if pathspecs:
        args += ["--", *pathspecs]
    proc = subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True,
                          text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "cannot list simulated index changes")
    return sorted(p for p in proc.stdout.split("\0") if p)


def _commit_set_file(repo: str, calls: list, idx: int, args: dict):
    tmp = tempfile.mkdtemp(prefix="sv-gate-commitset-")
    try:
        real_index = _git_path(repo, "index")
        index_file = os.path.join(tmp, "index")
        if os.path.isfile(real_index):
            shutil.copyfile(real_index, index_file)
        obj_dir = os.path.join(tmp, "objects")
        os.makedirs(obj_dir, exist_ok=True)
        env = _sim_env(repo, index_file, obj_dir)
        opts = _parse_commit_args(calls[idx].get("argv") or [])
        ok = True
        for prev in calls[:idx]:
            if prev.get("sub") != "add":
                continue
            argv = prev.get("argv") or []
            if _interactive_add(argv):
                ok = False
                break
            cwd, _ = _resolve_dir(prev, args)
            if not _sim_add(repo, cwd or repo, ["add", *argv], env):
                ok = False
                break
        all_sentinel = bool(opts["bad"] or not ok)
        if not all_sentinel:
            if opts["all"]:
                ok = _sim_add(repo, repo, ["add", "-u"], env)
                if not ok:
                    all_sentinel = True
            if opts["pathspecs"]:
                if not _sim_add(repo, repo, ["add", "-A", "--", *opts["pathspecs"]], env):
                    all_sentinel = True
        if all_sentinel:
            _sim_add(repo, repo, ["add", "-u"], env)
            paths = _changed_in_index(repo, env)
        elif opts["pathspecs"] and not opts["include"]:
            paths = _changed_in_index(repo, env, opts["pathspecs"])
        else:
            paths = _changed_in_index(repo, env)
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
        hits = check.get("hits") if isinstance(check.get("hits"), list) else []
        if not reason and hits:
            reason = "%d hit(s): %s" % (len(hits), ", ".join(
                "%s:%s" % (hit.get("path"), hit.get("line")) for hit in hits[:5] if isinstance(hit, dict)))
            hint = next((hit.get("hint") for hit in hits
                         if isinstance(hit, dict) and hit.get("hint")), None)
            if hint:
                reason += " — hint: %s" % hint
        violations = check.get("violations") if isinstance(check.get("violations"), list) else []
        if not reason and violations:
            reason = "%d late path(s): %s" % (len(violations), ", ".join(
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
    if base in ("git", "git.exe"):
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
            toks = _tokens(raw)
            if not toks:
                continue
            inner = _shell_c_command(toks)
            if inner is not None:
                walk([("enter",)] + _scan_shell(inner) + [("exit",)])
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
            if not _is_write_segment(toks, unquoted):
                continue
            found = _git_invocation(toks)
            repo_dir = None
            if found and found[0] in _GIT_WRITE_SUBS and found[1]:
                cur = None if cd_unresolved else (cd_dir if cd_dir is not None else base)
                ok_dir = True
                for part in found[1]:
                    exp, dyn = _expand_path(part, local_vars)
                    if not part or dyn:
                        ok_dir = False
                        break
                    if os.path.isabs(exp):
                        cur = os.path.normpath(exp)
                    elif cur is None:
                        ok_dir = False
                        break
                    else:
                        cur = os.path.normpath(os.path.join(cur, exp))
                if ok_dir:
                    repo_dir = cur
            elif cd_unresolved:
                repo_dir = None
            elif cd_dir is not None:
                repo_dir = _abs(cd_dir, base)
            elif workdir:
                repo_dir = os.path.abspath(os.path.expanduser(workdir))
            if repo_dir:
                top = _toplevel(repo_dir)
                if top and top not in seen:
                    seen.add(top)
                    repos.append(top)

    walk(_scan_shell(command))
    return repos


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


def _auto_snapshot(repo: str, session_id: str, tool_name: str, deadline=None) -> None:
    """Take a fresh snapshot before the first write; never blocks and never raises."""
    started = time.monotonic()
    if deadline is None:
        deadline = started + AUTO_SNAPSHOT_BUDGET
    try:
        status, state = _read_state(repo)
        remaining = deadline - time.monotonic()
        current = _current_head(repo, timeout=max(0.05, min(15, remaining))) if remaining > 0 else ""
        if status == "ok":
            head = state["head"].strip()
            if (current and head == current) or (not current and head == UNBORN):
                return
        if status == "invalid":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
                "via": tool_name, "exit": "invalid", "error": "state file invalid; left in place",
                "ms": int((time.monotonic() - started) * 1000),
            })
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
                  "result": "auto-snapshot", "via": tool_name, "exit": code,
                  "archived": archived, "head": current,
                  "ms": int((time.monotonic() - started) * 1000)}
        if note:
            record["error"] = note
        _append_jsonl(_log_path(), record)
    except Exception as exc:
        logger.warning("sv-gate: auto-snapshot failed (%s: %s)", type(exc).__name__, exc)
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "repo": repo, "result": "auto-snapshot",
            "via": tool_name, "exit": "error", "error": "%s: %s" % (type(exc).__name__, exc),
            "ms": int((time.monotonic() - started) * 1000),
        })


# ----------------------------------------------------------------------------- commit gate hook


def _gate_terminal(command: str, args: dict, session_id: str, via=None):
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
    calls = _git_calls(command, base_dir=workdir)
    for idx, call in enumerate(calls):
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
        if repo in _exempt_repos():
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "exempt", "via": source,
            })
            continue

        # One snapshot covers exactly one commit: check the state before spending a harness run.
        status, state = _read_state(repo)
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
            commit_set, tmp = _commit_set_file(repo, calls, idx, args)
            code, stdout, stderr, elapsed = _run_check(repo, _harness_path(), commit_set)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        if code == 0:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "pass", "via": source, "ms": int(elapsed * 1000),
            })
            continue

        report = _json_report(stdout) if code != "timeout" else None
        lines = _fail_lines(report) if report else _raw_lines(stdout, stderr)
        message = prep_prefix + _block_message(repo, code, elapsed, lines)
        _append_jsonl(_log_path(), {
            "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
            "result": "blocked", "via": source, "exit": code, "ms": int(elapsed * 1000),
            "failed": lines[:20],
        })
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


def _literal_commands(code: str) -> list:
    tree = ast.parse(code)
    skip = _docstring_ids(tree)
    const_vars = _single_const_vars(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call)):
            text = _eval_str_expr(node, const_vars, skip)
            if text is not None:
                out.append(text)
        elif isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            parts, has_static = [], False
            for elt in node.elts:
                ev = _eval_str_expr(elt, const_vars, skip)
                if ev is not None:
                    parts.append(ev)
                    if ev != DYNAMIC_ARG:
                        has_static = True
                else:
                    parts.append(DYNAMIC_ARG)
            if has_static and any(
                p != DYNAMIC_ARG and os.path.basename(p) in _CMD_HEAD_NAMES for p in parts
            ):
                out.append(" ".join(shlex.quote(p) for p in parts))
    return out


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


def _gate_execute_code(code: str, session_id: str, args=None):
    """Parse Python string/list expressions, then run the real gate only for real commits."""
    args = args if isinstance(args, dict) else {}
    try:
        literals = _literal_commands(code)
    except (SyntaxError, ValueError):
        return _gate_execute_code_regex(code, session_id)
    commands = []
    for literal in literals:
        if any(call["sub"] in GATED_SUBS for call in _git_calls(literal)):
            commands.append(literal)
    if not commands:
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
    for command in commands:
        result = _gate_terminal(command, args, session_id, via="execute_code")
        if result is not None:
            return result
    return None


def _gate(tool_name: str, args, session_id: str):
    if not isinstance(args, dict):
        return None
    if tool_name == "execute_code":
        code = args.get("code")
        return _gate_execute_code(code, session_id, args) if isinstance(code, str) else None
    if tool_name in _WRITE_TOOLS:
        path = args.get("path")
        if isinstance(path, str) and path.strip():
            started = time.monotonic()
            repo = _repo_for_path(path, args)
            if repo:
                _auto_snapshot(repo, session_id, tool_name, deadline=started + AUTO_SNAPSHOT_BUDGET)
        return None
    if tool_name != "terminal":
        return None
    command = args.get("command")
    if not isinstance(command, str):
        return None
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
    calls = _git_calls(command, base_dir=workdir) if "git" in command else []
    if any(call["sub"] in GATED_SUBS for call in calls):
        return _gate_terminal(command, args, session_id)
    if _is_write_command(command):
        started = time.monotonic()
        deadline = started + AUTO_SNAPSHOT_BUDGET
        for repo in _write_repos(command, args):
            _auto_snapshot(repo, session_id, tool_name, deadline=deadline)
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
