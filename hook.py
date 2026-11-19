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

# Tool name → the kind of step it is. The three tools name the same steps
# differently, so each tool's own names are listed:
#
#   Claude Code  Read Grep Glob Edit Write Bash Agent/Task TodoWrite ...
#   Codex        Bash (also unified exec), apply_patch, spawn_agent,
#                update_plan, view_image
#   Cursor       Shell Read Write Grep Delete Task, and MCP:<tool>
#
# A name missing from here is counted under "other", which silently drops it
# from every ordering metric — Codex's edits and Cursor's commands were both
# lost this way before their names were added.
TOOL_GROUPS = {
    "Read": "explore", "Glob": "explore", "Grep": "explore",
    "NotebookRead": "explore", "WebFetch": "explore", "WebSearch": "explore",
    "LS": "explore", "view_image": "explore",
    "Edit": "write", "Write": "write", "MultiEdit": "write",
    "NotebookEdit": "write", "apply_patch": "write", "Delete": "write",
    "Bash": "execute", "BashOutput": "execute", "KillShell": "execute",
    "Shell": "execute", "shell": "execute", "exec_command": "execute",
    "Task": "delegate", "Agent": "delegate", "spawn_agent": "delegate",
    "TodoWrite": "plan", "ExitPlanMode": "plan", "EnterPlanMode": "plan",
    "update_plan": "plan",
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
    "mjs": "code", "cjs": "code", "svelte": "code", "dart": "code",
    "lua": "code", "r": "code", "pl": "code", "ps1": "code", "bat": "code",
    "ex": "code", "exs": "code", "hs": "code", "clj": "code", "zig": "code",
    "ipynb": "code", "tf": "config", "hcl": "config", "xlsx": "data",
    "jsonl": "data", "pdf": "docs", "docx": "docs", "pptx": "docs",
    "png": "image", "jpg": "image", "jpeg": "image", "gif": "image",
    "webp": "image", "bmp": "image", "ico": "image", "tiff": "image",
    "heic": "image",
}

BUILD_NAMES = {
    "makefile", "dockerfile", "cmakelists.txt", "package.json", "cargo.toml",
    "pyproject.toml", "go.mod", "build.gradle", "pom.xml", "setup.py",
}

# Program name → the kind of work it represents. A command line is split into
# its parts first (`cd x && pytest -q` is two parts), so this is applied to
# every program in the line, not only to the first one.
CMD_KINDS = {
    "git": "vcs", "gh": "vcs", "hg": "vcs", "svn": "vcs",
    "pytest": "test", "py.test": "test", "tox": "test", "nox": "test",
    "jest": "test", "vitest": "test", "mocha": "test", "ava": "test",
    "karma": "test", "playwright": "test", "cypress": "test",
    "phpunit": "test", "rspec": "test", "ctest": "test", "nose2": "test",
    "ruff": "lint", "flake8": "lint", "eslint": "lint", "mypy": "lint",
    "black": "lint", "prettier": "lint", "clippy": "lint", "tsc": "lint",
    "shellcheck": "lint", "pylint": "lint", "pyright": "lint",
    "isort": "lint", "rubocop": "lint", "golangci-lint": "lint",
    "stylelint": "lint", "biome": "lint", "hadolint": "lint",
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
    "py": "run", "dotnet": "run", "swift": "run", "flutter": "run",
    "mix": "run", "rake": "run", "php": "run", "composer": "pkg",
    "gradlew": "build", "cmake": "build", "ninja": "build",
}

# Words that, as a subcommand or script name, mean "check the work":
# `npm test`, `go test`, `make check`, `npm run test:unit`, `cargo clippy`.
_TEST_WORDS = ("test", "tests", "spec", "check", "verify", "e2e", "t")
_LINT_WORDS = ("lint", "fmt", "format", "typecheck", "type-check", "vet",
               "clippy", "tsc", "mypy")
_BUILD_WORDS = ("build", "compile", "assemble", "package", "bundle")
_PKG_WORDS = ("install", "add", "ci", "remove", "uninstall", "update",
              "upgrade", "i")

# Python modules run with `-m`.
PY_MODULES = {
    "pytest": "test", "unittest": "test", "nose2": "test", "tox": "test",
    "nox": "test", "doctest": "test",
    "mypy": "lint", "ruff": "lint", "flake8": "lint", "pylint": "lint",
    "black": "lint", "isort": "lint", "pyright": "lint",
    "pip": "pkg", "build": "build", "http.server": "run",
}

# Words that only modify the program after them.
_WRAPPERS = ("sudo", "time", "nohup", "exec", "command", "env", "nice",
             "xargs", "caffeinate", "stdbuf")

# Tools that run another program: `npx jest`, `uv run pytest`.
_RUNNERS = ("npx", "pnpx", "bunx", "uvx", "pipx")
_RUN_SUBCOMMAND = ("uv", "poetry", "pipenv", "pdm", "hatch", "rye", "bundle",
                   "conda", "pixi")

# When one line holds several parts, the line is described by the part that
# says most about the work. Checking it outranks everything else, because a
# check hidden behind `cd` is still a check.
_CMD_PRIORITY = ("test", "lint", "build", "vcs", "pkg", "run", "net", "proc",
                 "search", "fs", "other", "shell")

# Commands whose ordinary use can destroy work. Only the verdict is stored.
DESTRUCTIVE_CMDS = {
    "rm", "rmdir", "dd", "mkfs", "shred", "truncate", "killall", "fdisk",
}
DESTRUCTIVE_MARKS = ("--no-preserve-root",)

# Commands that mean "I checked my work" rather than "I did more work".
VERIFY_KINDS = ("test", "lint")

# Files that tell the tool how this project wants to be worked on.
#
# README.md is not one of them: it is written for people, every tool reads it
# only incidentally, and counting it made nearly every project look
# instructed. Directories (.cursor/rules) count by presence.
INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md",
                     "AGENTS.md", "AGENTS.override.md", ".cursorrules",
                     ".cursor/rules", ".github/copilot-instructions.md")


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


def _segments(text):
    """Split a command line into its parts, respecting quotes.

    `&&`, `||`, `;`, `|`, `&` and newlines separate parts. A redirection such
    as `2>&1` does not. Anything after a heredoc marker is the heredoc's body,
    not commands, and is dropped. At most 32 parts are kept.
    """
    cut = text.find("<<")
    if cut >= 0:
        line_end = text.find("\n", cut)
        if line_end >= 0:
            text = text[:line_end]
    parts, current, quote, i, n = [], [], None, 0, len(text)
    while i < n and len(parts) < 32:
        c = text[i]
        if quote:
            current.append(c)
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < n:
                current.append(text[i + 1])
                i += 1
        elif c in "'\"":
            quote = c
            current.append(c)
        elif c == "&" and ((i and text[i - 1] in "<>")
                           or (i + 1 < n and text[i + 1] == ">")):
            current.append(c)                  # 2>&1, &>file
        elif c in ";\n|&":
            parts.append("".join(current))
            current = []
            if c in "|&" and i + 1 < n and text[i + 1] == c:
                i += 1
        elif c in "()`{}":
            current.append(" ")                # subshells and groups
        else:
            current.append(c)
        i += 1
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()][:32]


def _word_kind(word):
    """The kind a subcommand or script name implies, or None."""
    word = word.lower()
    head = word.split(":", 1)[0]               # npm run test:unit
    if head in _TEST_WORDS or head.startswith("test"):
        return "test"
    if head in _LINT_WORDS or head.startswith("lint"):
        return "lint"
    if head in _BUILD_WORDS:
        return "build"
    if head in _PKG_WORDS:
        return "pkg"
    return None


def _program_kind(words, depth=0):
    """Kind and destructiveness of one part, given as a list of words."""
    i = 0
    while i < len(words):
        w = words[i]
        if w in _WRAPPERS or (w.startswith("-") and i and words[i - 1] in _WRAPPERS):
            i += 1
            continue
        name = w.split("=", 1)[0]
        if "=" in w and name and name.replace("_", "").isalnum():
            i += 1                              # FOO=bar cmd
            continue
        break
    if i >= len(words):
        return "shell", False
    prog = words[i].strip("\"'").rsplit("/", 1)[-1].lower()[:32]
    args = [a.strip("\"'") for a in words[i + 1:i + 12]]
    plain = [a for a in args if not a.startswith("-")]
    sub = plain[0].lower() if plain else ""

    risky = prog in DESTRUCTIVE_CMDS
    if prog == "git":
        risky = ((sub == "reset" and "--hard" in args)
                 or (sub == "push" and ("-f" in args or "--force" in args
                                        or "--force-with-lease" in args))
                 or (sub == "clean" and any(a.startswith("-") and "f" in a
                                            for a in args))
                 or (sub == "branch" and "-D" in args)
                 or (sub in ("checkout", "restore") and "." in plain[1:]))
    elif prog == "find":
        risky = "-delete" in args
    if any(m in a for a in args for m in DESTRUCTIVE_MARKS):
        risky = True

    if depth < 2 and prog in ("bash", "sh", "zsh") and args and \
            args[0] in ("-c", "-lc", "-ic", "-lic"):
        inner = " ".join(words[i + 2:]).strip("\"'")
        found = classify_command(inner, depth + 1)
        return found.get("cmd", "shell"), found.get("risky", False)
    if depth < 2 and (prog in _RUNNERS or (prog in _RUN_SUBCOMMAND and sub in ("run", "exec"))):
        rest = args[args.index(sub) + 1:] if prog in _RUN_SUBCOMMAND else args
        rest = [a for a in rest if not a.startswith("-")]
        if rest:
            kind, inner_risky = _program_kind(rest, depth + 1)
            return kind, risky or inner_risky
        return "run", risky

    kind = CMD_KINDS.get(prog)
    if prog in ("python", "python3", "py") or prog.startswith("python3."):
        if "-m" in args:
            after = args[args.index("-m") + 1:]
            module = after[0].lower() if after else ""
            kind = PY_MODULES.get(module) or _word_kind(module) or "run"
        elif plain and "test" in plain[0].lower():
            kind = "test"                       # python tests/test_all.py
        else:
            kind = "run"
    elif prog in ("npm", "yarn", "pnpm", "bun", "deno"):
        script = plain[1] if sub in ("run", "run-script") and len(plain) > 1 else sub
        kind = _word_kind(script) or "run"
    elif prog in ("go", "cargo", "make", "mvn", "gradle", "gradlew", "dotnet",
                  "mix", "rake", "swift", "flutter", "bazel", "composer",
                  "php", "just", "task", "nx", "turbo", "ninja"):
        if prog == "php" and sub == "artisan" and len(plain) > 1:
            sub = plain[1].lower()
        kind = _word_kind(sub) or kind or "build"
    elif kind is None and "test" in prog:
        kind = "test"                           # ./run_tests.sh
    return kind or "other", risky


def classify_command(raw, depth=0):
    """Describe a shell command by its kind. Arguments are never stored.

    Agents rarely run a bare program. They write `cd repo && pytest -q`, or
    `source .venv/bin/activate; python -m pytest`, so reading only the first
    word classified almost every check as `cd`. The line is split into its
    parts, each part is classified, and the line takes the kind that says
    most about the work — a check anywhere in it makes it a check.
    """
    if isinstance(raw, list):
        # Some tools send argv as a list; `bash -lc "<script>"` is common.
        raw = " ".join(str(part) for part in raw[:64])
    if not raw or not isinstance(raw, str):
        return {}
    head = raw[:2000]
    kinds, risky = set(), False
    for part in _segments(head):
        kind, part_risky = _program_kind(part.split(), depth)
        kinds.add(kind)
        risky = risky or part_risky
    if not kinds:
        return {}
    kind = next(k for k in _CMD_PRIORITY + tuple(sorted(kinds)) if k in kinds)
    return {
        "cmd": kind,
        "risky": risky,
        "chain": min(head.count("|") + head.count("&&") + head.count(";"), 16),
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


def _patch_summary(patch):
    """Lines and first file of a Codex `apply_patch` call. Nothing is kept.

    Codex puts the whole patch in `tool_input.command`. Reading it as a shell
    command would classify patch text as a program (and a removed line that
    happens to contain `rm` as a destructive command), so it is read as a
    patch instead: `+`/`-` lines are counted, the first file header gives the
    file's role, and the text itself goes no further than this function.
    """
    if not isinstance(patch, str):
        return {}
    added = removed = files = 0
    first = None
    for line in patch[:1 << 20].split("\n")[:100000]:
        if line.startswith("*** "):
            for marker in ("*** Update File: ", "*** Add File: ",
                           "*** Delete File: "):
                if line.startswith(marker):
                    files += 1
                    if first is None:
                        first = line[len(marker):].strip()
        elif line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    out = classify_path(first) if first else {}
    out.update({"add": added, "del": removed, "files": min(files, 999)})
    return out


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
        rec["mode"] = _short(payload.get("permission_mode"), 48)
        # Brackets are kept: `claude-opus-4-8[1m]` is the 1M-context variant,
        # and stripping them produced `claude-opus-4-81m`, a model that does
        # not exist.
        rec["model"] = _short(payload.get("model"), 40, "[]")
        project = _project_of(payload)
        rec["proj"] = token(project, 8)
        rec["instr"] = _instructions(project)
        rec["cfg"] = _settings_mtime(source)

    elif code == "up":
        # The participant's words are not read, not measured and not stored;
        # Codex and Cursor both put the text in `prompt`, which is in
        # NEVER_READ. Only the permission mode is taken, once per message,
        # because it is what shows the person changing how much latitude the
        # tool has partway through a session.
        mode = _short(payload.get("permission_mode"), 48)
        if mode:
            rec["mode"] = mode

    elif code in ("pre", "post", "fail", "shpre", "shpost", "read", "edit",
                  "denied"):
        tool = _short(payload.get("tool_name"), 48)
        if tool is None:
            # Cursor's shell and file events carry no tool name, because the
            # event name already says which tool it was.
            tool = {"shpre": "Bash", "shpost": "Bash",
                    "read": "Read", "edit": "Edit"}.get(code, "?")
        server = _short(payload.get("mcp_server_name"), 40)
        if tool.startswith("MCP:"):
            # Cursor names MCP tools `MCP:<tool>`. Where it also says which
            # server, use the `mcp__<server>__<tool>` form the other two
            # tools use, so the three are counted alike.
            tool = ("mcp__%s__%s" % (server, tool[4:]))[:48] if server else tool
        rec["tool"] = tool
        rec["grp"] = TOOL_GROUPS.get(tool, "mcp" if tool.startswith(("mcp__", "MCP:"))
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
                or tool_input.get("path") or tool_input.get("target_file")
                or payload.get("file_path"))
        if path:
            rec.update(classify_path(path))
        command = tool_input.get("command") or payload.get("command")
        if tool == "apply_patch":
            patch = _patch_summary(command)
            if code != "post":
                patch.pop("add", None)
                patch.pop("del", None)
            rec.update(patch)
        elif command:
            rec.update(classify_command(command))
        subagent = tool_input.get("subagent_type") or payload.get("agent_type")
        if subagent:
            rec["sub"] = _short(subagent, 32)

        # Claude Code says duration_ms; Cursor says duration, also in ms.
        duration = payload.get("duration_ms")
        if duration is None:
            duration = payload.get("duration")
        if code in ("post", "fail") and isinstance(duration, (int, float)):
            # The tool's own run time, so the analysis can take it out of how
            # long the person took to decide.
            rec["ms"] = int(min(max(duration, 0), 86_400_000))

        if code == "post":
            if source == "cursor":
                # Cursor sends no tool_response, and reports failures through
                # postToolUseFailure, so a postToolUse is itself the success.
                # Reading tool_response here left every Cursor success
                # unrecorded and its success rate at 0%.
                rec["ok"] = True
            elif source == "codex" and tool in ("Bash", "shell", "exec_command"):
                rec["ok"] = _codex_shell_succeeded(_result_of(payload))
            else:
                rec["ok"] = _succeeded(_result_of(payload))
            # Cursor's own edits are counted from afterFileEdit, which carries
            # the edit list; counting them here as well would count twice.
            if source != "cursor" and tool != "apply_patch":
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

    if source == "codex" and code in ("pre", "post", "note", "stop", "int"):
        mode = _short(payload.get("permission_mode"), 48)
        if mode:
            rec["mode"] = mode

    return rec


def _short(value, limit, extra=""):
    """A closed-vocabulary field: trimmed, flattened, never free text."""
    if value is None:
        return None
    text = str(value)[:limit]
    keep = "-_.:" + extra
    return "".join(c for c in text if c.isalnum() or c in keep) or None


def _succeeded(response):
    """Did the operation actually succeed, rather than claim to?"""
    if response is None:
        return None
    if isinstance(response, dict):
        for key in ("exit_code", "exitCode"):
            if isinstance(response.get(key), int):
                return response[key] == 0
        for key in ("success", "is_error", "error"):
            if key in response:
                value = response[key]
                return bool(value) if key == "success" else not value
        return True
    if isinstance(response, str):
        return not response[:200].lower().startswith(("error", "<tool_use_error"))
    return True


def _codex_shell_succeeded(response):
    """Read the exit status from Codex's shell result, without retaining it."""
    if isinstance(response, dict):
        status = response.get("exit_code")
        if type(status) is int:
            return status == 0
        if any(key in response for key in ("success", "is_error", "error")):
            return _succeeded(response)
    if isinstance(response, str):
        header = response[:256]
        if header.startswith("<tool_use_error"):
            return False
        # Codex prefixes command output with its own execution metadata.
        line, _, header = header.partition("\n")
        if line.startswith("Chunk ID: "):
            line, _, header = header.partition("\n")
        if not line.startswith("Wall time: "):
            return None
        line, _, _ = header.partition("\n")
        for prefix in ("Process exited with code ", "Exit code: "):
            if not line.startswith(prefix):
                continue
            status = line[len(prefix):].strip()
            digits = status.removeprefix("-")
            if digits.isascii() and digits.isdigit():
                return int(status) == 0
    return None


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
