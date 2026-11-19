"""Commands the participant runs. Nothing here touches the network."""

import json
import os
import shutil
import sys
import time

import hook

from . import config, metrics, report, review

NAME_MAX = 40


def _say(*parts):
    print(*parts)


def _bundle_name(raw):
    """Output basename. Each participant's files are labelled `Hook_<name>`."""
    if not raw:
        raise ValueError("A name is required: ./wbt report --name <your-name>")
    cleaned = str(raw).strip().replace(" ", "_")
    if not (2 <= len(cleaned) <= NAME_MAX):
        raise ValueError("The name must be between 2 and %d characters." % NAME_MAX)
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    if not set(cleaned) <= allowed:
        raise ValueError(
            "The name may contain only English letters (a-z), digits, - and _. "
            "Persian letters are not accepted, e.g. use ali-rezaei.")
    return "Hook_" + cleaned


def _dir_bytes(path):
    total = 0
    try:
        for entry in os.scandir(path):
            if entry.is_file(follow_symlinks=False):
                total += entry.stat().st_size
    except OSError:
        pass
    return total


# ── commands ─────────────────────────────────────────────────────────────────


def cmd_status(args):
    """Is the hook recording, how much has it stored, and is it healthy?"""
    halted = hook._halted()
    today = hook._today()
    slow = 0
    try:
        slow = os.stat(config.SLOW_FILE + "-" + today).st_size
    except OSError:
        pass
    size = _dir_bytes(config.EVENTS_DIR)

    _say("Hook status")
    _say("─" * 40)
    _say("  Data directory      ", config.ROOT)
    _say("  Recording           ", "stood down" if halted else "active")
    _say("  Stored data         ", "%.1f KB" % (size / 1024))
    _say("  Slow runs today     ", "%d (budget %d)" % (slow, hook.SLOW_BUDGET))
    if halted:
        _say()
        _say("  The hook stood down today to protect your machine's")
        _say("  responsiveness. It resumes by itself tomorrow; to resume now:")
        _say("      ./wbt resume")
    return 0


def cmd_analyze(args):
    """Compute every metric and print a short summary."""
    started = time.perf_counter()
    result = metrics.analyse()
    elapsed = time.perf_counter() - started

    source, span = result["source"], result["span"]
    _say("Analysed in %.1fs" % elapsed)
    _say("─" * 40)
    _say("  Events read         ", source["events_read"])
    _say("  Unreadable lines    ", source["damaged_lines"])
    _say("  Sessions            ", span["sessions"])
    _say("  Days covered        ", span["days"])
    _say()
    for category in result["categories"]:
        ready = sum(1 for i in category["items"]
                    if i["value"] is not None and not i["thin"])
        _say("  %-34s %d of %d metrics ready"
             % (category["title"], ready, len(category["items"])))
    return 0


def cmd_report(args):
    """Write the participant's HTML and JSON pair, after the guard clears it."""
    try:
        name = _bundle_name(getattr(args, "name", None))
    except ValueError as exc:
        _say("Error:", exc)
        return 2

    result = metrics.analyse()
    blocked, named = review.check(result)
    if blocked:
        _say("Stopped: the bundle contains something that must not leave.")
        for trail, reason, sample in blocked[:20]:
            _say("   ", reason, "→", sample)
        _say()
        _say("This is a defect in the tool itself. Please report it and")
        _say("send nothing.")
        return 1

    os.makedirs(config.OUT_DIR, mode=0o700, exist_ok=True)
    html_path = os.path.join(config.OUT_DIR, name + ".html")
    json_path = os.path.join(config.OUT_DIR, name + ".json")

    _write(html_path, report.render(result, name))
    _write(json_path, json.dumps(result, ensure_ascii=False, indent=1))

    _say("Report written")
    _say("─" * 40)
    _say("  ", html_path)
    _say("  ", json_path)
    if named:
        _say()
        _say("  Names from your environment that appear in the output:")
        for key, value in sorted(set(named))[:20]:
            _say("    %-14s %s" % (key, value))
    _say()
    _say("  Before sending: open the HTML file, then run ./wbt review.")
    return 0


def cmd_review(args):
    """Show exactly what a bundle contains, in the participant's own terms."""
    result = metrics.analyse()
    summary = review.describe(result)

    _say("What would be sent")
    _say("─" * 40)
    _say("  Numbers             ", summary["numbers"])
    _say("  Text labels         ", summary["strings"])
    _say("  True/false values   ", summary["flags"])
    _say()
    _say("  Message text             none")
    _say("  File contents            none")
    _say("  File or project names    none (salted identifiers only)")
    _say("  Command arguments        none (category only)")
    _say()
    if summary["blocked"]:
        _say("  FAIL  Disallowed content found - send nothing:")
        for _trail, reason, sample in summary["blocked"][:20]:
            _say("     ", reason, "→", sample)
        return 1
    _say("  OK    No raw text, file path or personal identifier found.")
    if summary["named"]:
        _say()
        _say("  These names come from your environment. If any is")
        _say("  sensitive, do not send the bundle:")
        for key, value in sorted(set(summary["named"]))[:20]:
            _say("     %-14s %s" % (key, value))
    return 0


def cmd_purge(args):
    """Delete everything the hook has stored on this machine."""
    if not getattr(args, "yes", False):
        _say("This deletes every record stored locally:", config.ROOT)
        _say("To confirm: ./wbt purge --yes")
        return 2
    try:
        shutil.rmtree(config.ROOT)
    except FileNotFoundError:
        pass
    except OSError as exc:
        _say("Could not delete:", exc)
        return 1
    _say("All local data deleted.")
    return 0


def cmd_resume(args):
    """Clear the self-imposed halt after the machine has recovered."""
    removed = False
    targets = [config.HALT_FILE]
    try:
        for entry in os.scandir(config.STATE_DIR):
            if entry.name.startswith("slow-"):
                targets.append(entry.path)
    except OSError:
        pass
    for path in targets:
        try:
            os.remove(path)
            removed = True
        except OSError:
            pass
    _say("Recording resumed." if removed else "Recording was already active.")
    return 0


def _write(path, text):
    """Write a file only this user can read, replacing any earlier version."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


COMMANDS = {
    "status": (cmd_status, "whether recording is active and how much is stored"),
    "analyze": (cmd_analyze, "compute every metric and print a summary"),
    "report": (cmd_report, "write the HTML and JSON bundle under your name"),
    "review": (cmd_review, "show exactly what would be sent"),
    "resume": (cmd_resume, "resume recording after a stand-down"),
    "purge": (cmd_purge, "delete every record stored locally"),
}


class _Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    if not argv or argv[0] in ("-h", "--help", "help"):
        _say("Behavioural telemetry hook")
        _say()
        for name, (_fn, help_text) in COMMANDS.items():
            _say("  %-9s %s" % (name, help_text))
        _say("  %-9s %s" % ("codex", "start Codex with approval tracking and an automatic report"))
        return 0

    command = argv.pop(0)
    entry = COMMANDS.get(command)
    if entry is None:
        _say("Unknown command:", command)
        return 2

    args = _Args(name=None, yes=False)
    while argv:
        token = argv.pop(0)
        if token.startswith("--name="):
            # Both spellings are common; refusing `--name=ali` sent people
            # back to the guide for no reason.
            args.name = token[len("--name="):]
        elif token == "--name" and argv:
            args.name = argv.pop(0)
        elif token == "--yes":
            args.yes = True
        else:
            _say("Unknown option:", token)
            return 2
    try:
        return entry[0](args)
    except KeyboardInterrupt:
        return 130
