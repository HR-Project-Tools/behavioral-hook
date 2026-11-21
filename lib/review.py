"""The guard that stands between the event store and anything leaving it.

Nothing is sent automatically, so this is not the only line of defence — but
it is the one that does not depend on the participant reading carefully. Every
value in a bundle is inspected before the bundle is written.

Findings fall into two classes:

  blocked   Something that must never leave: a filesystem path, an address, a
            URL, or a run of free text. Any of these aborts the write.
  review    Something legitimate that is nevertheless a name from the
            participant's environment — an MCP server, a model, a tool. These
            are listed so the participant decides, rather than discovers.
"""

import os

MAX_VALUE_CHARS = 120

# Fields whose *contents* are Persian labels fixed in this repository. Their
# string values are ours, so they are not inspected. Nothing else is exempt —
# in particular `value` is NOT listed here, because a metric's value is
# precisely the data this guard exists to examine.
LABEL_KEYS = frozenset((
    "title", "question", "purpose", "note", "unit", "key", "schema",
))

# Key *names* this repository writes. They are skipped when deciding whether a
# key is a name from the participant's machine, but their values are still
# walked and inspected.
STRUCTURAL_KEYS = frozenset((
    "value", "items", "categories", "n", "thin", "span", "source",
    "days", "sessions", "first_ms", "last_ms", "events_read", "files",
    "damaged_lines", "oversize_lines", "truncated", "sessions_evicted",
    "added", "removed", "mean", "p90",
)) | LABEL_KEYS

# Values that are names from the environment: allowed, but always surfaced.
NAMED_KEYS = frozenset(("mcp_servers", "model_mix", "tool_calls"))

_HOME = os.path.expanduser("~")


def _suspect(text):
    """Why this string must not leave, or None if it may."""
    if "\n" in text or "\t" in text or "\r" in text:
        return "multi-line text"
    if len(text) > MAX_VALUE_CHARS:
        return "long string (%d characters)" % len(text)
    if "://" in text:
        return "web address"
    if "@" in text and "." in text:
        return "email address"
    if "/" in text or "\\" in text:
        # `mcp__server__tool` is the one legitimate separator-free exception;
        # a real separator means a path got through the classifier.
        return "file path"
    if _HOME and len(_HOME) > 6 and _HOME in text:
        return "home directory path"
    return None


def inspect(obj, trail="$", findings=None, named=None, context=None):
    """Walk a bundle and collect everything that must not, or should not, go.

    `context` carries the enclosing metric's `key` downward, because a tally's
    entries are dictionary *keys* — `{"Edit": 40}` — and only the metric they
    belong to says whether those keys are a closed vocabulary or names from
    the participant's machine.
    """
    if findings is None:
        findings, named = [], []
    if isinstance(obj, dict):
        own = obj.get("key")
        here = own if isinstance(own, str) else context
        for key, value in obj.items():
            if isinstance(key, str) and key not in STRUCTURAL_KEYS:
                reason = _suspect(key)
                if reason:
                    findings.append(
                        (trail + "." + key[:40], reason, key[:60]))
                elif here in NAMED_KEYS:
                    named.append((here, key[:60]))
            inspect(value, "%s.%s" % (trail, key), findings, named, here)
    elif isinstance(obj, (list, tuple)):
        for index, value in enumerate(obj[:500]):
            inspect(value, "%s[%d]" % (trail, index), findings, named, context)
    elif isinstance(obj, str):
        leaf = trail.rsplit(".", 1)[-1]
        if leaf in LABEL_KEYS:
            return findings, named
        reason = _suspect(obj)
        if reason:
            findings.append((trail, reason, obj[:60]))
        elif context in NAMED_KEYS:
            named.append((context, obj[:60]))
    return findings, named


def check(bundle):
    """Return `(blocked, named)` for a bundle about to be written.

    Our own category and metric labels are Persian prose fixed in this
    repository, never participant data, so `inspect` exempts them by key.
    Everything else had to survive `_suspect`.
    """
    return inspect(bundle)


def describe(bundle):
    """A plain-language account of what the bundle contains."""
    blocked, named = check(bundle)
    values = _count_values(bundle)
    return {
        "blocked": blocked,
        "named": named,
        "numbers": values["number"],
        "strings": values["string"],
        "flags": values["bool"],
        "safe": not blocked,
    }


def _count_values(obj, acc=None):
    if acc is None:
        acc = {"number": 0, "string": 0, "bool": 0}
    if isinstance(obj, dict):
        for value in obj.values():
            _count_values(value, acc)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            _count_values(value, acc)
    elif isinstance(obj, bool):
        acc["bool"] += 1
    elif isinstance(obj, (int, float)):
        acc["number"] += 1
    elif isinstance(obj, str):
        acc["string"] += 1
    return acc
