#!/usr/bin/env python3
"""Register and unregister against each tool's real config shape.

Separate from the main suite because it writes files the way the installer
really does, including the atomic replace and the timestamped backup, which is
where a platform difference is most likely to show: Windows refuses to rename
over an open file, and its path separators appear inside the JSON.
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

from lib import install as installer  # noqa: E402

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if condition else "FAIL", name,
                           "" if condition else "  <- " + str(detail)))


def main():
    print("Installer against each tool's real config shape")
    work = tempfile.mkdtemp()
    try:
        for source in ("claude", "codex", "cursor"):
            path = os.path.join(work, source, "config.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            theirs = "/opt/someone-else/tool.sh"
            if source == "cursor":
                before = {"version": 1, "keepMe": "yes",
                          "hooks": {"afterFileEdit": [{"command": theirs}]}}
            else:
                before = {"keepMe": "yes", "hooks": {"PreToolUse": [
                    {"matcher": "x",
                     "hooks": [{"type": "command", "command": theirs}]}]}}
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(before, fh)

            installer.install_one(source, path=path)
            result = installer.install_one(source, path=path)
            data = json.load(open(path, encoding="utf-8"))
            blob = json.dumps(data)
            marker = "--source=" + source

            check("%-6s registers each event once" % source,
                  blob.count(marker) == len(result["events"]),
                  "%d vs %d" % (blob.count(marker), len(result["events"])))
            check("%-6s keeps the other tool's hook" % source, theirs in blob)
            check("%-6s keeps unrelated settings" % source,
                  data.get("keepMe") == "yes")
            check("%-6s wrote a timestamped backup" % source,
                  any(n.startswith("config.json.backup-")
                      for n in os.listdir(os.path.dirname(path))))
            check("%-6s the registered path survives JSON round-trip" % source,
                  installer.HOOK_FILE in
                  [c for c in _commands(data) if installer.HOOK_FILE in c][0]
                  if any(installer.HOOK_FILE in c for c in _commands(data))
                  else False)

            removed = installer.uninstall_one(source, path=path)
            blob = json.dumps(json.load(open(path, encoding="utf-8")))
            check("%-6s uninstall removes exactly ours" % source,
                  removed["removed"] == len(result["events"])
                  and blob.count(marker) == 0, removed["removed"])
            check("%-6s uninstall leaves the other tool alone" % source,
                  theirs in blob)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


def _commands(settings):
    found = []
    for groups in (settings.get("hooks") or {}).values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            inner = group.get("hooks")
            if isinstance(inner, list):
                found += [str(h.get("command", "")) for h in inner
                          if isinstance(h, dict)]
            elif group.get("command"):
                found.append(str(group["command"]))
    return found


if __name__ == "__main__":
    sys.exit(main())
