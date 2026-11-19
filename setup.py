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


TOOL_LABEL = {"claude": "Claude Code", "codex": "Codex CLI", "cursor": "Cursor"}


def do_install(argv):
    light = "--light" in argv
    named = [a[len("--tool="):] for a in argv if a.startswith("--tool=")]
    detected = installer.detect()

    if named:
        unknown = [t for t in named if t not in installer.TARGETS]
        if unknown:
            print("Unknown tool(s): %s" % ", ".join(unknown))
            print("Choose from: %s" % ", ".join(installer.TARGETS))
            return 2
        chosen = named
    elif detected:
        chosen = detected
    else:
        print("None of Claude Code, Codex CLI or Cursor was found on this")
        print("machine. Install one of them first, or name it explicitly:")
        print("    ./install.sh --tool=claude")
        return 1

    outcome = installer.install(light=light, sources=chosen)
    results = outcome["results"]

    print("Hook installed")
    print("-" * 52)
    failed = False
    for r in results:
        label = TOOL_LABEL.get(r["source"], r["source"])
        if not r["ok"]:
            failed = True
            print("  %-12s FAILED: %s" % (label, r["error"]))
            continue
        print("  %-12s %d events  ->  %s"
              % (label, len(r["events"]), r["path"]))
        if r["backup"]:
            print("  %-12s backup: %s" % ("", r["backup"]))

    skipped = [t for t in installer.TARGETS if t not in chosen]
    if skipped and not named:
        print()
        print("  Not found on this machine, so skipped: %s"
              % ", ".join(TOOL_LABEL[t] for t in skipped))
        print("  Install one later and run this again to pick it up.")

    if light:
        print()
        print("  Light mode: the highest-frequency event of each tool was")
        print("  not registered (the permission approval rate is unavailable).")

    print()
    print("  Recording starts with your next session in each tool. Sessions")
    print("  already open are not covered.")
    if "codex" in chosen:
        print()
        print("  Start a tracked Codex session: ./wbt codex")
        print("  Approval decisions are recorded there and a report is written when you exit.")
        print("  Trust the installed hooks in Codex to collect the other hook metrics.")
    print()
    print("  Status: ./wbt status     Remove: ./uninstall.sh")
    return 1 if failed else 0


def do_uninstall(argv):
    outcome = installer.uninstall()
    total = 0
    print("Hook removed")
    print("-" * 52)
    for r in outcome["results"]:
        label = TOOL_LABEL.get(r["source"], r["source"])
        if not r["ok"]:
            print("  %-12s FAILED: %s" % (label, r["error"]))
            continue
        if r.get("absent"):
            print("  %-12s no configuration found" % label)
            continue
        total += r["removed"]
        print("  %-12s %d entries removed" % (label, r["removed"]))
        if r["backup"]:
            print("  %-12s backup: %s" % ("", r["backup"]))
    print()
    print("  %d entries removed in total." % total)
    print("  Recorded data is untouched; to delete it: ./wbt purge --yes")
    return 0


def main(argv):
    if not _check_python():
        return 1
    action = argv[0] if argv else "install"
    if action == "install":
        return do_install(argv[1:])
    if action == "uninstall":
        return do_uninstall(argv[1:])
    print("usage: setup.py install [--light] "
          "[--tool=claude|codex|cursor] | uninstall")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
