#!/usr/bin/env python3
"""Hot path of the behavioural-telemetry hook.

Claude Code runs this once per subscribed event, synchronously, with a JSON
object on stdin. It therefore sits directly in the user's critical path, and
every design decision below follows from that single fact.

  * The import list is deliberately tiny. `re`, `typing`, `pathlib`, `enum`,
    `secrets` and `dataclasses` each cost several milliseconds of interpreter
    start-up and none of them is needed here. Analysis code may import freely;
    this file may not.
  * The module is standalone — it imports nothing from `lib/`. The analysis
    side imports *this* file instead, so the classification tables have exactly
    one definition.
  * Nothing here can block. There is no network access, no subprocess, no lock,
    no fsync and no retry. Every path through `main` returns 0.
  * Nothing here retains text. Message bodies are never read. Paths and command
    names are read, converted to a keyed digest, and dropped.

The self-protection rules are in `_too_slow` and `_emit`: the hook measures its
own wall time and permanently stops writing if it keeps overrunning its budget,
so a pathological machine degrades to a no-op instead of to a stall.
"""

import hashlib
import json
import os
import sys
import time

SCHEMA = 1

# ── locations ────────────────────────────────────────────────────────────────

ROOT = os.environ.get("DEVHOOK_HOME") or os.path.join(
    os.path.expanduser("~"), ".devhook")
EVENTS_DIR = os.path.join(ROOT, "events")
STATE_DIR = os.path.join(ROOT, "state")
SALT_FILE = os.path.join(ROOT, "salt")
HALT_FILE = os.path.join(STATE_DIR, "halt")
SLOW_FILE = os.path.join(STATE_DIR, "slow")   # suffixed with the date in use

# ── budgets ──────────────────────────────────────────────────────────────────
# Each of these is a hard stop, not a target. Crossing one costs a metric;
# crossing none of them is what keeps the participant's machine responsive.

MAX_STDIN_BYTES = 1 << 20      # never read more than 1 MiB from stdin
MAX_RECORD_BYTES = 2048        # one event line; oversize records degrade
MAX_DAY_BYTES = 8 << 20        # per-day file ceiling, then writing stops
SLOW_MS = 250                  # an invocation above this is logged as slow
SLOW_BUDGET = 40               # that many slow invocations in ONE DAY and the
                               # hook stands down for the rest of that day

# ── event vocabulary ─────────────────────────────────────────────────────────
#
# Three tools, three vocabularies, one record. Claude Code and Codex happen to
# share most field names; Cursor renames them and splits some events further.
# Each tool's map is kept separate rather than merged, because a merged map
# would silently accept an event name from the wrong tool and record it as
# though it had the meaning it has elsewhere.

CLAUDE_EVENTS = {
    "SessionStart": "ss",
    "UserPromptSubmit": "up",
    "PreToolUse": "pre",
    "PostToolUse": "post",          # fires only when the call SUCCEEDS
    "PostToolUseFailure": "fail",   # ... so a failed call arrives here instead
    "PermissionRequest": "note",    # immediate; Notification lags ~6 seconds
    "PermissionDenied": "denied",   # auto mode's classifier refused, not a person
    "Notification": "note",
    "PreCompact": "pc",
    "Stop": "stop",
    "SubagentStop": "sub",
    "SessionEnd": "se",
}

CODEX_EVENTS = {
    "SessionStart": "ss",
    "UserPromptSubmit": "up",
    "PreToolUse": "pre",
    "PostToolUse": "post",
    "PermissionRequest": "note",   # explicit, where Claude Code must be inferred
    "PreCompact": "pc",
    "PostCompact": "pcd",
    "Stop": "stop",
    "SubagentStart": "substart",
    "SubagentStop": "sub",
    "SessionEnd": "se",
    "Interrupt": "int",            # explicit, where Claude Code must be inferred
}

CURSOR_EVENTS = {
    "sessionStart": "ss",
    "beforeSubmitPrompt": "up",
    "preToolUse": "pre",
    "postToolUse": "post",
    "postToolUseFailure": "fail",
    "beforeShellExecution": "shpre",
    "afterShellExecution": "shpost",
    "beforeReadFile": "read",
    "afterFileEdit": "edit",
    "beforeMCPExecution": "pre",
    "afterMCPExecution": "post",
    "preCompact": "pc",
    "stop": "stop",
    "subagentStart": "substart",
    "subagentStop": "sub",
    "sessionEnd": "se",
}

EVENTS_BY_SOURCE = {
    "claude": CLAUDE_EVENTS,
    "codex": CODEX_EVENTS,
    "cursor": CURSOR_EVENTS,
}

# Fields that carry someone's words, someone's output or someone's identity.
# These are never read at all, and a check asserts that none of these names
# appears anywhere in this file outside this tuple.
#
# This is a stricter promise than "not stored". Fields like `old_string`,
# `new_string` and `content` ARE read, but only ever to count lines, and only
# the count survives the function that reads them. Those are not listed here,
# because listing them would make this tuple mean two different things.
#
# Two names cannot be listed for the same reason, although their text is
# never kept: `reason` is read on SessionEnd, where it is a closed list such as
# "clear", and `error` is tested for truth inside a tool result. The free text
# Claude Code puts under those names on PostToolUseFailure and PermissionDenied
# is never touched; a check plants text there and searches the store for it.
NEVER_READ = (
    "prompt",                  # Claude Code / Codex / Cursor prompt text
    "last_assistant_message",  # Codex Stop and SubagentStop
    "output",                  # Cursor afterShellExecution command output
    "tool_output",             # Cursor postToolUse payload body
    "error_message",           # Cursor postToolUseFailure detail
    "user_email",              # Cursor sends this on every single event
    "permission_suggestions",  # Claude Code PermissionRequest; repeats the command
    "transcript_path",
    "agent_transcript_path",
    "attachments",
)

TOOL_GROUPS = {
    "Read": "explore", "Glob": "explore", "Grep": "explore",
    "NotebookRead": "explore", "WebFetch": "explore", "WebSearch": "explore",
    "Edit": "write", "Write": "write", "MultiEdit": "write",
    "NotebookEdit": "write",
    "Bash": "execute", "BashOutput": "execute", "KillShell": "execute",
    "Task": "delegate", "Agent": "delegate",
    "TodoWrite": "plan", "ExitPlanMode": "plan", "EnterPlanMode": "plan",
}

# Extension → the part the file plays in the work, not what it contains.
EXT_ROLES = {
    "py": "code", "js": "code", "ts": "code", "tsx": "code", "jsx": "code",
    "go": "code", "rs": "code", "java": "code", "rb": "code", "php": "code",
    "c": "code", "cc": "code", "cpp": "code", "h": "code", "hpp": "code",
    "cs": "code", "swift": "code", "kt": "code", "scala": "code",
    "sh": "code", "bash": "code", "zsh": "code", "sql": "code", "vue": "code",
    "json": "config", "yaml": "config", "yml": "config", "toml": "config",
    "ini": "config", "cfg": "config", "conf": "config", "env": "config",
    "lock": "config", "properties": "config",
    "md": "docs", "rst": "docs", "txt": "docs", "adoc": "docs",
    "csv": "data", "tsv": "data", "xml": "data", "parquet": "data",
    "html": "ui", "css": "ui", "scss": "ui", "svg": "ui",
}

BUILD_NAMES = {
    "makefile", "dockerfile", "cmakelists.txt", "package.json", "cargo.toml",
    "pyproject.toml", "go.mod", "build.gradle", "pom.xml", "setup.py",
}

# First token of a shell command → the kind of work it represents.
CMD_KINDS = {
    "git": "vcs", "gh": "vcs", "hg": "vcs", "svn": "vcs",
    "pytest": "test", "tox": "test", "jest": "test", "vitest": "test",
    "phpunit": "test", "rspec": "test",
    "ruff": "lint", "flake8": "lint", "eslint": "lint", "mypy": "lint",
    "black": "lint", "prettier": "lint", "clippy": "lint", "tsc": "lint",
    "shellcheck": "lint", "pylint": "lint",
    "make": "build", "docker": "build", "webpack": "build", "vite": "build",
    "mvn": "build", "gradle": "build", "bazel": "build",
    "pip": "pkg", "pip3": "pkg", "poetry": "pkg", "uv": "pkg", "brew": "pkg",
    "apt": "pkg", "apt-get": "pkg", "conda": "pkg",
    "ls": "fs", "cat": "fs", "cp": "fs", "mv": "fs", "mkdir": "fs",
    "find": "fs", "touch": "fs", "chmod": "fs", "head": "fs", "tail": "fs",
    "rm": "fs", "rmdir": "fs", "tree": "fs", "du": "fs", "wc": "fs",
    "grep": "search", "rg": "search", "ag": "search", "awk": "search",
    "sed": "search", "jq": "search",
    "curl": "net", "wget": "net", "ssh": "net", "scp": "net", "nc": "net",
    "ps": "proc", "kill": "proc", "killall": "proc", "top": "proc",
    "cd": "shell", "echo": "shell", "export": "shell", "source": "shell",
    "which": "shell", "env": "shell", "pwd": "shell",
    "python": "run", "python3": "run", "node": "run", "ruby": "run",
    "java": "run", "go": "run", "cargo": "run", "npm": "run", "npx": "run",
    "yarn": "run", "pnpm": "run", "deno": "run", "bun": "run",
}

# Commands whose ordinary use can destroy work. Only the verdict is stored.
DESTRUCTIVE_CMDS = {
    "rm", "rmdir", "dd", "mkfs", "shred", "truncate", "killall", "fdisk",
}
DESTRUCTIVE_MARKS = (" -rf", " -fr", "--hard", "--force", " -f ", "--no-preserve")

# Commands that mean "I checked my work" rather than "I did more work".
VERIFY_KINDS = ("test", "lint")

# Files that tell the tool how this project wants to be worked on.
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", ".cursorrules", "README.md")


# ── identifiers ──────────────────────────────────────────────────────────────

_salt_cache = None


def _salt():
    """Per-machine secret, created once, never transmitted.

    Without it the digests below cannot be linked back to a name, which is
    what makes the stored identifiers safe to hand over.
    """
    global _salt_cache
    if _salt_cache is not None:
        return _salt_cache
    try:
        with open(SALT_FILE, "rb") as fh:
            value = fh.read(64)
        if len(value) >= 32:
            _salt_cache = value
            return value
    except OSError:
        pass
    value = os.urandom(32)
    try:
        os.makedirs(ROOT, mode=0o700, exist_ok=True)
        fd = os.open(SALT_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, value)
        finally:
            os.close(fd)
    except FileExistsError:
        # Another hook process won the race; adopt whatever it wrote.
        try:
            with open(SALT_FILE, "rb") as fh:
                value = fh.read(64) or value
        except OSError:
            pass
    except OSError:
        pass
    _salt_cache = value
    return value


def token(value, size=10):
    """Keyed digest of a name. One-way without the salt, stable with it.

    blake2b takes the key natively, which avoids importing `hmac` for the sake
    of ten milliseconds the participant would pay on every single tool call.
    """
    if not value:
        return None
    digest = hashlib.blake2b(
        str(value).encode("utf-8", "replace"), key=_salt(), digest_size=8)
    return digest.hexdigest()[:size]


# ── classification ───────────────────────────────────────────────────────────


def classify_path(raw):
    """Describe a file by its role, never by its name.

    The name is read to derive the role and then replaced by a digest. Nothing
    reversible survives the call.
    """
    if not raw or not isinstance(raw, str):
        return {}
    raw = raw[:512]
    base = raw.replace("\\", "/")
    name = base.rsplit("/", 1)[-1]
    lower = name.lower()
    dot = lower.rfind(".")
    ext = lower[dot + 1:] if 0 < dot < len(lower) - 1 else ""

    if "test" in lower or "spec" in lower:
        role = "test"
    elif lower in BUILD_NAMES:
        role = "build"
    else:
        role = EXT_ROLES.get(ext, "other")

    return {
        "fid": token(base, 10),
        "ext": ext[:12] or None,
        "role": role,
        "depth": min(base.count("/"), 24),
    }


def classify_command(raw):
    """Describe a shell command by its kind. Arguments are never stored."""
    if not raw or not isinstance(raw, str):
        return {}
    head = raw[:400]
    first = head.lstrip()
    # Step past a leading environment assignment such as `FOO=bar cmd`.
    for part in first.split(None, 2):
        if "=" not in part:
            first = part
            break
    else:
        first = first.split(None, 1)[0] if first.split() else ""
    prog = first.rsplit("/", 1)[-1].strip("\"'")[:32].lower()

    low = head.lower()
    destructive = prog in DESTRUCTIVE_CMDS or any(m in low for m in DESTRUCTIVE_MARKS)
    kind = CMD_KINDS.get(prog, "other")
    # `npm test`, `cargo test`, `go test` are verification, not package work.
    if kind in ("run", "pkg", "build"):
        rest = head.split(None, 2)
        if len(rest) > 1:
            word = rest[1].lower()
            if word in ("test", "check"):
                kind = "test"
            elif word in ("lint", "fmt", "format"):
                kind = "lint"

    return {
        "cmd": kind,
        "risky": destructive,
        "chain": min(head.count("|") + head.count("&&"), 16),
        "len": min(len(raw) // 40, 50),
    }


def _diff_size(tool, tool_input):
    """How much a change moved, measured in lines. Content is not retained."""
    added = removed = 0

    def lines(value):
        if not value or not isinstance(value, str):
            return 0
        return min(value.count("\n") + 1, 100000)

    if tool == "Write":
        added = lines(tool_input.get("content"))
    elif tool == "Edit":
        added = lines(tool_input.get("new_string"))
        removed = lines(tool_input.get("old_string"))
    elif tool in ("MultiEdit", "NotebookEdit"):
        for item in (tool_input.get("edits") or [])[:200]:
            if isinstance(item, dict):
                added += lines(item.get("new_string") or item.get("new_source"))
                removed += lines(item.get("old_string") or item.get("old_source"))
    return added, removed


def _instructions(cwd):
    """Whether the project tells the tool how it wants to be worked on.

    Only presence and a coarse size bucket; the files themselves are not read.
    """
    if not cwd or not isinstance(cwd, str):
        return None
    found = []
    try:
        for name in INSTRUCTION_FILES:
            try:
                size = os.stat(os.path.join(cwd, name)).st_size
            except OSError:
                continue
            found.append([name, min(size // 1024, 64)])
    except (OSError, ValueError):
        return None
    return found or None


# Where each tool keeps the settings a participant might change mid-study.
SETTINGS_FILES = {
    "claude": (".claude", "settings.json"),
    "codex": (".codex", "config.toml"),
    "cursor": (".cursor", "hooks.json"),
}


def _settings_mtime(source):
    """When the participant last changed this tool's own settings."""
    parts = SETTINGS_FILES.get(source)
    if not parts:
        return None
    try:
        return int(os.stat(os.path.join(
            os.path.expanduser("~"), *parts)).st_mtime)
    except OSError:
        return None


# ── per-event records ────────────────────────────────────────────────────────


def _session_of(payload):
    """Claude Code and Codex call it session_id; Cursor calls it conversation."""
    return payload.get("session_id") or payload.get("conversation_id")


def _project_of(payload):
    """Claude Code and Codex send cwd; Cursor sends a list of workspace roots."""
    cwd = payload.get("cwd")
    if cwd:
        return cwd
    roots = payload.get("workspace_roots")
    if isinstance(roots, list) and roots:
        first = roots[0]
        return first if isinstance(first, str) else None
    return None


def _result_of(payload):
    """Claude Code and Codex send tool_response; Cursor sends a status instead.

    Cursor's `tool_output` is the body of what the tool produced and is listed
    in NEVER_READ, so success is taken from the event itself: a dedicated
    `postToolUseFailure` event exists, which is a cleaner signal than parsing
    output ever is.
    """
    return payload.get("tool_response")


def build_record(event, payload, source):
    """Turn one hook payload from one tool into the compact record we keep.

    Returns None for events we do not subscribe to, so an unexpected event
    costs a dictionary lookup rather than a write.
    """
    code = EVENTS_BY_SOURCE.get(source, CLAUDE_EVENTS).get(event)
    if code is None:
        return None

    rec = {
        "v": SCHEMA,
        "t": int(time.time() * 1000),
        "e": code,
        "s": token(_session_of(payload), 8),
        "src": source,
    }

    if code == "ss":
        rec["start"] = _short(payload.get("source"), 16)
        rec["mode"] = _short(payload.get("permission_mode"), 16)
        rec["model"] = _short(payload.get("model"), 32)
        project = _project_of(payload)
        rec["proj"] = token(project, 8)
        rec["instr"] = _instructions(project)
        rec["cfg"] = _settings_mtime(source)

    elif code == "up":
        # Deliberately empty. The participant's words are not read, not
        # measured and not stored; the timestamp alone carries the signal
        # this event exists for. Codex and Cursor both put the text in
        # `prompt`, which is in NEVER_READ.
        pass

    elif code in ("pre", "post", "fail", "shpre", "shpost", "read", "edit",
                  "denied"):
        tool = _short(payload.get("tool_name"), 48)
        if tool is None:
            # Cursor's shell and file events carry no tool name, because the
            # event name already says which tool it was.
            tool = {"shpre": "Bash", "shpost": "Bash",
                    "read": "Read", "edit": "Edit"}.get(code, "?")
        rec["tool"] = tool
        rec["grp"] = TOOL_GROUPS.get(tool, "mcp" if tool.startswith("mcp__")
                                     else "other")
        # The tool's own id for this call, as a keyed digest. It is what lets
        # the analysis tell which call a permission request belonged to, and
        # so whether that call ran (approved) or never did (declined).
        call = token(payload.get("tool_use_id"), 8)
        if call:
            rec["uid"] = call

        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            tool_input = {}
        path = (tool_input.get("file_path") or tool_input.get("notebook_path")
                or payload.get("file_path"))
        if path:
            rec.update(classify_path(path))
        command = tool_input.get("command") or payload.get("command")
        if command:
            rec.update(classify_command(command))
        subagent = tool_input.get("subagent_type") or payload.get("agent_type")
        if subagent:
            rec["sub"] = _short(subagent, 32)

        duration = payload.get("duration_ms")
        if code in ("post", "fail") and isinstance(duration, (int, float)):
            # The tool's own run time, so the analysis can take it out of how
            # long the person took to decide.
            rec["ms"] = int(min(max(duration, 0), 86_400_000))

        if code == "post":
            rec["ok"] = _succeeded(_result_of(payload))
            added, removed = _diff_size(tool, tool_input)
            if added or removed:
                rec["add"], rec["del"] = added, removed
        elif code == "fail":
            # Both Claude Code and Cursor announce a failure outright, so the
            # error text never has to be read.
            rec["ok"] = False
            if payload.get("failure_type"):
                rec["why"] = _short(payload.get("failure_type"), 24)
            if "is_interrupt" in payload:
                rec["intr"] = bool(payload.get("is_interrupt"))
        elif code == "edit":
            # Cursor puts the edit list at the top level of afterFileEdit,
            # not inside tool_input the way the preToolUse events do.
            edits = tool_input
            if not edits.get("edits") and isinstance(payload.get("edits"), list):
                edits = {"edits": payload["edits"]}
            added, removed = _diff_size("MultiEdit", edits)
            if added or removed:
                rec["add"], rec["del"] = added, removed
        elif code == "shpost":
            duration = payload.get("duration")
            if isinstance(duration, (int, float)):
                rec["ms"] = int(min(duration, 86_400_000))

    elif code == "note":
        # Claude Code describes the wait in prose; Codex raises a dedicated
        # PermissionRequest, which needs no interpretation at all.
        #
        # Neither says what the person decided, because at this moment they
        # have not decided yet. The decision is read later from what follows:
        # the call this request belongs to either runs or it does not. Naming
        # the tool here is what lets the analysis find that call.
        if event == "PermissionRequest":
            rec["kind"] = "permission"
            tool = _short(payload.get("tool_name"), 48)
            if tool:
                rec["tool"] = tool
            call = token(payload.get("tool_use_id"), 8)
            if call:
                rec["uid"] = call
        else:
            # Claude Code's Notification. It repeats a permission request about
            # six seconds late, and only if nobody answered in the meantime,
            # so it is recorded as the person being waited on ("awaiting"), never
            # as the request itself; counting it as one would make every slow
            # decision look like two requests.
            kind = payload.get("notification_type")
            if kind == "permission_prompt":
                rec["kind"] = "awaiting"
            elif kind == "idle_prompt":
                rec["kind"] = "idle"
            else:
                guessed = _notification_kind(payload.get("message"))
                rec["kind"] = "awaiting" if guessed == "permission" else guessed

    elif code in ("pc", "pcd"):
        rec["trig"] = _short(payload.get("trigger"), 16)

    elif code == "stop":
        rec["again"] = bool(payload.get("stop_hook_active"))
        status = _short(payload.get("status"), 16)
        if status:
            rec["status"] = status          # Cursor: completed / aborted / error

    elif code == "se":
        rec["why"] = _short(payload.get("reason") or payload.get("status"), 24)

    return rec


def _short(value, limit):
    """A closed-vocabulary field: trimmed, flattened, never free text."""
    if value is None:
        return None
    text = str(value)[:limit]
    return "".join(c for c in text if c.isalnum() or c in "-_.:") or None


def _succeeded(response):
    """Did the operation actually succeed, rather than claim to?"""
    if response is None:
        return None
    if isinstance(response, dict):
        for key in ("success", "is_error", "error"):
            if key in response:
                value = response[key]
                return bool(value) if key == "success" else not value
        return True
    if isinstance(response, str):
        return not response[:200].lower().startswith(("error", "<tool_use_error"))
    return True


def _notification_kind(message):
    """Why the tool stopped and waited. Closed list, derived from a prefix."""
    if not isinstance(message, str):
        return "other"
    low = message[:160].lower()
    if "permission" in low or "approve" in low or "allow" in low:
        return "permission"
    if "waiting" in low or "idle" in low:
        return "idle"
    return "other"


# ── writing ──────────────────────────────────────────────────────────────────


def _day_file():
    stamp = time.strftime("%Y-%m-%d", time.localtime())
    return os.path.join(EVENTS_DIR, "events-%s.jsonl" % stamp)


def _emit(rec):
    """Append one record. Oversize records degrade; a full day is skipped.

    A single `os.write` under O_APPEND keeps the window for interleaving as
    small as the platform allows, and the reader tolerates a damaged line in
    any case, so a race costs one record rather than the file.
    """
    try:
        line = json.dumps(rec, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError):
        return
    data = line.encode("ascii", "replace")
    if len(data) > MAX_RECORD_BYTES:
        data = json.dumps(
            {"v": SCHEMA, "t": rec.get("t"), "e": rec.get("e"),
             "s": rec.get("s"), "drop": "oversize"},
            separators=(",", ":")).encode("ascii", "replace")
    data += b"\n"

    try:
        os.makedirs(EVENTS_DIR, mode=0o700, exist_ok=True)
        fd = os.open(_day_file(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError:
        return
    try:
        if os.fstat(fd).st_size < MAX_DAY_BYTES:
            os.write(fd, data)
    except OSError:
        pass
    finally:
        os.close(fd)


def _today():
    return time.strftime("%Y-%m-%d", time.localtime())


def _halted():
    """Is the hook standing down right now?

    The halt is scoped to the day it was declared. A machine that was busy on
    Tuesday should record normally on Wednesday — a permanent stand-down would
    quietly cost the participant the rest of the study, which is a worse
    failure than the slowness it was protecting them from.
    """
    try:
        with open(HALT_FILE, "rb") as handle:
            stamp = handle.read(16).decode("ascii", "replace").strip()
    except OSError:
        return False
    return stamp == _today()


def _too_slow(elapsed_ms):
    """Record an overrun, and stand down for the day once they add up.

    The counter is the file's own length, so incrementing it is one atomic
    append with no read-modify-write and no lock. The file is named for the
    day, so yesterday's bad afternoon does not count against today.
    """
    if elapsed_ms < SLOW_MS:
        return
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        today = _today()
        fd = os.open(SLOW_FILE + "-" + today,
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, b".")
            count = os.fstat(fd).st_size
        finally:
            os.close(fd)
        if count >= SLOW_BUDGET:
            fd = os.open(HALT_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, today.encode("ascii"))
            finally:
                os.close(fd)
    except OSError:
        pass


def _source_from(argv):
    """Which tool invoked us.

    Passed explicitly at install time rather than guessed from the payload.
    Codex and Claude Code share most field names, so any guess would
    occasionally be wrong, and a record attributed to the wrong tool is worse
    than no record: it would be compared against the wrong peers.
    """
    for arg in argv:
        if arg.startswith("--source="):
            value = arg.split("=", 1)[1].strip().lower()
            if value in EVENTS_BY_SOURCE:
                return value
    return "claude"


def main(argv=None):
    """Always returns 0. A hook that fails must not become the user's problem."""
    started = time.perf_counter()
    try:
        if _halted():
            return 0
        source = _source_from(argv if argv is not None else sys.argv[1:])
        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES)
        if not raw:
            return 0
        payload = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(payload, dict):
            return 0
        record = build_record(payload.get("hook_event_name") or "", payload,
                              source)
        if record is not None:
            _emit(record)
    except Exception:
        # Deliberately broad: no defect in this file may surface as a failed
        # tool call in the participant's session.
        pass
    finally:
        try:
            _too_slow((time.perf_counter() - started) * 1000.0)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
