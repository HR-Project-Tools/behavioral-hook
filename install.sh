#!/bin/sh
# Register the hook with every coding tool found on this machine.
#
#   ./install.sh                  every tool found
#   ./install.sh --light          skip the highest-frequency event
#   ./install.sh --tool=cursor    one tool only
#   ./install.sh --run-codex      install Codex hooks and start a tracked session
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PY=${DEVHOOK_PYTHON:-}
if [ -z "$PY" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PY=$candidate; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.9 or newer was not found." >&2; exit 1; }
if [ "${1:-}" = "--run-codex" ]; then
  shift
  "$PY" -I "$HERE/setup.py" install --tool=codex
  exec "$PY" -I "$HERE/run.py" codex "$@"
fi
"$PY" -I "$HERE/setup.py" install "$@"
