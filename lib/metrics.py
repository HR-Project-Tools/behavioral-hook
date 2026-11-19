"""The six families of measurement the report describes.

Everything is computed in one streaming pass with bounded accumulators: a
counter, a ratio, or a set of fixed bins from which a median is read. No list
of samples is ever kept, so memory does not grow with the size of the event
store. Timings are reported as medians, because they are heavily skewed and a
mean would describe the rare long pause rather than the usual one.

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

    __slots__ = ("start", "last", "last_stop", "calls", "note_t", "note_kind",
                 "writes", "reads_before_write", "first_verify", "edit_open",
                 "ep_start", "ep_edit", "ep_verify", "turn_start", "mode",
                 "last_fail", "turn_lines", "stop_lines")

    def __init__(self, t):
        self.start = t
        self.last = t
        self.last_stop = None
        self.calls = []              # tool calls requested and not yet seen to run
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
        self.turn_lines = 0          # lines changed in the turn under way
        self.stop_lines = 0          # ... and in the turn that just ended


# How many unfinished tool calls one session may hold. Parallel calls are a
# handful at most; anything beyond this is damage, and the oldest is dropped.
MAX_OPEN_CALLS = 32

# Outcomes a permission request can have, once what followed it is known.
APPROVED, DECLINED, INTERRUPTED, UNRESOLVED, AUTO_DENIED = (
    "approved", "declined", "interrupted", "unresolved", "auto_denied")

# Outcomes that are not a person's decision, and so stay out of the rate.
NOT_A_DECISION = (UNRESOLVED, AUTO_DENIED)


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
        self.mode_comparisons = 0
        self.codex_permission_requests = 0
        self.codex_permission_decisions = 0
        self.exit_ok = Ratio()
        self.tool_errors = Ratio()
        self.repeat_on_error = Ratio()
        self.interrupts = 0
        self.interrupt_capable = False   # did any source able to report one appear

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
        self.saw_codex = False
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
        self.saw_codex |= rec.get("src") == "codex"

        if self.first_t is None or t < self.first_t:
            self.first_t = t
        if self.last_t is None or t > self.last_t:
            self.last_t = t
        self.days.add(int(t // 86_400_000))

        if code == "decision":
            self._record_approval(rec)
            return
        session = self._session(sid, t)
        mode = rec.get("mode")
        if rec.get("s") and mode:
            if session.mode is not None:
                self.mode_comparisons += 1
                self.mode_changes += mode != session.mode
            session.mode = mode
        gap_s = (t - session.last) / 1000.0
        if gap_s >= 0:
            self.idle_gaps.add(gap_s)
            if gap_s > config.EPISODE_GAP_S:
                self._close_episode(session, session.last)
                self._new_episode(session, t)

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

    @staticmethod
    def _new_episode(session, t):
        session.ep_start, session.ep_edit, session.ep_verify = t, False, False
        session.first_verify = None

    def _close_episode(self, session, end_t):
        length = (end_t - session.ep_start) / 1000.0
        if length > 0:
            self.episode_duration.add(length / 60.0)
        if session.ep_edit:
            self.verify_coverage.add(session.ep_verify)

    # ── event handlers ───────────────────────────────────────────────────────

    def _on_ss(self, session, rec, t):
        # `start` is how the session began (startup, resume, compact...);
        # `src` is which tool sent it. Tallying `src` here reported the tool
        # name as if it were the start kind.
        # Cursor's sessionStart has no such field; its sessions are left out
        # of this tally rather than filed under a made-up "unknown".
        if rec.get("start"):
            self.start_kind.add(rec["start"])
        self.has_instructions.add(bool(rec.get("instr")))
        if rec.get("model"):
            self.model_mix.add(rec["model"])
        if rec.get("proj"):
            self.projects.add(rec["proj"])
        if rec.get("cfg") is not None:
            self.settings_seen.add(rec["cfg"])

    def _on_up(self, session, rec, t):
        # A new message means the previous turn is over, whatever was still
        # waiting on an answer in it.
        self._close_turn(session, t, DECLINED)
        session.turn_start = t
        session.turn_lines = 0
        self._resolve_pause(session, t)

    def _on_pre(self, session, rec, t):
        self._resolve_pause(session, t)
        # A new request does NOT settle the previous one. Calls can run in
        # parallel, and a refused call is often followed by another attempt
        # in the same turn; both are decided at the end of the turn instead.
        if rec.get("src") != "codex":
            self._open_call(session, rec, t)

    def _on_post(self, session, rec, t):
        self._run_call(session, rec, t)

        tool = rec.get("tool") or "?"
        group = rec.get("grp") or "other"
        self.by_tool.add(tool)
        if tool.startswith("mcp__"):
            parts = tool.split("__")
            if len(parts) > 1:
                self.mcp_servers.add(parts[1][:40])
        if group == "delegate":
            # Count the hand-offs themselves. `sub` is not a usable signal:
            # Claude Code also stamps every call made *inside* a subagent
            # with the agent's type, so counting it counted the subagent's
            # own reads and commands (434 against 6 real delegations).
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
        edited = group == "write" and ok is not False
        if edited:
            self.write_ops += 1
            if session.writes == 0:
                self.review_before_first_edit.add(session.reads_before_write)
            session.writes += 1
            session.edit_open = True
            session.ep_edit = True

        self._count_lines(session, rec)

        verifying = kind in VERIFY_KINDS
        if verifying:
            session.ep_verify = True
            if session.first_verify is None:
                # From the start of this stretch of work, not of the session:
                # a resumed session can span days, which once produced a
                # "time to first test" of 46 hours.
                session.first_verify = t
                self.time_to_first_verify.add((t - session.ep_start) / 1000.0)
            if session.edit_open:
                self.verify_before_continue.add(True)
                session.edit_open = False
        elif edited and session.edit_open and session.writes > 1:
            # A second edit arrived with no verification between the two.
            self.verify_before_continue.add(False)

    def _count_lines(self, session, rec):
        added, removed = rec.get("add") or 0, rec.get("del") or 0
        if added or removed:
            self.lines_added += added
            self.lines_removed += removed
            session.turn_lines += added + removed

    def _on_edit(self, session, rec, t):
        # Cursor's afterFileEdit, which carries the edit list. Its postToolUse
        # for the same edit counts the step; this counts the lines.
        self._count_lines(session, rec)

    def _on_note(self, session, rec, t):
        # Codex emits the request before the approval flow. A subsequent
        # tool call or prompt cannot establish the decision or its time.
        if rec.get("src") == "codex":
            if rec.get("kind") == "permission":
                self.codex_permission_requests += 1
            return
        session.note_t = t
        session.note_kind = rec.get("kind")
        if rec.get("kind") == "permission":
            self._ask_call(session, rec, t)

    def _on_fail(self, session, rec, t):
        # Claude Code and Cursor announce a failed call outright. It still
        # ran, so whatever permission it needed had been given. Without this,
        # a call that was approved and then failed never reached PostToolUse
        # (which fires only on success) and was counted as refused.
        #
        # The exception is a failure that IS the refusal: Cursor can report
        # a call the person rejected as a failure of type permission_denied.
        # That call never ran, so it is a decline, not an error.
        why = (rec.get("why") or "").lower()
        if "denied" in why or "reject" in why:
            call = self._find_call(session, rec)
            if call is not None:
                session.calls.remove(call)
                if call["asked"] is not None:
                    self._decide(call, DECLINED, t)
            return
        self._run_call(session, rec, t)
        self.exit_ok.add(False)
        self.tool_errors.add(True)
        if "intr" in rec:
            self.interrupt_capable = True
            if rec["intr"]:
                self.interrupts += 1

    def _on_denied(self, session, rec, t):
        # Auto mode's classifier refused the call. Nobody was asked, so this is
        # recorded but kept out of the person's approval rate.
        call = self._find_call(session, rec)
        if call is None:
            return
        session.calls.remove(call)
        if call["asked"] is not None:
            self._decide(call, AUTO_DENIED, t)

    def _on_int(self, session, rec, t):
        # Codex reports an interruption as an event of its own.
        self.interrupt_capable = True
        self.interrupts += 1
        self._close_turn(session, t, INTERRUPTED)

    def _on_pc(self, session, rec, t):
        self.compact_kind.add(rec.get("trig") or "unknown")

    def _on_stop(self, session, rec, t):
        # `again` is stop_hook_active: a stop hook already running, which is
        # about loop prevention and says nothing about the person. It used to
        # be counted as an interruption here, which it is not.
        status = rec.get("status")
        if status is not None:
            self.interrupt_capable = True     # Cursor reports how a turn ended
        if status == "aborted":
            self.interrupts += 1
        self._close_turn(session, t,
                         INTERRUPTED if status == "aborted" else DECLINED)
        session.last_stop = t
        session.stop_lines = session.turn_lines
        session.turn_lines = 0
        if session.turn_start is not None:
            length = (t - session.turn_start) / 1000.0
            if 0 < length <= 6 * 3600:
                self.turn_duration.add(length)
            session.turn_start = None

    def _on_sub(self, session, rec, t):
        pass

    def _on_se(self, session, rec, t):
        self._close_turn(session, t, DECLINED)
        self.end_reason.add(rec.get("why") or "unknown")
        self._close_episode(session, t)
        self._new_episode(session, t)

    # ── shared derivations ───────────────────────────────────────────────────

    def _record_approval(self, rec):
        outcome = rec.get("outcome")
        elapsed = rec.get("ms")
        if rec.get("src") != "codex" or outcome not in ("approved", "declined"):
            return
        self.codex_permission_decisions += 1
        self.permission_approved.add(outcome == "approved")
        self.approval_kind.add(outcome)
        if type(elapsed) is int and elapsed >= 0:
            self.permission_latency.add(elapsed / 1000)

    def _resolve_pause(self, session, t):
        """Close out the two pauses that end when the human acts again."""
        if session.last_stop is not None:
            pause = (t - session.last_stop) / 1000.0
            if 0 < pause <= config.MAX_REVIEW_PAUSE_S:
                self.pause_after_stop.add(pause)
                self.glance.add(pause < config.GLANCE_S)
                # The pause after a turn that changed code, per changed line.
                # It used to be taken at the moment of the edit, by which time
                # the pause had always been consumed, so it was never filled.
                if session.stop_lines:
                    self.pause_per_line.add(pause / session.stop_lines)
            session.last_stop = None
            session.stop_lines = 0
        if session.note_t is not None:
            waited = (t - session.note_t) / 1000.0
            if 0 < waited <= config.MAX_REVIEW_PAUSE_S:
                self.human_wait.add(waited)
            session.note_t = session.note_kind = None

    # ── permission decisions ─────────────────────────────────────────────────
    #
    # A permission request is recorded before the person answers it, so the
    # record cannot say what they chose. What follows can. Each requested call
    # is held open until one of two things happens:
    #
    #   it runs        a PostToolUse (or Cursor's failure event) arrives for
    #                  it, so permission was given          -> approved
    #   the turn ends  a Stop, Interrupt, new message or session end arrives
    #                  first, so it never ran              -> declined
    #                                                        or interrupted
    #
    # Calls are matched by the tool's own call id where the tool provides
    # one. Where it does not, a result is matched to the MOST RECENT open
    # call of the same tool: after a refusal the agent usually tries again,
    # and the retry is the one that runs.

    def _open_call(self, session, rec, t):
        calls = session.calls
        if len(calls) >= MAX_OPEN_CALLS:
            calls.pop(0)
        calls.append({"t": t, "tool": rec.get("tool"), "uid": rec.get("uid"),
                      "asked": None})

    def _find_call(self, session, rec, want_asked=None):
        uid, tool = rec.get("uid"), rec.get("tool")
        calls = session.calls
        if uid:
            for call in calls:
                if call["uid"] == uid:
                    return call
        for call in reversed(calls):
            if want_asked is not None and (call["asked"] is not None) != want_asked:
                continue
            if tool is None or call["tool"] in (tool, None):
                return call
        return None

    def _ask_call(self, session, rec, t):
        """Attach a permission request to the call it is about."""
        call = self._find_call(session, rec, want_asked=False)
        if call is None:
            # No PreToolUse was seen, as in --light mode. Hold the request on
            # its own so that the result, if one comes, can still settle it.
            self._open_call(session, rec, t)
            call = session.calls[-1]
        call["asked"] = t

    def _run_call(self, session, rec, t):
        call = self._find_call(session, rec)
        if call is None:
            return
        session.calls.remove(call)
        if call["asked"] is not None:
            self._decide(call, APPROVED, t, rec.get("ms") or 0)

    def _close_turn(self, session, t, outcome):
        for call in session.calls:
            if call["asked"] is not None:
                self._decide(call, outcome, t)
        session.calls = []

    def _decide(self, call, outcome, t, run_ms=0):
        self.approval_kind.add(outcome)
        if outcome in NOT_A_DECISION:
            return
        self.permission_approved.add(outcome == APPROVED)
        if outcome != APPROVED:
            # No event marks the moment someone refuses. Claude Code does not
            # even end the turn: the next thing recorded is usually the
            # person's next message, so "request to settlement" would measure
            # how long they took to write again, not to decide. A live test
            # showed a 27-second "decision" this way against 5 and 7 for the
            # approvals around it. Refusals are counted, never timed.
            return
        # Request to the moment the call ran, minus the tool's own run time
        # where the tool reports it. Still an upper bound: the agent's own
        # overhead between the click and the call is in there too.
        waited = (t - call["asked"] - run_ms) / 1000.0
        if 0 <= waited <= config.MAX_REVIEW_PAUSE_S:
            self.permission_latency.add(waited)

    def finish(self):
        for session in self.sessions.values():
            # Still open when the data ends: we genuinely do not know.
            for call in session.calls:
                if call["asked"] is not None:
                    self._decide(call, UNRESOLVED, session.last)
            session.calls = []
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
    """A timing, as its median, with the mean and 90th percentile beside it."""
    item = _metric(key, title, question, stats.median, unit, stats.n, note)
    item["mean"] = stats.mean
    item["p90"] = stats.quantile(0.9)
    return item


def _ratio(key, title, question, ratio, note=None):
    return _metric(key, title, question, ratio.value, "share", ratio.n, note)


def _tally(key, title, question, tally, note=None):
    ordered = dict(sorted(tally.items(), key=lambda kv: -kv[1])[:12])
    return _metric(key, title, question, ordered, "tally",
                   sum(tally.values()), note)


def categories(a):
    """The six families, in the order the specification presents them."""
    codex_permission_note = (
        "Codex hooks recorded %d requests. The App Server bridge recorded %d decisions."
        % (a.codex_permission_requests, a.codex_permission_decisions)
        if a.saw_codex else None
    )
    codex_exit_note = (
        "Codex shell calls enter this metric only when the hook receives a status."
        if a.saw_codex else None
    )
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
                      "From the permission request to the recorded decision, how long?",
                      a.permission_latency, "seconds",
                      "For inferred approvals, an upper bound: measured to the "
                      "moment the call ran, with the tool's own run time "
                      "removed. Inferred refusals cannot be timed, because no event "
                      "marks the moment of refusing. Codex bridge decisions are timed "
                      "directly from the request to the response."),
                _stat("human_wait", "Tool waiting on a human",
                      "How long did the tool sit idle waiting for an answer?",
                      a.human_wait, "seconds"),
                _stat("time_to_first_verify", "Time to first verification",
                      "From the start of a stretch of work to its first test or check?",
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
                       a.permission_approved,
                       "Read from what followed each request: the call ran "
                       "(approved) or the turn ended without it (declined or "
                       "interrupted). Requests still open when recording "
                       "stopped are excluded. Codex uses matched App Server responses."),
                _tally("approval_kind", "Permission outcomes",
                       "How are permission decisions distributed?",
                       a.approval_kind, codex_permission_note),
                _metric("mode_changes", "Permission-mode changes",
                        "How many permission-mode changes were observed within a session?",
                        a.mode_changes if a.mode_comparisons else None, "count",
                        a.mode_comparisons,
                        "Requires at least two mode readings in the same session."),
                _ratio("real_exit_ok", "Real exit status",
                       "What share of operations genuinely succeeded?",
                       a.exit_ok, codex_exit_note),
                _ratio("tool_error_rate", "Tool error rate",
                       "What share of operations ended in an error?",
                       a.tool_errors, codex_exit_note),
                _ratio("repeat_on_error", "Repeat on the same failure",
                       "After a failure, how often was the same thing retried "
                       "on the same target?", a.repeat_on_error),
                _metric("user_interrupt", "Developer interruptions",
                        "How often did the developer cut the run short?",
                        a.interrupts if a.interrupt_capable else None,
                        "count" if a.interrupt_capable else "unavailable",
                        None, None if a.interrupt_capable else
                        "No session in this data came from a tool that "
                        "reports interruptions."),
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
                       a.start_kind,
                       "Cursor does not report how a session began, so its "
                       "sessions are not in this count."),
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
