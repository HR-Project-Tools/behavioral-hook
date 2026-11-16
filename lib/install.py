"""Registering and unregistering the hook in the participant's settings.

The settings file belongs to the participant and usually holds work of their
own. Three rules follow:

  * Never write it without first copying it aside, with a timestamp.
  * Never write it in place. Build the new text, write a temporary file, then
    rename — so an interruption leaves the old file intact rather than a
    half-written one.
  * Never touch an entry we did not add. Install and uninstall match on this
    installation's absolute path and leave every other hook alone.

If the file exists but does not parse, we stop. A settings file we cannot
understand is one we must not rewrite.
"""

import json
import os
import shutil
import sys
import time

HOOK_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hook.py")

SETTINGS = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")

# Every event the report promises to cover.
EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "Notification", "PreCompact", "Stop", "SubagentStop", "SessionEnd",
)

# `--light` drops the single highest-frequency event, halving the per-tool-call
# cost at the price of one metric (the permission approval rate).
LIGHT_SKIP = ("PreToolUse",)

TIMEOUT_S = 5


def command(python=None):
    """The exact command line registered for every event.

    `-I` isolates the interpreter and `-S` skips site initialisation; together
    they remove roughly a third of the start-up cost and make the hook immune
    to anything installed in the participant's site-packages.
    """
    interpreter = python or sys.executable or "python3"
    return '"%s" -I -S "%s"' % (interpreter, HOOK_FILE)


def _load(path):
    if not os.path.exists(path):
        return {}, False
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read().strip()
    if not text:
        return {}, True
    return json.loads(text), True


def _save(path, data):
    """Back up, write beside, then rename into place."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if os.path.exists(path):
        backup = "%s.backup-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(path, backup)
    else:
        backup = None
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return backup


def _ours(entry):
    """Does this hook entry belong to this installation?"""
    return isinstance(entry, dict) and HOOK_FILE in str(entry.get("command", ""))


def _strip(hooks):
    """Remove our entries from a hooks mapping, leaving everything else."""
    removed = 0
    for event in list(hooks):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict):
                kept_groups.append(group)
                continue
            inner = group.get("hooks")
            if not isinstance(inner, list):
                kept_groups.append(group)
                continue
            kept = [h for h in inner if not _ours(h)]
            removed += len(inner) - len(kept)
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            hooks.pop(event, None)
    return removed


def install(light=False, python=None, settings_path=None):
    path = settings_path or SETTINGS
    try:
        data, existed = _load(path)
    except ValueError as exc:
        return {"ok": False,
                "error": "settings file could not be parsed and was left "
                         "untouched: %s" % exc}
    if not isinstance(data, dict):
        return {"ok": False, "error": "unexpected structure in the settings file."}

    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return {"ok": False, "error": "unexpected `hooks` section in the settings."}

    _strip(hooks)                      # idempotent: never register twice
    line = command(python)
    chosen = [e for e in EVENTS if not (light and e in LIGHT_SKIP)]
    for event in chosen:
        hooks.setdefault(event, []).append({
            "matcher": "*",
            "hooks": [{"type": "command", "command": line,
                       "timeout": TIMEOUT_S}],
        })

    backup = _save(path, data)
    return {"ok": True, "events": chosen, "backup": backup, "command": line,
            "existed": existed, "path": path}


def uninstall(settings_path=None):
    path = settings_path or SETTINGS
    try:
        data, existed = _load(path)
    except ValueError as exc:
        return {"ok": False, "error": "settings file could not be parsed: %s" % exc}
    if not existed:
        return {"ok": True, "removed": 0, "backup": None, "path": path}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return {"ok": True, "removed": 0, "backup": None, "path": path}

    removed = _strip(hooks)
    if not hooks:
        data.pop("hooks", None)
    backup = _save(path, data) if removed else None
    return {"ok": True, "removed": removed, "backup": backup, "path": path}
