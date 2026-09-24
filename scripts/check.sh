#!/bin/bash
# The three gates CI runs, locally. Exits non-zero on the first failure.
#
#   bash scripts/check.sh
#
# pytest's own exit status is what decides, never a pipe's: a `pytest | tail` in a
# commit chain once let three failing tests through, because `&&` saw tail succeed.

# Rosetta guard, as in e2e.sh and demo_preflight.sh: an Intel Homebrew bash forces x86_64
# children that cannot load the venv's arm64 wheels.
if [ "$(uname -m)" = "x86_64" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec arch -arm64 /bin/bash "$0" "$@"
fi
set -uo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python

step() { printf '\n── %s ──\n' "$1"; }

step "ruff";   "$PY" -m ruff check .            || exit 1
step "mypy";   "$PY" -m mypy                     || exit 1
step "pytest"; "$PY" -m pytest -q -rs            || exit 1
printf '\nall gates passed\n'
