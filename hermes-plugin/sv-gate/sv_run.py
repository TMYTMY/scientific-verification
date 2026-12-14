#!/usr/bin/env python3
"""sv_run.py — run a verification command and leave a receipt when it passes.

    sv_run.py -- python3 -m unittest -v tests/test_sv_gate.py
    sv_run.py --shell "python3 harness/run.py check"

Output is streamed untouched (stdout/stderr inherited) and the exit code is the command's.
Exit 0 appends ``{ts, session_id, cmd, exit}`` to the sv-gate receipt file
(default $HERMES_HOME/cache/sv-gate/receipts.jsonl, override with $SV_GATE_RECEIPTS); the
``transform_llm_output`` hook reads it to decide whether a SQL/data answer was verified.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone

DEFAULT_RECEIPTS = os.path.join(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"),
                                "cache", "sv-gate", "receipts.jsonl")

USAGE = "usage: sv_run.py -- <command...> | sv_run.py --shell \"<command>\""


def _receipts_path() -> str:
    return os.environ.get("SV_GATE_RECEIPTS") or DEFAULT_RECEIPTS


def _record(cmd: str, code: int) -> None:
    path = _receipts_path()
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "session_id": os.environ.get("HERMES_SESSION_ID", ""),
        "cmd": cmd,
        "exit": code,
    }
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        sys.stderr.write("sv_run: could not write receipt %s (%s)\n" % (path, exc))
        return
    sys.stderr.write("sv_run: receipt recorded (exit 0)\n")


def main(argv: list) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        sys.stderr.write(USAGE + "\n")
        return 0 if argv else 2
    shell = False
    if argv[0] == "--shell":
        if len(argv) < 2 or not argv[1].strip():
            sys.stderr.write(USAGE + "\n")
            return 2
        cmd = argv[1]
        shell = True
        printable = cmd
    elif argv[0] == "--":
        if len(argv) < 2:
            sys.stderr.write(USAGE + "\n")
            return 2
        cmd = argv[1:]
        printable = shlex.join(cmd)
    else:
        sys.stderr.write(USAGE + "\n")
        return 2

    try:
        code = subprocess.run(cmd, shell=shell).returncode
    except FileNotFoundError:
        sys.stderr.write("sv_run: command not found: %s\n" % printable)
        return 127
    except KeyboardInterrupt:
        return 130
    if code == 0:
        _record(printable, 0)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
