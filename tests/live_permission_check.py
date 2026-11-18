#!/usr/bin/env python3
"""Check permission-decision inference against a real coding session.

Run `start` before the test session and `check` after it. Only records
written between the two are examined, and only sessions in which a
permission was actually requested are shown, so other sessions running at the
same time do not muddy the result.

The expected script is three requests: approve one, deny one, approve one
that then fails. Anything else is reported as observed, with a diagnosis.
"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

import hook  # noqa: E402
from lib import ingest  # noqa: E402
from lib.metrics import Analysis  # noqa: E402

MARKER = os.path.join(hook.STATE_DIR, "live-check-start")
EXPECTED = {"approved": 2, "declined": 1}
NEEDED = ("PermissionRequest", "PostToolUseFailure", "PostToolUse", "PreToolUse")


def registered():
    """Which of the events this test depends on are wired to this hook."""
    path = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        hooks = json.load(open(path, encoding="utf-8")).get("hooks", {})
    except (OSError, ValueError):
        return {}
    found = {}
    for event in NEEDED:
        blob = json.dumps(hooks.get(event, []))
        found[event] = hook.__file__.replace("\\", "/") in blob.replace("\\\\", "/")
    return found


def start():
    os.makedirs(hook.STATE_DIR, exist_ok=True)
    with open(MARKER, "w") as fh:
        fh.write(str(int(time.time() * 1000)))
    print("Live permission check: started")
    print()
    wiring = registered()
    missing = [e for e, ok in wiring.items() if not ok]
    if missing:
        print("  WARNING  not registered with Claude Code: %s" % ", ".join(missing))
        print("           Run `python3 setup.py install` first, then `start` again.")
        return 1
    print("  All events this test needs are registered.")
    print("  Now run the three requests in a NEW Claude Code session, then:")
    print()
    print("      python3 tests/live_permission_check.py check")
    return 0


def check():
    try:
        since = int(open(MARKER).read().strip())
    except (OSError, ValueError):
        print("No start marker. Run `python3 tests/live_permission_check.py start` first.")
        return 2

    records, _report = ingest.read_all()
    window = [r for r in records if r.get("t", 0) >= since]
    asked_sessions = {r.get("s") for r in window
                      if r.get("e") == "note" and r.get("kind") == "permission"}
    mine = [r for r in window if r.get("s") in asked_sessions]

    print("Live permission check: result")
    print("=" * 60)
    print("  records since start: %d   sessions with a permission request: %d"
          % (len(window), len(asked_sessions)))
    print()

    if not window:
        print("  FAIL  nothing was recorded after `start`.")
        print("        - Was the session opened AFTER running `start`?")
        print("        - Was it Claude Code on this computer, not claude.ai?")
        print("        - Does `python3 run.py status` show Recording: active?")
        return 1
    if not asked_sessions:
        print("  FAIL  activity was recorded, but no permission request.")
        print("        - The commands may have been auto-approved: check the")
        print("          permission mode is not auto-accept or bypass.")
        print("        - If you ever chose \"don't ask again\" for them, an allow")
        print("          rule now approves them silently.")
        wiring = registered()
        if not wiring.get("PermissionRequest"):
            print("        - PermissionRequest is not registered: run")
            print("          `python3 setup.py install` and repeat the test.")
        return 1

    print("  Timeline (only sessions where permission was requested):")
    first = mine[0]["t"]
    labels = {"pre": "requested", "note": "asked", "post": "ran OK",
              "fail": "ran, FAILED", "stop": "turn ended", "up": "you wrote",
              "denied": "auto-denied", "int": "interrupted"}
    for r in mine:
        e = r.get("e")
        if e not in labels:
            continue
        if e == "note" and r.get("kind") != "permission":
            continue
        print("    +%6.1fs  %-12s %s" % ((r["t"] - first) / 1000.0, labels[e],
                                        r.get("tool", "")))
    print()

    a = Analysis()
    for r in mine:
        a.feed(r)
    a.finish()
    got = dict(a.approval_kind)
    rate = a.permission_approved.value

    print("  Inferred decisions : %s" % (got or "none"))
    print("  Approval rate      : %s" % ("%.0f%%" % (rate * 100) if rate is not None else "-"))
    if a.permission_latency.n:
        print("  Decision time      : %.1fs on average, approvals only "
              "(upper bound)" % a.permission_latency.mean)
    print()

    ok = all(got.get(k, 0) == v for k, v in EXPECTED.items())
    if ok and not got.get("unresolved"):
        print("  PASS  two approvals and one refusal, read correctly.")
        print("        The failing command counted as approved, as it should:")
        print("        you allowed it; it was the command that failed.")
        return 0

    print("  CHECK the result against what you actually did.")
    print("  Expected for the scripted test: %s" % EXPECTED)
    if got.get("unresolved"):
        print("  - 'unresolved' means a request was still open when recording")
        print("    ended. Finish or close the session, then run `check` again.")
    if got.get("declined", 0) > EXPECTED["declined"]:
        print("  - More refusals than expected: did Claude retry the refused")
        print("    command, and did you refuse that too?")
    if got.get("approved", 0) < EXPECTED["approved"]:
        print("  - Fewer approvals than expected: did the failing command")
        print("    (mkdir) ask for permission and did you approve it?")
    return 1


def main(argv):
    if not argv or argv[0] not in ("start", "check"):
        print("usage: live_permission_check.py start | check")
        return 2
    return start() if argv[0] == "start" else check()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
