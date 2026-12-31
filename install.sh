#!/usr/bin/env bash
# install.sh — copy this repo into the Hermes profile: the skill and the sv-gate plugin.
#
#   ./install.sh           copy, then run selftest + plugin tests
#   ./install.sh --check   report drift between this repo and the installed copy (exit 1 on drift)
#   ./install.sh --dry-run print what would change; writes nothing
#
# Requires: bash + python3 (stdlib only). Destinations:
#   $HERMES_HOME/skills/productivity/scientific-verification
#   $HERMES_HOME/plugins/sv-gate
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
if [ "$#" -gt 1 ]; then
  echo "usage: $0 [install|--check|--dry-run]" >&2
  exit 2
fi
MODE="${1:-install}"
case "$MODE" in
  install|--check|--dry-run) ;;
  *) echo "usage: $0 [install|--check|--dry-run]" >&2; exit 2 ;;
esac

PY_BIN="${PYTHON:-$(command -v python3 || command -v python)}"
"$PY_BIN" -B - "$HERE" "$HERMES_HOME" "$MODE" <<'PY'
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
SKIP_DIRS = {".git", ".github", ".agents", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", ".hypothesis", ".venv", "venv", "node_modules"}
SKIP_NAMES = {".DS_Store", "Thumbs.db", ".coverage", ".gitignore"}
SKIP_EXT = (".pyc", ".pyo", ".pyd")
SAME = os.path.realpath(SKILL_SRC) == os.path.realpath(SKILL_DST)


def files(root, extra_skip=()):
    out = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in extra_skip]
        for n in names:
            if n in SKIP_NAMES or n.endswith(SKIP_EXT):
                continue
            p = os.path.join(base, n)
            out[os.path.relpath(p, root)] = p
    return out


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def actions(src, dst, extra_skip=()):
    src_files = files(src, extra_skip)
    dst_files = files(dst) if os.path.isdir(dst) else {}
    out = []
    for rel in sorted(set(src_files) | set(dst_files)):
        if rel not in dst_files:
            out.append(("add", rel))
        elif rel not in src_files:
            out.append(("delete", rel))
        elif sha(src_files[rel]) != sha(dst_files[rel]):
            out.append(("update", rel))
    return out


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
    for rel, path in src_files.items():
        target = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(path, target)
    if os.path.isdir(dst):
        for rel, path in files(dst).items():
            if rel not in src_files:
                os.remove(path)
        for base, dirs, _ in os.walk(dst, topdown=False):
            if any(part in SKIP_DIRS for part in os.path.relpath(base, dst).split(os.sep)):
                continue
            if base != dst and not os.listdir(base):
                os.rmdir(base)


def pairs():
    out = [] if SAME else [("skill", SKILL_SRC, SKILL_DST, ("hermes-plugin",))]
    out.append(("plugin", PLUG_SRC, PLUG_DST, ()))
    return out


def warn_if_plugin_disabled():
    cfg = os.path.join(home, "config.yaml")
    if not os.path.isfile(cfg):
        return
    try:
        with open(cfg, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return
    if "sv-gate" not in text:
        print("install.sh: WARNING: %s exists but does not mention 'sv-gate'; "
              "add 'sv-gate' to plugins.enabled and reload the gateway" % cfg)


def check():
    bad = []
    for name, src, dst, skip in pairs():
        for line in drift(src, dst, skip):
            bad.append("%s: %s" % (name, line))
    if bad:
        print("install.sh --check: DRIFT (%d)" % len(bad))
        print("\n".join(bad))
        return 1
    warn_if_plugin_disabled()
    print("install.sh --check: OK (skill + plugin match the repo)")
    return 0


def dry_run():
    for name, src, dst, skip in pairs():
        for action, rel in actions(src, dst, skip):
            print("%s: %s %s" % (name, action, rel))
    if SAME:
        print("skill: in place (%s), skipped" % SKILL_SRC)
    print("install.sh --dry-run: nothing written")
    return 0


def install():
    if not SAME:
        sync(SKILL_SRC, SKILL_DST, ("hermes-plugin",))
    sync(PLUG_SRC, PLUG_DST)
    if SAME:
        print("skill already in place: %s" % SKILL_DST)
    else:
        print("installed: %s" % SKILL_DST)
    print("installed: %s" % PLUG_DST)
    env = dict(os.environ, SV_GATE_TEST_HARNESS=os.path.join(SKILL_DST, "harness", "run.py"))
    steps = [
        ([sys.executable, "-B", os.path.join(SKILL_DST, "harness", "weight.py")], SKILL_DST, env),
        ([sys.executable, "-B", "-m", "unittest", "discover", "-s", "harness"], SKILL_DST, env),
        ([sys.executable, "-B", os.path.join(SKILL_DST, "harness", "run.py"), "selftest"], SKILL_DST, env),
        ([sys.executable, "-B", "-m", "unittest", "tests/test_sv_gate.py"], PLUG_DST, env),
    ]
    for cmd, cwd, step_env in steps:
        print("+ %s (cwd=%s)" % (" ".join(cmd), cwd))
        r = subprocess.run(cmd, cwd=cwd, env=step_env)
        if r.returncode != 0:
            print("install.sh: verification failed (exit %d)" % r.returncode)
            return 1
    warn_if_plugin_disabled()
    print("install.sh: OK (weight + unittest + selftest + plugin tests passed)")
    return 0


if os.path.isdir(os.path.join(SKILL_DST, ".git")) and not SAME:
    print("install.sh: refusing: %s has a .git directory and is not this repo (%s)" % (SKILL_DST, here))
    sys.exit(2)
if mode == "--check":
    sys.exit(check())
if mode == "--dry-run":
    sys.exit(dry_run())
sys.exit(install())
PY
