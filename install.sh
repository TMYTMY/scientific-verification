#!/usr/bin/env bash
# install.sh — copy this repo into the Hermes profile: the skill and the sv-gate plugin.
#
#   ./install.sh           copy, then run selftest + plugin tests
#   ./install.sh --check   report drift between this repo and the installed copy (exit 1 on drift)
#
# Requires: bash + python3 (stdlib only). Destinations:
#   $HERMES_HOME/skills/productivity/scientific-verification
#   $HERMES_HOME/plugins/sv-gate
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
MODE="${1:-install}"

python3 - "$HERE" "$HERMES_HOME" "$MODE" <<'PY'
import hashlib
import os
import shutil
import subprocess
import sys

here, home, mode = sys.argv[1:4]
SKILL_SRC = here
PLUG_SRC = os.path.join(here, "hermes-plugin", "sv-gate")
SKILL_DST = os.path.join(home, "skills", "productivity", "scientific-verification")
PLUG_DST = os.path.join(home, "plugins", "sv-gate")
SKIP_DIRS = {".git", ".agents", "__pycache__", ".pytest_cache"}
SKIP_EXT = (".pyc", ".pyo")


def files(root, extra_skip=()):
    out = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in extra_skip]
        for n in names:
            if n.endswith(SKIP_EXT):
                continue
            p = os.path.join(base, n)
            out[os.path.relpath(p, root)] = p
    return out


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def drift(src, dst, extra_skip=()):
    src_files = files(src, extra_skip)
    dst_files = files(dst) if os.path.isdir(dst) else {}
    diffs = []
    for rel in sorted(set(src_files) | set(dst_files)):
        if rel not in dst_files:
            diffs.append("missing  " + rel)
        elif rel not in src_files:
            diffs.append("extra    " + rel)
        elif sha(src_files[rel]) != sha(dst_files[rel]):
            diffs.append("changed  " + rel)
    return diffs


def sync(src, dst, extra_skip=()):
    src_files = files(src, extra_skip)
    if os.path.isdir(dst):
        for rel, path in files(dst).items():
            if rel not in src_files:
                os.remove(path)
    for rel, path in src_files.items():
        target = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(path, target)


def check():
    bad = []
    for name, src, dst, skip in (("skill", SKILL_SRC, SKILL_DST, ("hermes-plugin",)),
                                 ("plugin", PLUG_SRC, PLUG_DST, ())):
        for line in drift(src, dst, skip):
            bad.append("%s: %s" % (name, line))
    if bad:
        print("install.sh --check: DRIFT (%d)" % len(bad))
        print("\n".join(bad))
        return 1
    print("install.sh --check: OK (skill + plugin match the repo)")
    return 0


def install():
    sync(SKILL_SRC, SKILL_DST, ("hermes-plugin",))
    sync(PLUG_SRC, PLUG_DST)
    print("installed: %s" % SKILL_DST)
    print("installed: %s" % PLUG_DST)
    env = dict(os.environ, SV_GATE_TEST_HARNESS=os.path.join(SKILL_DST, "harness", "run.py"))
    steps = [
        ([sys.executable, os.path.join(SKILL_DST, "harness", "run.py"), "selftest"], SKILL_DST, env),
        ([sys.executable, "-m", "unittest", "tests/test_sv_gate.py"], PLUG_DST, env),
    ]
    for cmd, cwd, step_env in steps:
        print("+ %s (cwd=%s)" % (" ".join(cmd), cwd))
        r = subprocess.run(cmd, cwd=cwd, env=step_env)
        if r.returncode != 0:
            print("install.sh: verification failed (exit %d)" % r.returncode)
            return 1
    print("install.sh: OK (selftest + plugin tests passed)")
    return 0


sys.exit(check() if mode == "--check" else install())
PY
