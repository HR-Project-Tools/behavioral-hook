"""The six families of measurement the report describes.

Everything is computed in one streaming pass with bounded accumulators: a
counter, a running mean, a ratio or a fixed histogram. No list of samples is
ever kept, so memory does not grow with the size of the event store.

Each metric names the question it answers. A metric with fewer than
`MIN_OBSERVATIONS` samples is still reported, but marked low-confidence, so a
thin dataset reads as thin rather than as a confident wrong number.
"""

from . import config
from .ingest import Ratio, Stats, Tally, read_all

VERIFY_KINDS = ("test", "lint")
IDLE_BUCKETS = [2, 10, 60, 300, 1800]          # seconds
PAUSE_BUCKETS = [1, 3, 10, 30, 120]            # seconds


class _Session:
    """What we must remember about one session to read the next event."""

    __slots__ = ("start", "last", "last_stop", "pending", "note_t", "note_kind",
                 "writes", "reads_before_write", "first_verify", "edit_open",
                 "ep_start", "ep_edit", "ep_verify", "turn_start", "mode",
                 "last_fail")

    def __init__(self, t):
        self.start = t
        self.last = t
        self.last_stop = None
        self.pending = None          # a PreToolUse awaiting its outcome
        self.note_t = None
        self.note_kind = None
        self.writes = 0
        self.reads_before_write = 0
        self.first_verify = None
        self.edit_open = False       # an edit with no verification since
        self.ep_start = t
        self.ep_edit = False
        self.ep_verify = False
        self.turn_start = None
        self.mode = None
        self.last_fail = None        # (tool, fid) of the most recent failure


class Analysis:
    """Accumulates every metric; `feed` is called once per record."""

    def __init__(self):
        # 1 - timing
        self.pause_after_stop = Stats(PAUSE_BUCKETS)
        self.pause_per_line = Stats()
        self.glance = Ratio()
        self.permission_latency = Stats()
        self.human_wait = Stats()
        self.time_to_first_verify = Stats()
        self.turn_duration = Stats()
        self.episode_duration = Stats()
        self.idle_gaps = Stats(IDLE_BUCKETS)

        # 2 - decision and real outcome
        self.permission_approved = Ratio()
        self.approval_kind = Tally()
        self.mode_changes = 0
        self.exit_ok = Ratio()
        self.tool_errors = Ratio()
        self.repeat_on_error = Ratio()
        self.interrupts = 0

        # 3 - ordering
        self.verify_before_continue = Ratio()
        self.review_before_first_edit = Stats()
        self.explore_ops = 0
        self.write_ops = 0
        self.verify_coverage = Ratio()

        # 4 - environment and session cycle
        self.has_instructions = Ratio()
        self.compact_kind = Tally()
        self.start_kind = Tally()
        self.end_reason = Tally()
        self.settings_seen = set()
        self.mcp_servers = Tally()
        self.subagent_calls = 0
        self.model_mix = Tally()

        # 5 - volume and size
        self.by_tool = Tally()
        self.lines_added = 0
        self.lines_removed = 0
        self.file_roles = Tally()
        self.command_kinds = Tally()
        self.files_touched = Tally()
        self.projects = Tally()
        self.risky_commands = Ratio()

        # bookkeeping
        self.sessions = {}
        self.session_count = 0
        self.evicted = 0
        self.first_t = None
        self.last_t = None
        self.days = set()

    # ── per-record ───────────────────────────────────────────────────────────

    def feed(self, rec):
        t = rec.get("t")
        if not isinstance(t, (int, float)):
            return
        code = rec.get("e")
        sid = rec.get("s") or "~none"

        if self.first_t is None or t < self.first_t:
            self.first_t = t
        if self.last_t is None or t > self.last_t:
            self.last_t = t
        self.days.add(int(t // 86_400_000))

        session = self._session(sid, t)
        gap_s = (t - session.last) / 1000.0
        if gap_s >= 0:
            self.idle_gaps.add(gap_s)
            if gap_s > config.EPISODE_GAP_S:
                self._close_episode(session, session.last)
                session.ep_start, session.ep_edit, session.ep_verify = t, False, False

        handler = getattr(self, "_on_" + code, None)
        if handler is not None:
            handler(session, rec, t)
        session.last = t

    def _session(self, sid, t):
        session = self.sessions.get(sid)
        if session is None:
            if len(self.sessions) >= config.MAX_SESSIONS:
                oldest = next(iter(self.sessions))
                self._close_episode(self.sessions.pop(oldest), t)
                self.evicted += 1
            session = self.sessions[sid] = _Session(t)
            self.session_count += 1
        return session

    def _close_episode(self, session, end_t):
        length = (end_t - session.ep_start) / 1000.0
        if length > 0:
            self.episode_duration.add(length / 60.0)
        if session.ep_edit:
            self.verify_coverage.add(session.ep_verify)

    # ── event handlers ───────────────────────────────────────────────────────

    def _on_ss(self, session, rec, t):
        self.start_kind.add(rec.get("src") or "unknown")
        self.has_instructions.add(bool(rec.get("instr")))
        if rec.get("model"):
            self.model_mix.add(rec["model"])
        if rec.get("proj"):
            self.projects.add(rec["proj"])
        if rec.get("cfg") is not None:
            self.settings_seen.add(rec["cfg"])
        session.mode = rec.get("mode")

    def _on_up(self, session, rec, t):
        session.turn_start = t
        self._resolve_pause(session, t)

    def _on_pre(self, session, rec, t):
        self._resolve_pause(session, t)
        # A pending request that never reached PostToolUse was refused.
        if session.pending is not None:
            self._settle_permission(session, approved=False)
        session.pending = (t, rec.get("tool"), rec.get("fid"))

    def _on_post(self, session, rec, t):
        if session.pending is not None:
            self._settle_permission(session, approved=True)

        tool = rec.get("tool") or "?"
        group = rec.get("grp") or "other"
        self.by_tool.add(tool)
        if tool.startswith("mcp__"):
            parts = tool.split("__")
            if len(parts) > 1:
                self.mcp_servers.add(parts[1][:40])
        if rec.get("sub"):
            self.subagent_calls += 1

        ok = rec.get("ok")
        if ok is not None:
            self.exit_ok.add(bool(ok))
            self.tool_errors.add(not ok)
            target = (tool, rec.get("fid"))
            if not ok:
                self.repeat_on_error.add(session.last_fail == target)
                session.last_fail = target
            elif session.last_fail == target:
                session.last_fail = None

        if rec.get("role"):
            self.file_roles.add(rec["role"])
        if rec.get("fid"):
            self.files_touched.add(rec["fid"])

        kind = rec.get("cmd")
        if kind:
            self.command_kinds.add(kind)
            self.risky_commands.add(bool(rec.get("risky")))

        if group == "explore":
            self.explore_ops += 1
            if session.writes == 0:
                session.reads_before_write += 1
        elif group == "write":
            self.write_ops += 1
            if session.writes == 0:
                self.review_before_first_edit.add(session.reads_before_write)
            session.writes += 1
            session.edit_open = True
            session.ep_edit = True

        added, removed = rec.get("add") or 0, rec.get("del") or 0
        if added or removed:
            self.lines_added += added
            self.lines_removed += removed
            if session.last_stop is not None:
                pause = (t - session.last_stop) / 1000.0
                if 0 < pause <= config.MAX_REVIEW_PAUSE_S:
                    self.pause_per_line.add(pause / max(added + removed, 1))

        verifying = kind in VERIFY_KINDS
        if verifying:
            session.ep_verify = True
            if session.first_verify is None:
                session.first_verify = t
                self.time_to_first_verify.add((t - session.start) / 1000.0)
            if session.edit_open:
                self.verify_before_continue.add(True)
                session.edit_open = False
        elif group == "write" and session.edit_open and session.writes > 1:
            # A second edit arrived with no verification between the two.
            self.verify_before_continue.add(False)

    def _on_note(self, session, rec, t):
        session.note_t = t
        session.note_kind = rec.get("kind")

    def _on_pc(self, session, rec, t):
        self.compact_kind.add(rec.get("trig") or "unknown")

    def _on_stop(self, session, rec, t):
        session.last_stop = t
        if rec.get("again"):
            self.interrupts += 1
        if session.turn_start is not None:
            length = (t - session.turn_start) / 1000.0
            if 0 < length <= 6 * 3600:
                self.turn_duration.add(length)
            session.turn_start = None

    def _on_sub(self, session, rec, t):
        pass

    def _on_se(self, session, rec, t):
        self.end_reason.add(rec.get("why") or "unknown")
        self._close_episode(session, t)
        session.ep_start, session.ep_edit, session.ep_verify = t, False, False

    # ── shared derivations ───────────────────────────────────────────────────

    def _resolve_pause(self, session, t):
        """Close out the two pauses that end when the human acts again."""
        if session.last_stop is not None:
            pause = (t - session.last_stop) / 1000.0
            if 0 < pause <= config.MAX_REVIEW_PAUSE_S:
                self.pause_after_stop.add(pause)
                self.glance.add(pause < config.GLANCE_S)
            session.last_stop = None
        if session.note_t is not None:
            waited = (t - session.note_t) / 1000.0
            if 0 < waited <= config.MAX_REVIEW_PAUSE_S:
                self.human_wait.add(waited)
                if session.note_kind == "permission":
                    self.permission_latency.add(waited)
            session.note_t = session.note_kind = None

    def _settle_permission(self, session, approved):
        start, tool, _fid = session.pending
        session.pending = None
        if session.note_kind == "permission" or session.note_t is not None:
            self.permission_approved.add(approved)
            self.approval_kind.add("approved" if approved else "declined")

    def finish(self):
        for session in self.sessions.values():
            self._close_episode(session, session.last)
        self.sessions.clear()


# ── presentation ─────────────────────────────────────────────────────────────


def _metric(key, title, question, value, unit, n=None, note=None):
    """One reported number, carrying the question it answers and its support."""
    return {
        "key": key, "title": title, "question": question,
        "value": value, "unit": unit, "n": n, "note": note,
        "thin": n is not None and n < config.MIN_OBSERVATIONS,
    }


def _stat(key, title, question, stats, unit, note=None):
    return _metric(key, title, question, stats.mean, unit, stats.n, note)


def _ratio(key, title, question, ratio, note=None):
    return _metric(key, title, question, ratio.value, "share", ratio.n, note)


def _tally(key, title, question, tally, note=None):
    ordered = dict(sorted(tally.items(), key=lambda kv: -kv[1])[:12])
    return _metric(key, title, question, ordered, "tally",
                   sum(tally.values()), note)


def categories(a):
    """The six families, in the order the specification presents them."""
    return [
        {
            "key": "timing",
            "title": "Timing",
            "purpose": "Measures the intervals between events. These show "
                       "whether the developer paused over an output or moved "
                       "straight past it, and how long a decision took.",
            "items": [
                _stat("pause_after_stop", "Pause after the tool finishes",
                      "Once the tool stopped, how long did the developer wait?",
                      a.pause_after_stop, "seconds"),
                _stat("pause_per_line", "Pause per changed line",
                      "How much review time was spent per line of change?",
                      a.pause_per_line, "seconds"),
                _ratio("glance_rate", "Glance rate",
                       "What share of pauses were shorter than two seconds?",
                       a.glance),
                _stat("permission_latency", "Permission decision latency",
                      "From the permission request to the answer, how long?",
                      a.permission_latency, "seconds"),
                _stat("human_wait", "Tool waiting on a human",
                      "How long did the tool sit idle waiting for an answer?",
                      a.human_wait, "seconds"),
                _stat("time_to_first_verify", "Time to first verification",
                      "From the start of a session to the first test or check?",
                      a.time_to_first_verify, "seconds"),
                _stat("turn_duration", "Turn duration",
                      "From submitting a request to the tool finishing?",
                      a.turn_duration, "seconds"),
                _stat("episode_duration", "Work-unit duration",
                      "How long does one stretch of uninterrupted work last?",
                      a.episode_duration, "minutes"),
                _metric("idle_distribution", "Idle-gap distribution",
                        "What shape do the gaps between events have?",
                        _histogram(a.idle_gaps, IDLE_BUCKETS, "s"),
                        "histogram", a.idle_gaps.n),
            ],
        },
        {
            "key": "decision",
            "title": "Decisions and real outcomes",
            "purpose": "Records what actually happened rather than what was "
                       "reported: how the developer answered permission "
                       "requests, and whether each operation truly succeeded.",
            "items": [
                _ratio("permission_approve_rate", "Permission approval rate",
                       "What share of permission requests were approved?",
                       a.permission_approved),
                _tally("approval_kind", "Permission outcomes",
                       "How are permission decisions distributed?",
                       a.approval_kind),
                _metric("mode_changes", "Permission-mode changes",
                        "How often did the developer change the tool's latitude?",
                        a.mode_changes, "count"),
                _ratio("real_exit_ok", "Real exit status",
                       "What share of operations genuinely succeeded?",
                       a.exit_ok),
                _ratio("tool_error_rate", "Tool error rate",
                       "What share of operations ended in an error?",
                       a.tool_errors),
                _ratio("repeat_on_error", "Repeat on the same failure",
                       "After a failure, how often was the same thing retried "
                       "on the same target?", a.repeat_on_error),
                _metric("user_interrupt", "Developer interruptions",
                        "How often did the developer cut the run short?",
                        a.interrupts, "count"),
            ],
        },
        {
            "key": "order",
            "title": "Event ordering",
            "purpose": "Keeps each action's place in the sequence. A test that "
                       "ran and a test that ran *before moving on* are two "
                       "different behaviours.",
            "items": [
                _ratio("verify_before_continue", "Verification before continuing",
                       "After a change, did a test run before the next change?",
                       a.verify_before_continue),
                _stat("review_before_first_edit", "Reading before the first edit",
                      "How many files were read before the first change?",
                      a.review_before_first_edit, "count"),
                _metric("understand_to_write", "Reading-to-writing ratio",
                        "How many read operations per write operation?",
                        (a.explore_ops / a.write_ops) if a.write_ops else None,
                        "ratio", a.explore_ops + a.write_ops),
                _ratio("verify_coverage", "Verification coverage",
                       "What share of work units that changed code were also "
                       "tested?", a.verify_coverage),
            ],
        },
        {
            "key": "environment",
            "title": "Working environment and session cycle",
            "purpose": "The state of the environment the work happens in: "
                       "whether a project instruction file exists, how "
                       "sessions begin and end, and whether settings changed "
                       "mid-stream.",
            "items": [
                _ratio("instruction_file", "Project instruction file",
                       "What share of sessions began in a project that has one?",
                       a.has_instructions),
                _tally("compact_kind", "Compaction trigger",
                       "Was conversation compaction manual or automatic?",
                       a.compact_kind),
                _tally("session_start_kind", "Session start kind",
                       "Were sessions fresh starts or continuations?",
                       a.start_kind),
                _tally("session_end_reason", "Session end reason",
                       "How did sessions close?", a.end_reason),
                _metric("settings_changed", "Settings changes",
                        "How often did the tool's settings change during the "
                        "study?", max(len(a.settings_seen) - 1, 0), "count"),
                _tally("mcp_servers", "Active MCP servers",
                       "Which external extensions were used?", a.mcp_servers),
                _metric("subagent_delegation", "Subagent delegation",
                        "How often was work handed to a subagent?",
                        a.subagent_calls, "count"),
                _tally("model_mix", "Model and effort mix",
                       "Which models did the work run on?", a.model_mix),
            ],
        },
        {
            "key": "volume",
            "title": "Volume and size",
            "purpose": "Counts the scale of the work: how many operations, how "
                       "large the changes, on what kinds of file, and at what "
                       "cost.",
            "items": [
                _tally("tool_calls", "Calls by tool",
                       "Which tools carried the work?", a.by_tool),
                _metric("lines_changed", "Lines added and removed",
                        "How much code moved in total?",
                        {"added": a.lines_added, "removed": a.lines_removed},
                        "pair", a.lines_added + a.lines_removed),
                _tally("file_roles", "File-role mix",
                       "What kinds of file did the work concentrate on?",
                       a.file_roles),
                _tally("command_kinds", "Command-kind distribution",
                       "What kind of shell commands were run?",
                       a.command_kinds),
                _metric("token_cost", "Token and cost consumption",
                        "What did each unit of work cost?", None, "unavailable",
                        None,
                        "The coding tool does not expose this to a hook; "
                        "computing it would require access to organisational "
                        "billing."),
                _metric("files_touched", "Distinct files touched",
                        "How many distinct files were involved?",
                        len(a.files_touched), "count"),
                _metric("project_span", "Project span",
                        "How many separate repositories did the work span?",
                        len(a.projects), "count"),
                _ratio("risky_command_share", "Risky-command share",
                       "What share of commands were deletions or forced "
                       "rewrites?", a.risky_commands),
            ],
        },
        {
            "key": "method",
            "title": "Method properties",
            "purpose": "Properties that are not measurements but bear on how "
                       "far the results can be trusted: full coverage rather "
                       "than a sample, reproducible output, and continuous "
                       "recording.",
            "items": [
                _metric("coverage", "Full coverage",
                        "How many sessions entered the analysis?",
                        a.session_count, "count", None,
                        "Every session, not a sample."),
                _metric("deterministic", "Deterministic output",
                        "Does running it again give the same answer?", True,
                        "flag", None,
                        "No language model sits in the computation path; the "
                        "same input always produces the same output."),
                _metric("continuous", "Continuous recording",
                        "How many calendar days does the record cover?",
                        len(a.days), "count", None,
                        "Events are recorded as they happen, not "
                        "reconstructed afterwards."),
                _metric("unit_of_analysis", "Work-level unit of analysis",
                        "What is the unit of measurement?",
                        a.episode_duration.n, "count", None,
                        "Each unit is one stretch of uninterrupted work, not "
                        "a whole conversation."),
            ],
        },
    ]


def _histogram(stats, edges, unit):
    counts = stats.histogram() or []
    labels = ["< %g%s" % (edges[0], unit)]
    for lo, hi in zip(edges, edges[1:]):
        labels.append("%g-%g%s" % (lo, hi, unit))
    labels.append("> %g%s" % (edges[-1], unit))
    return dict(zip(labels, counts))


def analyse(events_dir=None, max_events=None):
    """Read the store once and return the full result, with its own caveats."""
    records, report = read_all(events_dir, max_events)
    a = Analysis()
    for record in records:
        a.feed(record)
    a.finish()

    span_days = len(a.days)
    return {
        "schema": 1,
        "source": {
            "events_read": report["read"],
            "damaged_lines": report["damaged"],
            "oversize_lines": report["oversize"],
            "files": report["files"],
            "truncated": report["truncated"],
            "sessions_evicted": a.evicted,
        },
        "span": {
            "days": span_days,
            "first_ms": a.first_t,
            "last_ms": a.last_t,
            "sessions": a.session_count,
        },
        "categories": categories(a),
    }
