#!/usr/bin/env python3
"""Install or remove the hook registration, with a readable account of both."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib import install as installer  # noqa: E402

MIN_PYTHON = (3, 9)


def _check_python():
    if sys.version_info < MIN_PYTHON:
        print("Python %d.%d or newer is required (found %d.%d)."
              % (MIN_PYTHON + sys.version_info[:2]))
        return False
    return True


def do_install(argv):
    light = "--light" in argv
    result = installer.install(light=light)
    if not result["ok"]:
        print("Install failed:", result["error"])
        return 1

    print("Hook installed")
    print("─" * 44)
    print("  Events registered  ", len(result["events"]))
    if light:
        print("  Light mode         PreToolUse not registered")
        print("                     (permission approval rate unavailable)")
    print("  Settings file      ", result["path"])
    if result["backup"]:
        print("  Backup             ", result["backup"])
    print()
    print("  Recording starts with your next session. Sessions already")
    print("  open are not covered.")
    print()
    print("  Status: ./wbt status     Remove: ./uninstall.sh")
    return 0


def do_uninstall(argv):
    result = installer.uninstall()
    if not result["ok"]:
        print("Uninstall failed:", result["error"])
        return 1
    print("Hook removed (%d entries taken out)." % result["removed"])
    if result["backup"]:
        print("Backup:", result["backup"])
    print("Recorded data is untouched; to delete it: ./wbt purge --yes")
    return 0


def main(argv):
    if not _check_python():
        return 1
    action = argv[0] if argv else "install"
    if action == "install":
        return do_install(argv[1:])
    if action == "uninstall":
        return do_uninstall(argv[1:])
    print("usage: setup.py install [--light] | uninstall")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
