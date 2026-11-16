#!/bin/sh
# Register the hook. Pass --light to skip the highest-frequency event.
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PY=${DEVHOOK_PYTHON:-}
if [ -z "$PY" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PY=$candidate; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.9 or newer was not found." >&2; exit 1; }
"$PY" -I "$HERE/setup.py" install "$@"
