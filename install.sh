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
#
# Windows has no bash by default: run `python install.py` with the same arguments.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY_BIN="${PYTHON:-$(command -v python3 || command -v python)}"
exec "$PY_BIN" -B "$HERE/install.py" "$@"
