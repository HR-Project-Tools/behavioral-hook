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

HOME = os.path.expanduser("~")

SETTINGS = os.path.join(HOME, ".claude", "settings.json")

# Each tool keeps its hook configuration in its own place, in its own shape.
#
#   claude  ~/.claude/settings.json   {"hooks": {Event: [{matcher, hooks:[]}]}}
#   codex   ~/.codex/hooks.json       {"hooks": {Event: [{matcher, hooks:[]}]}}
#   cursor  ~/.cursor/hooks.json      {"version": 1, "hooks": {event: [{...}]}}
#
# Claude Code and Codex share a shape; Cursor uses a flat list per event and
# requires a version field.
TARGETS = {
    "claude": os.path.join(HOME, ".claude", "settings.json"),
    "codex": os.path.join(HOME, ".codex", "hooks.json"),
    "cursor": os.path.join(HOME, ".cursor", "hooks.json"),
}

# Every event each tool offers that the report promises to cover.
EVENTS = {
    "claude": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
               "PostToolUseFailure", "PermissionRequest", "PermissionDenied",
               "Notification", "PreCompact", "Stop", "SubagentStop",
               "SessionEnd"),
    "codex": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
              "PermissionRequest", "PreCompact", "Stop", "SubagentStop",
              "SessionEnd", "Interrupt"),
    # Cursor's beforeShellExecution / afterShellExecution are not registered:
    # preToolUse and postToolUse already fire for its Shell tool with the same
    # command, so the shell events only doubled the hook's cost per command
    # and were never used by the analysis.
    "cursor": ("sessionStart", "beforeSubmitPrompt", "preToolUse",
               "postToolUse", "postToolUseFailure", "afterFileEdit",
               "preCompact", "stop", "subagentStop", "sessionEnd"),
}

# `--light` drops the highest-frequency event of each tool, halving the
# per-tool-call cost at the price of one metric (the permission approval rate).
LIGHT_SKIP = {
    "claude": ("PreToolUse",),
    "codex": ("PreToolUse",),
    "cursor": ("preToolUse",),
}

TIMEOUT_S = 5


def command(source, python=None):
    """The exact command line registered for every event of one tool.

    The tool names itself through `--source`, rather than the hook guessing
    from the payload: Claude Code and Codex share most field names, so a guess
    would sometimes be wrong, and a record filed under the wrong tool is worse
    than no record because it would be compared against the wrong peers.

    `-I` isolates the interpreter and `-S` skips site initialisation; together
    they remove roughly a third of the start-up cost and make the hook immune
    to anything installed in the participant's site-packages.
    """
    interpreter = python or sys.executable or "python3"
    return '"%s" -I -S "%s" --source=%s' % (interpreter, HOOK_FILE, source)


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
                # Cursor lists hook definitions directly under the event, with
                # no group wrapper. Handling only the nested shape made this
                # function silently skip every Cursor entry: installing twice
                # registered the hook twice, and uninstalling removed nothing.
                if _ours(group):
                    removed += 1
                else:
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


def _entry(source, light, python):
    """One tool's hook entries, in that tool's own shape."""
    line = command(source, python)
    chosen = [e for e in EVENTS[source]
              if not (light and e in LIGHT_SKIP[source])]
    hooks = {}
    for event in chosen:
        if source == "cursor":
            # Cursor takes a flat list of hook definitions per event.
            hooks[event] = [{"command": line, "timeout": TIMEOUT_S}]
        else:
            timeout = 3 if source == "codex" and event == "Interrupt" else TIMEOUT_S
            hooks[event] = [{
                "matcher": "*",
                "hooks": [{"type": "command", "command": line,
                           "timeout": timeout}],
            }]
    return hooks, chosen


def install_one(source, light=False, python=None, path=None):
    """Register the hook with one tool. Never touches another tool's config."""
    path = path or TARGETS[source]
    try:
        data, existed = _load(path)
    except ValueError as exc:
        return {"ok": False, "source": source, "path": path,
                "error": "settings file could not be parsed and was left "
                         "untouched: %s" % exc}
    if not isinstance(data, dict):
        return {"ok": False, "source": source, "path": path,
                "error": "unexpected structure in the settings file."}

    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return {"ok": False, "source": source, "path": path,
                "error": "unexpected `hooks` section in the settings."}

    _strip(hooks)                      # idempotent: never register twice
    new_hooks, chosen = _entry(source, light, python)
    for event, entries in new_hooks.items():
        hooks.setdefault(event, []).extend(entries)

    if source == "cursor":
        # Cursor requires a version field and rejects the file without it.
        data.setdefault("version", 1)

    backup = _save(path, data)
    return {"ok": True, "source": source, "events": chosen, "backup": backup,
            "existed": existed, "path": path}


def uninstall_one(source, path=None):
    """Remove only this installation's entries from one tool's config."""
    path = path or TARGETS[source]
    try:
        data, existed = _load(path)
    except ValueError as exc:
        return {"ok": False, "source": source, "path": path,
                "error": "settings file could not be parsed: %s" % exc}
    if not existed:
        return {"ok": True, "source": source, "removed": 0, "backup": None,
                "path": path, "absent": True}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return {"ok": True, "source": source, "removed": 0, "backup": None,
                "path": path}

    removed = _strip(hooks)
    if not hooks:
        data.pop("hooks", None)
    backup = _save(path, data) if removed else None
    return {"ok": True, "source": source, "removed": removed, "backup": backup,
            "path": path}


def detect():
    """Which of the three tools look installed on this machine.

    Presence of the tool's own directory is the signal. A participant who uses
    only one of them should not be asked about the other two, and a tool
    installed later is picked up by running the installer again.
    """
    found = []
    for source, path in TARGETS.items():
        if os.path.isdir(os.path.dirname(path)):
            found.append(source)
    return found


def install(light=False, python=None, sources=None, settings_path=None):
    """Register with every detected tool, or with the ones named."""
    if settings_path is not None:
        # Single-target form, kept for tests and for an explicit path.
        return install_one(sources[0] if sources else "claude", light, python,
                           settings_path)
    chosen = sources or detect() or ["claude"]
    return {"ok": True, "results": [install_one(s, light, python)
                                    for s in chosen]}


def uninstall(sources=None, settings_path=None):
    """Remove the hook from every tool it was registered with."""
    if settings_path is not None:
        return uninstall_one(sources[0] if sources else "claude",
                             settings_path)
    chosen = sources or list(TARGETS)
    return {"ok": True, "results": [uninstall_one(s) for s in chosen]}
