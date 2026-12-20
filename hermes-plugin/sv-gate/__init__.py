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
NEXT_STEPS = ("Next: python3 %s snapshot → write acceptance → python3 %s lock <files> → "
              "python3 %s check. Or add [sv-skip: <reason>] to the command.")
EXEC_CODE_MSG = "sv-gate: run git commit through the terminal tool so it can be verified."

# Only commits carry new code; push ships what the commit gate already approved.
GATED_SUBS = ("commit",)

STATE_REL = os.path.join(".agents", "scratch", "sv-state.json")

# Must stay below Hermes' plugins.hook_callback_timeout (default 30 s) so the hook's
# "blocked on timeout" verdict never races our own timeout message.
CHECK_TIMEOUT = 25
AUTO_SNAPSHOT_BUDGET = CHECK_TIMEOUT
UNBORN = "UNBORN"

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
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return env


# ----------------------------------------------------------------------------- command parsing

_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\n")
_VALUE_GIT_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
_PREFIX_WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "builtin"}
_SKIP_RE = re.compile(r"\[sv-skip:([^\]]*)\]")
_EXEC_CODE_GIT_COMMIT_RE = re.compile(r"\bgit\b[^\n]*\bcommit\b")


def _segments(command: str) -> list:
    return [s.strip() for s in _SEGMENT_SPLIT.split(command) if s.strip()]


def _tokens(segment: str) -> list:
    seg = segment.strip().lstrip("({").rstrip(")}").strip()
    try:
        toks = shlex.split(seg, posix=True)
    except ValueError:
        toks = seg.split()
    # drop `sudo` / `env FOO=1` style prefixes so `env git commit` is still seen
    while toks:
        if toks[0] in _PREFIX_WRAPPERS:
            toks = toks[1:]
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]
            continue
        break
    return toks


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
    """``(subcommand, dash_c_dir)`` when *tokens* starts a git command, else None.

    ``git log --grep commit`` → ``("log", None)``: the subcommand walk is what keeps a
    grep pattern from being mistaken for a commit.
    """
    if not tokens:
        return None
    if os.path.basename(tokens[0]) not in ("git", "git.exe"):
        return None
    sub, _ = _git_sub_args(tokens)
    if sub is None:
        return None
    dash_c = None
    for i, tok in enumerate(tokens[1:], 1):
        if tok == "-C":
            dash_c = tokens[i + 1] if i + 1 < len(tokens) else ""
            break
        if tok.startswith("-C") and len(tok) > 2:
            dash_c = tok[2:]
            break
        if tok == sub:
            break
    return sub, dash_c


def _git_calls(command: str) -> list:
    """Every git invocation in *command* as ``{sub, dash_c, cd, segment}``; cd state is tracked."""
    calls, cd_dir = [], None
    for segment in _segments(command):
        toks = _tokens(segment)
        if not toks:
            continue
        if toks[0] in ("cd", "pushd") and len(toks) > 1:
            cd_dir = toks[1]
            continue
        found = _git_invocation(toks)
        if found:
            sub, _ = _git_sub_args(toks)
            calls.append({"sub": found[0], "dash_c": found[1], "cd": cd_dir, "segment": segment,
                          "argv": list(_git_sub_args(toks)[1] or [])})
    return calls


def _abs(path: str, base: str) -> str:
    return os.path.abspath(os.path.join(base, os.path.expanduser(path)))


def _resolve_dir(call: dict, args: dict):
    """Repo directory in brief order: ``git -C``, last ``cd``, then ``args["workdir"]``."""
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else ""
    base = os.path.abspath(os.path.expanduser(workdir)) if workdir else os.getcwd()
    if call.get("dash_c"):
        return _abs(call["dash_c"], base), "git -C"
    if call.get("cd"):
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
            json.dump(dict(paths=paths, all=all_sentinel, index=index_file), fh, ensure_ascii=True)
        return out, tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _run_check(repo: str, harness: str, commit_set=None):
    """``(exit_code, stdout, stderr, seconds)``; exit_code ``"timeout"`` on TimeoutExpired."""
    started = time.time()
    argv = [sys.executable, harness, "check", "--json"]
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
_WRITE_CMDS = {"tee", "cp", "mv", "rm"}
_GIT_WRITE_SUBS = {"apply", "checkout", "restore", "stash"}
_WRITE_REDIRECT_RE = re.compile(r"(?<![<>=&-])>>?(?![&])")


def _is_write_segment(toks: list, segment: str) -> bool:
    if _WRITE_REDIRECT_RE.search(segment):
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
    return any(_is_write_segment(_tokens(segment), segment) for segment in _segments(command))


def _write_repo(command: str, args: dict):
    raw_workdir = args.get("workdir")
    workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else ""
    base = os.path.abspath(os.path.expanduser(workdir)) if workdir else os.getcwd()
    cd_dir = None
    for segment in _segments(command):
        toks = _tokens(segment)
        if not toks:
            continue
        if toks[0] in ("cd", "pushd") and len(toks) > 1:
            cd_dir = toks[1]
            continue
        if not _is_write_segment(toks, segment):
            continue
        found = _git_invocation(toks)
        if found and found[0] in _GIT_WRITE_SUBS:
            repo_dir, _ = _resolve_dir({"dash_c": found[1], "cd": cd_dir}, args)
        elif cd_dir:
            repo_dir = _abs(cd_dir, base)
        elif workdir:
            repo_dir = os.path.abspath(os.path.expanduser(workdir))
        else:
            repo_dir = None
        if repo_dir:
            top = _toplevel(repo_dir)
            if top:
                return top
    return None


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
                    [sys.executable, _harness_path(), "snapshot"], cwd=repo, capture_output=True,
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


# ----------------------------------------------------------------------------- Part A hook


def _gate_terminal(command: str, args: dict, session_id: str, via=None):
    calls = _git_calls(command)
    for idx, call in enumerate(calls):
        if call["sub"] not in GATED_SUBS:
            continue
        repo_dir, source = _resolve_dir(call, args)
        source = via or source
        if repo_dir is None:
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "command": command,
                "result": "blocked", "reason": "cannot resolve repo", "via": source,
            })
            return {"action": "block", "message": UNRESOLVED_MSG}
        repo = _toplevel(repo_dir)
        if repo is None:  # not a git repository: nothing to gate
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
            return {"action": "block", "message": _no_snapshot_msg()}
        if status == "invalid":
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "blocked", "reason": "unreadable state file", "via": source,
            })
            return {"action": "block", "message": _unreadable_msg(repo)}

        old_head = state["head"].strip()
        current_head = _current_head(repo)
        if current_head and current_head != old_head:
            archived = _archive_state(repo)
            _append_jsonl(_log_path(), {
                "ts": _now_iso(), "session_id": session_id, "repo": repo, "command": command,
                "result": "stale-archived", "via": source, "old_head": old_head,
                "current_head": current_head, "archived": archived,
            })
            return {"action": "block", "message": _stale_msg(old_head)}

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
        message = _block_message(repo, code, elapsed, lines)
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


def _literal_commands(code: str) -> list:
    tree = ast.parse(code)
    skip = _docstring_ids(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            out.append(node.value)
        elif isinstance(node, (ast.List, ast.Tuple)):
            parts = []
            for elt in node.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and id(elt) not in skip:
                    parts.append(elt.value)
                else:
                    parts = None
                    break
            if parts:
                out.append(" ".join(parts))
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
    """Parse Python string literals, then run the real gate only for commands that really commit."""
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
    calls = _git_calls(command) if "git" in command else []
    if any(call["sub"] in GATED_SUBS for call in calls):
        return _gate_terminal(command, args, session_id)
    if _is_write_command(command):
        started = time.monotonic()
        repo = _write_repo(command, args)
        if repo:
            _auto_snapshot(repo, session_id, tool_name, deadline=started + AUTO_SNAPSHOT_BUDGET)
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
