#!/usr/bin/env python3
"""Launcher for the analysis commands, kept separate from the hot path."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Windows consoles default to cp1252, which cannot encode Persian; without
# this, printing a single heading raises UnicodeEncodeError and takes the
# command with it.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

from lib.cli import main  # noqa: E402

if __name__ == "__main__":
    if sys.argv[1:2] == ["codex"]:
        from codex_session import main as codex_main

        sys.exit(codex_main(sys.argv[2:]))
    sys.exit(main())
