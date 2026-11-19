#!/usr/bin/env python3
"""Checks that must hold before this goes on anyone's machine.

Grouped by the promise each one defends: the hook stays quiet, it stays
bounded, it never retains text, and it never breaks the settings file it was
asked to edit.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import hook  # noqa: E402
from lib import ingest, install as installer, metrics, report, review  # noqa: E402

# Windows consoles default to cp1252, which cannot encode Persian; without
# this, printing a single heading raises UnicodeEncodeError and takes the
# command with it.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if condition else "FAIL", name,
                           "" if condition else "  <- " + str(detail)))


def run_hook(payload, home, python=None, source="claude"):
    """Invoke the hook exactly as the named tool would."""
    env = dict(os.environ, DEVHOOK_HOME=home)
    started = time.perf_counter()
    proc = subprocess.run(
        [python or sys.executable, "-I", "-S", os.path.join(ROOT, "hook.py"),
         "--source=" + source],
        input=json.dumps(payload).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=30)
    return proc, (time.perf_counter() - started) * 1000


def events_of(home):
    out = []
    directory = os.path.join(home, "events")
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        with open(os.path.join(directory, name), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
    return out


# ── the hook never becomes the user's problem ────────────────────────────────


def test_never_fails(home):
    print("\nThe hook never becomes the developer's problem")
    hostile = [
        {},                                        # empty object
        {"hook_event_name": "PostToolUse"},        # no session, no tool
        {"hook_event_name": "Nonexistent"},        # unknown event
        {"hook_event_name": "PreToolUse", "tool_input": "not-a-dict"},
        {"hook_event_name": "PostToolUse", "tool_name": None,
         "tool_input": {"file_path": None, "command": 12345}},
        {"hook_event_name": "SessionStart", "cwd": "/nonexistent/\x00bad"},
        {"hook_event_name": "PostToolUse", "tool_input": {"command": "x" * 50000}},
        {"hook_event_name": "SessionStart", "source": "<script>alert(1)</script>"},
    ]
    for payload in hostile:
        proc, _ = run_hook(payload, home)
        if proc.returncode != 0 or proc.stderr:
            check("hostile payload handled", False,
                  "rc=%s err=%s" % (proc.returncode, proc.stderr[:200]))
            return
    check("eight malformed payloads all exit 0 silently", True)

    for raw in (b"", b"not json at all", b"[]", b"null", b'{"a":'):
        proc = subprocess.run(
            [sys.executable, "-I", "-S", os.path.join(ROOT, "hook.py")],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, DEVHOOK_HOME=home), timeout=30)
        if proc.returncode != 0 or proc.stderr:
            check("malformed stdin handled", False, raw[:40])
            return
    check("malformed stdin exits 0 silently", True)


def test_stays_fast(home):
    print("\nThe hook stays inside its time budget")
    payload = {"hook_event_name": "PostToolUse", "session_id": "s1",
               "tool_name": "Edit",
               "tool_input": {"file_path": "/p/src/a.py",
                              "old_string": "a\nb", "new_string": "a\nb\nc"},
               "tool_response": {"success": True}}
    run_hook(payload, home)                              # warm the cache

    # Each hook run is paired with a bare-interpreter run taken immediately
    # after it, and the two are subtracted *within* the pair.
    #
    # Taking the median of the differences, rather than the difference of two
    # medians, matters on a shared runner: the two measurements drift together
    # as the host gets busy, and subtracting within a pair cancels that drift
    # instead of adding the noise of both. Measured the old way, a runner
    # whose process creation was simply slow that minute reported 27ms of
    # "hook cost" for a hook whose own module takes 0.66ms to import.
    pairs = []
    for _ in range(25):
        hook_run = run_hook(payload, home)[1]
        started = time.perf_counter()
        subprocess.run([sys.executable, "-I", "-S", "-c", "pass"], timeout=30)
        base_run = (time.perf_counter() - started) * 1000
        pairs.append((hook_run, hook_run - base_run))

    deltas = sorted(d for _h, d in pairs)
    hook_ms = sorted(h for h, _d in pairs)
    net = deltas[len(deltas) // 2]
    p90 = hook_ms[int(len(hook_ms) * 0.9)]
    worst = max(hook_ms)

    # Two budgets, because two different things are being asked.
    #
    # `net` and `p90` describe the hook's own cost, so they stay tight.
    # Creating a process on Windows costs far more than fork/exec, hence the
    # separate figure there.
    #
    # `worst` is the single slowest of twenty-five samples on hardware shared
    # other jobs, so its tail belongs to the runner as much as to the hook.
    # Asserting a tight bound on it only produces flakes. The ceiling here is
    # loose enough to survive a contended VM and still far below the 2340ms
    # the previous implementation reached, which is the regression that
    # matters.
    if os.name == "nt":
        net_budget, p90_budget, ceiling = 60, 250, 1500
    else:
        net_budget, p90_budget, ceiling = 25, 120, 800

    check("net cost over bare interpreter below %dms (measured %.1fms)"
          % (net_budget, net), net < net_budget, "%.1fms" % net)
    check("p90 below %dms (measured %.1fms)" % (p90_budget, p90),
          p90 < p90_budget, "%.1fms" % p90)
    check("no pathological tail — slowest below %dms (measured %.1fms)"
          % (ceiling, worst), worst < ceiling, "%.1fms" % worst)


def test_halts_when_slow(home):
    print("\nThe hook stands down after repeated overruns")
    state = os.path.join(home, "state")
    os.makedirs(state, exist_ok=True)
    today = time.strftime("%Y-%m-%d")
    slow_today = os.path.join(state, "slow-" + today)
    with open(slow_today, "wb") as fh:
        fh.write(b"." * (hook.SLOW_BUDGET - 1))
    halt = os.path.join(state, "halt")

    payload = {"hook_event_name": "Stop", "session_id": "s1"}
    before = len(events_of(home))
    # Force one more overrun by invoking the budget check directly.
    env = dict(os.environ, DEVHOOK_HOME=home)
    subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         "import sys;sys.path.insert(0,%r);import hook;hook._too_slow(10_000)" % ROOT],
        env=env, timeout=30)
    check("halt marker written at budget", os.path.exists(halt))
    check("halt is scoped to today, not forever",
          open(halt).read().strip() == today, open(halt).read()[:40])

    run_hook(payload, home)
    check("no further records once halted", len(events_of(home)) == before)

    # A halt declared yesterday must not silence the hook today.
    with open(halt, "w") as fh:
        fh.write("1999-01-01")
    run_hook(payload, home)
    check("yesterday's halt does not carry over", len(events_of(home)) > before)

    os.remove(halt)
    os.remove(slow_today)


def test_bounded_output(home):
    print("\nOutput is bounded")
    big = {"hook_event_name": "PostToolUse", "session_id": "s1",
           "tool_name": "Write",
           "tool_input": {"file_path": "/p/" + "x" * 4000 + ".py",
                          "content": "line\n" * 60000,
                          "command": "y" * 80000}}
    run_hook(big, home)
    sizes = []
    for record in events_of(home):
        sizes.append(len(json.dumps(record, separators=(",", ":"))))
    check("every record within the record ceiling",
          all(s <= hook.MAX_RECORD_BYTES for s in sizes), max(sizes or [0]))
    check("line counts are capped, not unbounded",
          all((r.get("add") or 0) <= 100000 for r in events_of(home)))


# ── nothing reversible is retained ───────────────────────────────────────────


def test_no_text_retained(home):
    print("\nNo raw text is retained")
    secret_path = "/Users/someone/Projects/acme-secret/billing_keys.py"
    secret_cmd = "git push --force origin main  # token=ABCDEF123456"
    secret_prompt = "please refactor the billing module, password is hunter2"
    payloads = [
        {"hook_event_name": "UserPromptSubmit", "session_id": "s9",
         "prompt": secret_prompt},
        {"hook_event_name": "PostToolUse", "session_id": "s9",
         "tool_name": "Edit",
         "tool_input": {"file_path": secret_path,
                        "old_string": "API_KEY='live_123'",
                        "new_string": "API_KEY=os.environ['K']"},
         "tool_response": {"success": True}},
        {"hook_event_name": "PostToolUse", "session_id": "s9",
         "tool_name": "Bash", "tool_input": {"command": secret_cmd},
         "tool_response": {"success": True}},
    ]
    for payload in payloads:
        run_hook(payload, home)

    blob = json.dumps(events_of(home), ensure_ascii=False)
    for needle, label in (
            (secret_path, "full path"), ("billing_keys", "file name"),
            ("acme-secret", "project name"), ("API_KEY", "file content"),
            ("live_123", "secret value"), ("hunter2", "prompt text"),
            ("ABCDEF123456", "token in command"),
            ("refactor the billing", "prompt wording"),
            ("origin main", "command arguments")):
        check("no %s in the store" % label, needle not in blob)

    prompts = [r for r in events_of(home) if r.get("e") == "up"]
    check("prompt records carry no measurement of the text",
          all(set(r) <= {"v", "t", "e", "s", "src"} for r in prompts),
          prompts[:1])


def test_identifiers_are_keyed(home):
    print("\nIdentifiers are built with a secret salt")
    first = hook.token("/p/a.py")
    hook._salt_cache = None
    second = hook.token("/p/a.py")
    check("same salt gives a stable identifier", first == second)

    other = tempfile.mkdtemp()
    try:
        hook._salt_cache = None
        saved_root, saved_salt = hook.ROOT, hook.SALT_FILE
        hook.ROOT, hook.SALT_FILE = other, os.path.join(other, "salt")
        different = hook.token("/p/a.py")
        hook.ROOT, hook.SALT_FILE = saved_root, saved_salt
        hook._salt_cache = None
        check("a different salt gives a different identifier", first != different)
    finally:
        shutil.rmtree(other, ignore_errors=True)

    if os.name == "nt":
        # Windows does not use POSIX mode bits; the equivalent protection comes
        # from ACL inheritance on the user profile, which this suite cannot
        # assert. PRIVACY.md says so rather than implying a guarantee we have
        # not checked.
        print("  [skip] owner-only permissions (POSIX mode bits, not Windows)")
    else:
        mode = os.stat(os.path.join(home, "salt")).st_mode & 0o777
        check("salt file is owner-only", mode == 0o600, oct(mode))
        events_mode = os.stat(os.path.join(home, "events")).st_mode & 0o777
        check("event directory is owner-only", events_mode == 0o700,
              oct(events_mode))


def test_classification():
    print("\nClassification is correct")
    cases = [
        ("/p/src/app.py", "code"), ("/p/tests/test_app.py", "test"),
        ("/p/package.json", "build"), ("/p/README.md", "docs"),
        ("/p/config.yaml", "config"), ("/p/data.csv", "data"),
    ]
    for path, expected in cases:
        got = hook.classify_path(path).get("role")
        check("role of %s is %s" % (path.rsplit("/", 1)[-1], expected),
              got == expected, got)

    for command, kind, risky in [
            ("git status", "vcs", False),
            ("pytest -q tests/", "test", False),
            ("npm test", "test", False),
            ("cargo check", "test", False),
            ("ruff check .", "lint", False),
            ("rm -rf build/", "fs", True),
            ("git push --force", "vcs", True),
            ("FOO=bar python3 run.py", "run", False),
            ("/usr/local/bin/node x.js", "run", False)]:
        got = hook.classify_command(command)
        check("%-26s -> %s%s" % (command, kind, " (risky)" if risky else ""),
              got["cmd"] == kind and got["risky"] == risky, got)


# ── analysis stays bounded and tolerant ──────────────────────────────────────


def test_damage_tolerated(home):
    print("\nAnalysis tolerates damaged data")
    directory = os.path.join(home, "events")
    path = os.path.join(directory, "events-1999-01-01.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"v":1,"t":1,"e":"stop","s":"a"}\n')
        fh.write('{"v":1,"t":2,"e":"stop"\n')          # truncated mid-write
        fh.write("\x00\x01 binary garbage\n")
        fh.write("[]\n")                                 # valid JSON, wrong shape
        fh.write('{"v":1,"t":3,"e":"stop","s":"a"}\n')
    records, damage = ingest.read_all(directory)
    count = sum(1 for _ in records)
    check("good records still read", count >= 2, count)
    check("damaged lines counted, not raised", damage["damaged"] == 3, damage)
    os.remove(path)


def test_tally_bounded():
    print("\nAccumulators are bounded")
    tally = ingest.Tally(limit=50)
    for i in range(10_000):
        tally.add("key-%d" % i)
    check("distinct keys never exceed the limit", len(tally) <= 51, len(tally))
    check("overflow is counted, not lost", tally.overflow > 0, tally.overflow)
    check("total is preserved", sum(tally.values()) == 10_000,
          sum(tally.values()))


def test_analysis_memory(home):
    """Prove the analysis is bounded, on every platform.

    This measured RSS through `resource`, which does not exist on Windows —
    so the suite did not merely skip the check there, it crashed before
    reaching the rest. `tracemalloc` is in the standard library everywhere and
    measures the thing actually at issue: how much the accumulators hold, not
    how much the interpreter happens to have mapped.
    """
    print("\nAnalysis stays bounded in memory at volume")
    directory = os.path.join(home, "events")
    path = os.path.join(directory, "events-1999-02-02.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for i in range(120_000):
            fh.write(json.dumps({
                "v": 1, "t": 1_700_000_000_000 + i * 900, "e": "post",
                "s": "s%d" % (i % 4000), "tool": "Edit", "grp": "write",
                "fid": "f%06d" % (i % 50_000), "role": "code",
                "ok": True, "add": 3, "del": 1}, separators=(",", ":")) + "\n")

    code = (
        "import sys,json,tracemalloc;sys.path.insert(0,%r);"
        "from lib import metrics;"
        "tracemalloc.start();"
        "r=metrics.analyse(%r);"
        "peak=tracemalloc.get_traced_memory()[1];"
        "print(json.dumps({'ev':r['source']['events_read'],"
        "'mb':round(peak/1048576.0,1)}))"
        % (ROOT, directory))
    started = time.perf_counter()
    proc = subprocess.run([sys.executable, "-I", "-c", code],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=900)
    elapsed = time.perf_counter() - started

    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    if proc.returncode != 0 or not lines:
        check("analysis of 120k events completed", False,
              proc.stderr.decode("utf-8", "replace")[-300:])
        os.remove(path)
        return
    stats = json.loads(lines[-1])
    check("120k events analysed", stats["ev"] >= 120_000, stats["ev"])
    check("peak tracked memory under 64MB", stats["mb"] < 64,
          "%.1fMB" % stats["mb"])
    check("analysis under 120s", elapsed < 120, "%.1fs" % elapsed)
    os.remove(path)


# ── nothing escapes that should not ──────────────────────────────────────────


def test_guard_blocks_leaks():
    print("\nThe output guard catches leaks")
    leaky = {"categories": [{"title": "t", "items": [
        {"key": "a", "title": "x", "question": "q",
         "value": {"/Users/me/secret.py": 1}},
        {"key": "b", "title": "x", "question": "q", "value": "me@example.com"},
        {"key": "c", "title": "x", "question": "q", "value": "https://evil.test"},
        {"key": "d", "title": "x", "question": "q", "value": "line one\nline two"},
        {"key": "e", "title": "x", "question": "q", "value": "z" * 500},
    ]}]}
    blocked, _ = review.check(leaky)
    reasons = {r for _t, r, _s in blocked}
    for label in ("file path", "email address", "web address",
                  "multi-line text"):
        check("guard blocks %s" % label, label in reasons, reasons)
    check("guard blocks over-long strings",
          any("long string" in r for r in reasons), reasons)


def test_real_bundle_is_clean(home):
    print("\nA real bundle is clean")
    result = metrics.analyse(os.path.join(home, "events"))
    blocked, named = review.check(result)
    check("no blocked content in a real bundle", not blocked, blocked[:3])
    check("six categories", len(result["categories"]) == 6)
    check("forty metrics",
          sum(len(c["items"]) for c in result["categories"]) == 40)

    page = report.render(result, "Hook_test")
    check("report declares a restrictive CSP",
          "default-src 'none'" in page)
    check("report has no script tag", "<script" not in page.lower())
    check("report fetches nothing", "http://" not in page and "https://" not in page)
    check("report declares its language", 'lang="en"' in page)
    # Compared by code point, so this file stays pure ASCII and the check
    # reads as a range rather than depending on a literal glyph.
    arabic_block = any(0x0600 <= ord(ch) <= 0x06FF for ch in page)
    check("report carries no stale right-to-left markup",
          "rtl" not in page and not arabic_block)


def test_determinism(home):
    print("\nOutput is deterministic")
    directory = os.path.join(home, "events")
    first = json.dumps(metrics.analyse(directory), sort_keys=True, ensure_ascii=False)
    second = json.dumps(metrics.analyse(directory), sort_keys=True, ensure_ascii=False)
    check("same input gives byte-identical output", first == second)


# ── the settings file survives ───────────────────────────────────────────────


def _commands_in(settings):
    """Every hook command registered in a settings mapping.

    Counting occurrences in `json.dumps(settings)` was wrong on Windows: a
    path like `D:\\a\\repo\\hook.py` is escaped to `D:\\\\a\\\\repo\\\\hook.py`
    once serialised, so matching the raw path found nothing and the check
    failed on a correct install. Walking the structure asks the question
    directly and gives the same answer on every platform.
    """
    found = []
    for groups in (settings.get("hooks") or {}).values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks") or []:
                if isinstance(entry, dict) and entry.get("command"):
                    found.append(str(entry["command"]))
    return found


def test_settings_safety():
    print("\nThe developer's settings file survives")
    work = tempfile.mkdtemp()
    try:
        path = os.path.join(work, "settings.json")
        original = {
            "model": "opus",
            "env": {"KEY": "value"},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": "/opt/other/tool.sh"}]}]},
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(original, fh)

        installer.install(settings_path=path)
        installer.install(settings_path=path)           # twice on purpose
        data = json.load(open(path, encoding="utf-8"))
        commands = _commands_in(data)
        ours = [c for c in commands if installer.HOOK_FILE in c]
        expected = len(installer.EVENTS["claude"])
        check("installing twice registers each event once",
              len(ours) == expected, "%d vs %d" % (len(ours), expected))
        check("unrelated settings preserved", data.get("model") == "opus")
        check("another tool's hook preserved",
              any("/opt/other/tool.sh" in c for c in commands), commands)

        result = installer.uninstall(settings_path=path)
        data = json.load(open(path, encoding="utf-8"))
        commands = _commands_in(data)
        check("uninstall removes exactly our entries",
              result["removed"] == expected, result["removed"])
        check("ours all gone",
              not any(installer.HOOK_FILE in c for c in commands), commands)
        check("another tool's hook still there",
              any("/opt/other/tool.sh" in c for c in commands), commands)
        check("backups were written",
              any(n.startswith("settings.json.backup-") for n in os.listdir(work)))

        broken = os.path.join(work, "broken.json")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("{ this is not json")
        before = open(broken, encoding="utf-8").read()
        outcome = installer.install(settings_path=broken)
        check("unparsable settings refused, not overwritten",
              not outcome["ok"] and open(broken, encoding="utf-8").read() == before)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_nothing_untranslated():
    """Fail if any shipped file still carries text in a non-Latin script.

    This tool was translated from Persian and a leftover glyph is easy to
    miss: one survived a whole pass by hiding inside an assertion in this very
    file. The check looks for script *blocks* rather than for "non-ASCII",
    because the em dashes and box-drawing rules used as section headers are
    deliberate English typography and must not be flagged.
    """
    print("\nNothing left untranslated")
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import check_language

    offenders = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in check_language.SKIP_DIRS]
        for name in files:
            if not name.endswith(check_language.SUFFIXES):
                continue
            path = os.path.join(base, name)
            try:
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
            except (OSError, UnicodeDecodeError):
                continue
            for char in text:
                script = check_language.script_of(char)
                if script:
                    offenders.append("%s [%s]"
                                     % (os.path.relpath(path, ROOT), script))
                    break
    check("every shipped file is free of non-Latin script",
          not offenders, offenders[:5])


def test_three_tools(home):
    """Every tool's own vocabulary lands as the same record."""
    print("\nAll three tools normalise to one record")

    cases = [
        ("claude", {"hook_event_name": "PostToolUse", "session_id": "c1",
                    "cwd": "/p", "tool_name": "Edit",
                    "tool_input": {"file_path": "/p/src/a.py",
                                   "old_string": "x\ny",
                                   "new_string": "x\ny\nz"},
                    "tool_response": {"success": True}}, "post"),
        ("codex", {"hook_event_name": "PostToolUse", "session_id": "x1",
                   "cwd": "/p", "tool_name": "shell",
                   "tool_input": {"command": "pytest -q"},
                   "tool_response": {"exit_code": 0}, "turn_id": "t1"}, "post"),
        ("codex", {"hook_event_name": "PermissionRequest", "session_id": "x1",
                   "cwd": "/p", "tool_name": "shell",
                   "tool_input": {"command": "rm -rf build"}}, "note"),
        ("codex", {"hook_event_name": "Interrupt", "session_id": "x1",
                   "cwd": "/p", "turn_id": "t1"}, "int"),
        ("cursor", {"hook_event_name": "afterFileEdit",
                    "conversation_id": "u1", "workspace_roots": ["/p"],
                    "file_path": "/p/src/b.ts",
                    "edits": [{"old_string": "a", "new_string": "a\nb"}]},
         "edit"),
        ("cursor", {"hook_event_name": "afterShellExecution",
                    "conversation_id": "u1", "command": "git status",
                    "duration": 120}, "shpost"),
        ("cursor", {"hook_event_name": "postToolUseFailure",
                    "conversation_id": "u1", "tool_name": "Edit",
                    "failure_type": "timeout"}, "fail"),
    ]
    for source, payload, expected in cases:
        record = hook.build_record(payload["hook_event_name"], payload, source)
        ok = record is not None and record["e"] == expected
        check("%-6s %-22s -> %s" % (source, payload["hook_event_name"],
                                    expected),
              ok, record)
        if ok:
            check("  %s record names its source" % source,
                  record.get("src") == source, record.get("src"))

    # An event name from the wrong tool must not be silently accepted.
    check("a Cursor event name is rejected under claude",
          hook.build_record("afterFileEdit", {}, "claude") is None)
    check("a Claude event name is rejected under cursor",
          hook.build_record("Notification", {}, "cursor") is None)


def test_codex_report_metrics():
    print("\nCodex hook events reach the report")
    analysis = metrics.Analysis()

    def feed(event, timestamp, **payload):
        payload.setdefault("session_id", "codex-test-session")
        record = hook.build_record(event, payload, "codex")
        record["t"] = timestamp
        analysis.feed(record)
        return record

    feed("SessionStart", 1000, permission_mode="default")
    feed("UserPromptSubmit", 2000)
    feed("PostToolUse", 3000, tool_name="apply_patch",
         tool_input={"command": "*** Begin Patch\n*** End Patch"},
         tool_response={"success": True})
    failure = feed("PostToolUse", 4000, tool_name="Bash",
                   tool_response={"exit_code": 1})
    desktop = feed("PostToolUse", 5000, tool_name="Bash", tool_response="")
    verification = feed(
        "PostToolUse", 6000, tool_name="Bash",
        tool_input={"command": 'python -m unittest discover -p "test_calculator.py"'},
        tool_response="Chunk ID: abc\nWall time: 0.01 seconds\nProcess exited with code 0\n",
    )
    feed("Interrupt", 7000)
    feed("Stop", 8000, stop_hook_active=True)
    feed("PreToolUse", 9000, tool_name="Bash", permission_mode="default")
    feed("PermissionRequest", 10000)
    feed("PostToolUse", 11000, tool_name="Bash", tool_response="",
         permission_mode="bypassPermission")
    feed("UserPromptSubmit", 12000)
    feed("SessionStart", 13000, session_id="another-session", permission_mode="default")
    analysis.finish()

    check("Codex counts an explicit interruption once", analysis.interrupts == 1)
    check("Codex records supplied exit status only",
          failure["ok"] is False and desktop["ok"] is None
          and verification["ok"] is True and analysis.exit_ok.n == 3
          and analysis.tool_errors.value == 1 / 3)
    check("Codex counts unittest after apply_patch",
          analysis.verify_coverage.value == 1 and analysis.time_to_first_verify.mean == 5)
    check("Codex does not infer permission decisions",
          analysis.permission_approved.n == 0 and analysis.permission_latency.n == 0
          and not analysis.approval_kind and analysis.codex_permission_requests == 1)
    check("Codex counts mode changes within the same session",
          analysis.mode_changes == 1 and analysis.mode_comparisons == 2)

    for timestamp, decision in ((14000, "approved"), (15000, "declined")):
        analysis.feed({"t": timestamp, "e": "decision", "s": "codex-test-session",
                       "src": "codex", "outcome": decision, "ms": 500})
    check("Codex bridge decisions supply outcomes and timing",
          dict(analysis.approval_kind) == {"approved": 1, "declined": 1}
          and analysis.permission_approved.value == 0.5
          and analysis.permission_latency.n == 2
          and analysis.codex_permission_decisions == 2)


def test_no_text_from_any_tool(home):
    """Each tool hands over something the others do not. None is kept."""
    print("\nNo tool's private fields are retained")
    secrets = {
        "codex_reply": "ASSISTANT REPLY TEXT",
        "cursor_email": "someone@corporate.example",
        "cursor_output": "COMMAND OUTPUT BODY",
        "cursor_error": "ERROR MESSAGE BODY",
        "prompt_text": "my password is hunter2",
    }
    payloads = [
        ("codex", {"hook_event_name": "Stop", "session_id": "s1",
                   "cwd": "/p",
                   "last_assistant_message": secrets["codex_reply"],
                   "transcript_path": "/p/.codex/t.jsonl"}),
        ("codex", {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                   "cwd": "/p", "prompt": secrets["prompt_text"]}),
        ("cursor", {"hook_event_name": "afterShellExecution",
                    "conversation_id": "s2", "command": "ls",
                    "output": secrets["cursor_output"],
                    "user_email": secrets["cursor_email"]}),
        ("cursor", {"hook_event_name": "postToolUseFailure",
                    "conversation_id": "s2", "tool_name": "Edit",
                    "failure_type": "timeout",
                    "error_message": secrets["cursor_error"],
                    "user_email": secrets["cursor_email"]}),
        ("cursor", {"hook_event_name": "beforeSubmitPrompt",
                    "conversation_id": "s2", "prompt": secrets["prompt_text"],
                    "user_email": secrets["cursor_email"]}),
    ]
    for source, payload in payloads:
        run_hook(payload, home, source=source)

    blob = json.dumps(events_of(home), ensure_ascii=False)
    for label, needle in secrets.items():
        check("no %s in the store" % label.replace("_", " "),
              needle not in blob)

    # The field names themselves must not be read anywhere in the hot path.
    source_text = open(os.path.join(ROOT, "hook.py"), encoding="utf-8").read()
    listed = source_text[source_text.index("NEVER_READ = ("):]
    listed = listed[:listed.index(")")]
    body = source_text.replace(listed, "")
    for name in hook.NEVER_READ:
        check("hook.py never reads `%s`" % name,
              '"%s"' % name not in body, name)


def test_installs_into_three_configs():
    """Each tool's config has its own shape, and only ours is touched."""
    print("\nThe installer handles all three config formats")
    work = tempfile.mkdtemp()
    try:
        for source in ("claude", "codex", "cursor"):
            path = os.path.join(work, source + ".json")
            theirs = "/opt/someone-else/tool.sh"
            if source == "cursor":
                before = {"version": 1, "keepMe": 1,
                          "hooks": {"afterFileEdit": [{"command": theirs}]}}
            else:
                before = {"keepMe": 1, "hooks": {"PreToolUse": [
                    {"matcher": "x",
                     "hooks": [{"type": "command", "command": theirs}]}]}}
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(before, fh)

            installer.install_one(source, path=path)
            result = installer.install_one(source, path=path)   # twice
            data = json.load(open(path, encoding="utf-8"))
            blob = json.dumps(data)
            marker = "--source=" + source
            check("%-6s registers each event exactly once" % source,
                  blob.count(marker) == len(result["events"]),
                  "%d vs %d" % (blob.count(marker), len(result["events"])))
            check("%-6s keeps another tool's hook" % source, theirs in blob)
            check("%-6s keeps unrelated settings" % source,
                  data.get("keepMe") == 1)
            if source == "cursor":
                check("cursor config carries its required version field",
                      data.get("version") == 1, data.get("version"))
            if source == "codex":
                interrupt = data["hooks"]["Interrupt"][0]["hooks"][0]
                check("Codex Interrupt uses a supported timeout",
                      1 <= interrupt["timeout"] <= 3)

            removed = installer.uninstall_one(source, path=path)
            blob = json.dumps(json.load(open(path, encoding="utf-8")))
            check("%-6s uninstall removes exactly ours" % source,
                  removed["removed"] == len(result["events"])
                  and blob.count(marker) == 0, removed["removed"])
            check("%-6s uninstall leaves the other tool alone" % source,
                  theirs in blob)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_permission_decisions():
    """What the person chose is read from what followed the request."""
    print("\nPermission decisions are inferred correctly")
    from lib.metrics import Analysis

    def outcome(seq):
        a = Analysis()
        for t, e, extra in seq:
            a.feed(dict({"t": t, "e": e, "s": "s1", "src": "claude"}, **extra))
        a.finish()
        return dict(a.approval_kind), a.permission_approved.value

    bash = {"tool": "Bash", "grp": "execute"}
    read = {"tool": "Read", "grp": "explore"}
    ask = {"kind": "permission", "tool": "Bash"}
    ran = dict(bash, ok=True)

    cases = [
        ("the call ran, so it was approved",
         [(0, "pre", bash), (100, "note", ask), (3000, "post", ran),
          (4000, "stop", {})], {"approved": 1}),
        ("the turn ended first, so it was declined",
         [(0, "pre", bash), (100, "note", ask), (3000, "stop", {})],
         {"declined": 1}),
        ("a retry that ran is not mistaken for the refused call",
         [(0, "pre", bash), (100, "note", ask), (3000, "pre", bash),
          (3100, "post", ran), (4000, "stop", {})], {"declined": 1}),
        ("an explicit interruption is recorded as such",
         [(0, "pre", bash), (100, "note", ask), (3000, "int", {})],
         {"interrupted": 1}),
        ("a new message ends the turn and settles the request",
         [(0, "pre", bash), (100, "note", ask), (3000, "up", {})],
         {"declined": 1}),
        ("parallel calls: the request attaches to its own call",
         [(0, "pre", read), (5, "pre", bash), (100, "note", ask),
          (200, "post", dict(read, ok=True)), (3000, "post", ran),
          (4000, "stop", {})], {"approved": 1}),
        ("call ids win over order",
         [(0, "pre", dict(bash, uid="a1")), (5, "pre", dict(bash, uid="b2")),
          (100, "note", dict(ask, uid="a1")),
          (200, "post", dict(ran, uid="b2")), (4000, "stop", {})],
         {"declined": 1}),
        ("--light mode, with no PreToolUse, still settles",
         [(100, "note", ask), (3000, "post", ran), (4000, "stop", {})],
         {"approved": 1}),
        ("a request open when data ends is unresolved, not guessed",
         [(0, "pre", bash), (100, "note", ask)], {"unresolved": 1}),
        ("a call that needed no permission is not counted at all",
         [(0, "pre", bash), (50, "post", ran), (4000, "stop", {})], {}),
    ]
    for name, seq, expected in cases:
        got, _rate = outcome(seq)
        check(name, got == expected, got)

    _kinds, rate = outcome([(0, "pre", bash), (100, "note", ask),
                            (3000, "stop", {})])
    check("a refusal now moves the approval rate (was stuck at 100%)",
          rate == 0.0, rate)
    _kinds, rate = outcome([(0, "pre", bash), (100, "note", ask)])
    check("unresolved requests stay out of the rate", rate is None, rate)


def test_permission_request_is_attributable(home):
    """The hook records enough to join a request to its call, and no more."""
    print("\nA Codex permission request names its call")
    payload = {"hook_event_name": "PermissionRequest", "session_id": "p1",
               "cwd": "/p", "tool_name": "shell",
               "tool_use_id": "call_SECRETID12345",
               "tool_input": {"command": "rm -rf /tmp/build"}}
    record = hook.build_record("PermissionRequest", payload, "codex")
    check("request is recorded as a permission request",
          record["e"] == "note" and record["kind"] == "permission", record)
    check("request names the tool it is about", record.get("tool") == "shell",
          record)
    check("request carries a digest of the call id",
          isinstance(record.get("uid"), str) and len(record["uid"]) == 8,
          record)
    blob = json.dumps(record)
    check("the raw call id is not stored", "call_SECRETID12345" not in blob)
    check("the command is not stored", "rm -rf" not in blob)

    pre = hook.build_record("PreToolUse", dict(payload,
                            hook_event_name="PreToolUse"), "codex")
    check("the same call id gives the same digest on PreToolUse",
          pre.get("uid") == record.get("uid"), (pre.get("uid"), record.get("uid")))


def test_claude_permission_events(home):
    """Claude Code's own permission, failure and denial events."""
    print("\nClaude Code permission events are read correctly")
    from lib.metrics import Analysis

    secrets = {"suggestion": "SUGGESTED rm -rf node_modules",
               "error": "Exit code 1 STACKTRACE-SECRET",
               "reason": "CLASSIFIER-REASON-SECRET"}
    events = [
        ("PermissionRequest", {"tool_name": "Bash",
                               "tool_input": {"command": "touch /tmp/x"},
                               "permission_suggestions": [
                                   {"rules": [{"ruleContent":
                                               secrets["suggestion"]}]}]}),
        ("PostToolUseFailure", {"tool_name": "Bash", "tool_use_id": "toolu_A",
                                "tool_input": {"command": "mkdir /nope/x"},
                                "error": secrets["error"],
                                "is_interrupt": False, "duration_ms": 40}),
        ("PermissionDenied", {"tool_name": "Bash", "tool_use_id": "toolu_B",
                              "tool_input": {"command": "rm -rf /tmp/b"},
                              "reason": secrets["reason"]}),
        ("Notification", {"notification_type": "permission_prompt",
                          "message": "Claude needs your permission"}),
    ]
    records = {}
    for name, extra in events:
        payload = dict({"hook_event_name": name, "session_id": "c9",
                        "cwd": "/p"}, **extra)
        records[name] = hook.build_record(name, payload, "claude")
        run_hook(payload, home, source="claude")

    req = records["PermissionRequest"]
    check("PermissionRequest is the permission signal",
          req["e"] == "note" and req["kind"] == "permission"
          and req.get("tool") == "Bash", req)
    fail = records["PostToolUseFailure"]
    check("PostToolUseFailure is recorded as a failed call that ran",
          fail["e"] == "fail" and fail["ok"] is False
          and fail.get("intr") is False and fail.get("ms") == 40, fail)
    check("PermissionDenied is recorded as an auto-mode refusal",
          records["PermissionDenied"]["e"] == "denied", records["PermissionDenied"])
    check("the late Notification is not mistaken for a second request",
          records["Notification"]["kind"] == "awaiting", records["Notification"])

    blob = json.dumps(events_of(home), ensure_ascii=False)
    for label, needle in secrets.items():
        check("no %s text in the store" % label, needle not in blob)

    def outcome(seq):
        a = Analysis()
        for t, e, extra in seq:
            a.feed(dict({"t": t, "e": e, "s": "s1", "src": "claude"}, **extra))
        a.finish()
        return a

    bash = {"tool": "Bash", "grp": "execute"}
    ask = {"kind": "permission", "tool": "Bash"}
    a = outcome([(0, "pre", dict(bash, uid="u1")), (5, "note", ask),
                 (6000, "note", {"kind": "awaiting"}),
                 (9000, "post", dict(bash, uid="u1", ok=True)),
                 (9500, "stop", {})])
    check("a slow approval with its late Notification counts once",
          dict(a.approval_kind) == {"approved": 1}, dict(a.approval_kind))

    a = outcome([(0, "pre", dict(bash, uid="u2")), (5, "note", ask),
                 (2000, "fail", dict(bash, uid="u2", ok=False, intr=False)),
                 (2500, "stop", {})])
    check("approved then failed is approved, not declined",
          dict(a.approval_kind) == {"approved": 1}, dict(a.approval_kind))

    a = outcome([(0, "pre", dict(bash, uid="u3")), (5, "note", ask),
                 (300, "denied", dict(bash, uid="u3")), (500, "stop", {})])
    check("an auto-mode refusal is not counted as the person's decision",
          dict(a.approval_kind) == {"auto_denied": 1}
          and a.permission_approved.value is None, dict(a.approval_kind))

    a = outcome([(0, "pre", dict(bash, uid="u4")), (0, "note", ask),
                 (5000, "post", dict(bash, uid="u4", ok=True, ms=4000)),
                 (6000, "stop", {})])
    check("the tool's own run time is taken out of the decision time",
          a.permission_latency.n == 1
          and abs(a.permission_latency.mean - 1.0) < 0.01,
          a.permission_latency.mean)

    a = outcome([(0, "pre", dict(bash, uid="u6")), (0, "note", ask),
                 (5000, "post", dict(bash, uid="u6", ok=True, ms=0)),
                 (5500, "stop", {}),
                 (10000, "pre", dict(bash, uid="u7")), (10000, "note", ask),
                 (37000, "up", {})])
    check("a refusal is counted but never timed",
          dict(a.approval_kind) == {"approved": 1, "declined": 1}
          and a.permission_latency.n == 1
          and abs(a.permission_latency.mean - 5.0) < 0.01,
          (dict(a.approval_kind), a.permission_latency.n,
           a.permission_latency.mean))

    a = outcome([(0, "pre", dict(bash, uid="u5")),
                 (900, "fail", dict(bash, uid="u5", ok=False, intr=True)),
                 (1000, "stop", {})])
    check("Claude Code interruptions are now counted",
          a.interrupt_capable and a.interrupts == 1, a.interrupts)


def test_session_and_delegation_counts(home):
    """Start kind and subagent hand-offs are counted from the right fields."""
    print("\nSession start kind and subagent delegation are counted correctly")
    from lib.metrics import Analysis

    payloads = [
        ("SessionStart", {"source": "startup"}),
        ("SessionStart", {"source": "resume"}),
        ("SessionStart", {"source": "compact"}),
        # One real hand-off, as the main agent sees it ...
        ("PostToolUse", {"tool_name": "Agent", "tool_use_id": "toolu_D",
                         "tool_input": {"subagent_type": "general-purpose"}}),
        # ... and three calls the subagent makes itself, which Claude Code
        # stamps with the agent's type.
        ("PostToolUse", {"tool_name": "Read", "agent_type": "general-purpose",
                         "tool_input": {"file_path": "/p/a.py"}}),
        ("PostToolUse", {"tool_name": "Read", "agent_type": "general-purpose",
                         "tool_input": {"file_path": "/p/b.py"}}),
        ("PostToolUse", {"tool_name": "Bash", "agent_type": "general-purpose",
                         "tool_input": {"command": "ls"}}),
    ]
    a = Analysis()
    for i, (event, extra) in enumerate(payloads):
        payload = dict({"hook_event_name": event, "session_id": "d%d" % (i // 3),
                        "cwd": "/p"}, **extra)
        record = hook.build_record(event, payload, "claude")
        record["t"] = 1000 * (i + 1)
        a.feed(record)
    a.finish()
    kinds = dict(a.start_kind)
    check("start kind is how the session began, not which tool sent it",
          kinds == {"startup": 1, "resume": 1, "compact": 1}, kinds)
    check("delegation counts hand-offs, not the subagent's own calls",
          a.subagent_calls == 1, a.subagent_calls)


def test_cli_name_spellings():
    """`--name ali` and `--name=ali` both reach the report command."""
    print("\nThe report name is accepted in both spellings")
    from lib import cli

    seen = []
    original = cli.COMMANDS["report"]
    cli.COMMANDS["report"] = (lambda args: seen.append(args.name) or 0,
                              original[1])
    try:
        first = cli.main(["report", "--name", "ali-rezaei"])
        second = cli.main(["report", "--name=ali-rezaei"])
    finally:
        cli.COMMANDS["report"] = original
    check("--name ali-rezaei is accepted", first == 0 and seen[:1] == ["ali-rezaei"],
          (first, seen))
    check("--name=ali-rezaei is accepted", second == 0 and seen[1:] == ["ali-rezaei"],
          (second, seen))


def _run_payloads(events, source):
    """Feed (event, payload, t_ms) through the hook and the analysis."""
    from lib.metrics import Analysis
    a = Analysis()
    records = []
    for event, extra, t in events:
        payload = dict({"hook_event_name": event, "session_id": "w1",
                        "cwd": "/p"}, **extra)
        record = hook.build_record(event, payload, source)
        if record is None:
            continue
        record["t"] = t
        records.append(record)
        a.feed(record)
    a.finish()
    return a, records


def test_verification_is_seen():
    """Checks are recognised wherever they sit in a command line."""
    print("\nTests and checks are recognised inside real command lines")
    cases = [
        ("cd /repo && python3 tests/test_all.py 2>&1 | tail -3", "test"),
        ("source .venv/bin/activate; python -m pytest -q", "test"),
        ("npm run test:unit", "test"),
        ("pnpm lint", "lint"),
        ("go test ./...", "test"),
        ("uv run pytest", "test"),
        ("bash -lc \"cd x && npx jest\"", "test"),
        (["bash", "-lc", "cargo test"], "test"),
        ("cd a && ls", "fs"),
        ("echo \"pytest && rm -rf /\"", "shell"),
        ("python3 - <<EOF\nimport pytest\nEOF", "run"),
    ]
    for command, expected in cases:
        got = hook.classify_command(command).get("cmd")
        check("%-44s -> %s" % (str(command)[:44], expected), got == expected, got)
    check("a quoted rm -rf is not a destructive command",
          not hook.classify_command('echo "rm -rf /"')["risky"])
    check("tail -f is not a destructive command",
          not hook.classify_command("tail -f log")["risky"])
    check("git push --force is a destructive command",
          hook.classify_command("cd r && git push --force")["risky"])


def test_codex_specifics():
    """Codex's patch tool and agent tool are read as what they are."""
    print("\nCodex: apply_patch is an edit, spawn_agent a delegation")
    patch = ("*** Begin Patch\n*** Update File: src/app.py\n@@\n-old line\n"
             "+new line\n+another rm -rf line\n*** End Patch")
    a, recs = _run_payloads([
        ("PreToolUse", {"tool_name": "apply_patch",
                        "tool_input": {"command": patch}}, 1000),
        ("PostToolUse", {"tool_name": "apply_patch",
                         "tool_input": {"command": patch},
                         "tool_response": "Success"}, 2000),
        ("PostToolUse", {"tool_name": "spawn_agent", "tool_input": {}}, 3000),
        ("PostToolUse", {"tool_name": "Bash",
                         "tool_input": {"command": "cd r && pytest"},
                         "tool_response": {"exit_code": 1}}, 4000),
    ], "codex")
    post = recs[1]
    check("apply_patch is a write step", post.get("grp") == "write", post)
    check("its lines are counted from the patch",
          (post.get("add"), post.get("del")) == (2, 1), post)
    check("its file gets a role, not a name", post.get("role") == "code"
          and "app.py" not in json.dumps(post), post)
    check("patch text is never classified as a command", "cmd" not in post
          and not post.get("risky"), post)
    check("the patch text is not stored", "new line" not in json.dumps(recs))
    check("spawn_agent counts as a delegation", a.subagent_calls == 1,
          a.subagent_calls)
    check("a non-zero exit code is a failure", recs[3].get("ok") is False,
          recs[3])


def test_cursor_specifics():
    """Cursor's own names and fields are read correctly."""
    print("\nCursor: success, duration, MCP names, edits, refusals")
    a, recs = _run_payloads([
        ("sessionStart", {"session_id": "w1"}, 500),
        ("preToolUse", {"tool_name": "Shell", "tool_use_id": "c1",
                        "tool_input": {"command": "cd r && npm test"}}, 1000),
        ("postToolUse", {"tool_name": "Shell", "tool_use_id": "c1",
                         "tool_input": {"command": "cd r && npm test"},
                         "tool_output": "SECRET OUTPUT", "duration": 1234},
         2000),
        ("postToolUse", {"tool_name": "MCP:search", "mcp_server_name": "docs",
                         "tool_input": {}}, 2500),
        ("postToolUse", {"tool_name": "Write", "tool_use_id": "c2",
                         "tool_input": {"file_path": "/p/a.py",
                                        "content": "x\ny\n"}}, 3000),
        ("afterFileEdit", {"file_path": "/p/a.py",
                           "edits": [{"old_string": "a", "new_string": "b\nc"}]},
         3001),
        ("postToolUseFailure", {"tool_name": "Delete", "tool_use_id": "c3",
                                "failure_type": "permission_denied",
                                "error_message": "SECRET ERR"}, 3500),
    ], "cursor")
    shell = recs[2]
    check("a Shell call is an execute step", shell.get("grp") == "execute",
          shell)
    check("a postToolUse is a success", shell.get("ok") is True, shell)
    check("its duration is read from `duration`", shell.get("ms") == 1234,
          shell)
    check("a test behind `cd` is recognised", shell.get("cmd") == "test", shell)
    check("MCP tools take the shared mcp__server__tool form",
          recs[3].get("tool") == "mcp__docs__search", recs[3])
    check("success rate is no longer stuck at zero",
          a.exit_ok.value == 1.0, a.exit_ok.value)
    check("edit lines are counted once, from afterFileEdit",
          (a.lines_added, a.lines_removed) == (2, 1),
          (a.lines_added, a.lines_removed))
    check("a refused call is not counted as a tool error",
          a.tool_errors.value == 0.0, a.tool_errors.value)
    check("Cursor sessions are left out of the start-kind count",
          dict(a.start_kind) == {}, dict(a.start_kind))
    blob = json.dumps(recs)
    check("no output or error text is stored",
          "SECRET" not in blob and "x\\ny" not in blob)


def test_timing_fixes():
    """Medians, per-line pauses, first checks and mode changes."""
    print("\nTimings are medians, and the empty timing metrics now fill")
    from lib.ingest import Stats
    st = Stats()
    for v in [1, 2, 3, 4, 1800]:
        st.add(v)
    check("the median ignores one long break",
          abs(st.median - 3) < 0.2, st.median)
    check("the mean is still available beside it", st.mean == 362.0, st.mean)

    edit = {"tool_name": "Edit", "tool_input": {"file_path": "/p/a.py",
            "old_string": "a", "new_string": "b\nc\nd"}}
    a, _ = _run_payloads([
        ("SessionStart", {"source": "resume", "model": "claude-opus-4-8[1m]",
                          "permission_mode": "default"}, 0),
        ("UserPromptSubmit", {"permission_mode": "default"}, 1000),
        ("PostToolUse", edit, 2000),
        ("Stop", {}, 3000),
        ("UserPromptSubmit", {"permission_mode": "acceptEdits"}, 11000),
        ("PostToolUse", {"tool_name": "Bash",
                         "tool_input": {"command": "cd p && pytest"}}, 12000),
        # A day later, in the same resumed session.
        ("UserPromptSubmit", {"permission_mode": "acceptEdits"}, 86_400_000),
        ("PostToolUse", {"tool_name": "Bash",
                         "tool_input": {"command": "make test"}},
         86_400_000 + 30_000),
    ], "claude")
    check("pause per changed line is filled (8 s over 4 lines)",
          a.pause_per_line.n == 1 and abs(a.pause_per_line.median - 2) < 0.1,
          (a.pause_per_line.n, a.pause_per_line.median))
    check("a permission-mode change is counted", a.mode_changes == 1,
          a.mode_changes)
    check("time to first check is per stretch of work, not per session",
          a.time_to_first_verify.n == 2 and a.time_to_first_verify.hi <= 30,
          (a.time_to_first_verify.n, a.time_to_first_verify.hi))
    check("the model keeps its [1m] suffix",
          dict(a.model_mix) == {"claude-opus-4-8[1m]": 1}, dict(a.model_mix))
    check("an image is an image, not 'other'",
          hook.classify_path("/p/shot.png")["role"] == "image")
    check("README.md is not an instruction file",
          "README.md" not in hook.INSTRUCTION_FILES)


def test_no_network_or_exec():
    """Read the syntax tree, not the prose.

    A comment that promises "no subprocess" must not be mistaken for a use of
    one, so this walks imports and call names rather than grepping text.
    """
    print("\nThere is no network code or dynamic execution")
    import ast

    banned_modules = {"socket", "urllib", "http", "requests", "subprocess",
                      "pickle", "ftplib", "smtplib", "telnetlib", "asyncio",
                      "multiprocessing", "ctypes", "marshal", "shelve"}
    banned_calls = {"eval", "exec", "compile", "__import__", "system",
                    "popen", "spawn", "fork", "execv", "execve"}

    for name in ("hook.py", "run.py", "setup.py", "lib/metrics.py",
                 "lib/ingest.py", "lib/report.py", "lib/review.py",
                 "lib/cli.py", "lib/install.py", "lib/config.py"):
        tree = ast.parse(open(os.path.join(ROOT, name), encoding="utf-8").read())
        hits = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                hits += [a.name for a in node.names
                         if a.name.split(".")[0] in banned_modules]
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in banned_modules:
                    hits.append(node.module)
            elif isinstance(node, ast.Call):
                target = node.func
                label = (target.id if isinstance(target, ast.Name)
                         else target.attr if isinstance(target, ast.Attribute)
                         else None)
                if label in banned_calls:
                    hits.append(label + "()")
        check("%s has no network or dynamic execution" % name, not hits, hits)


def main():
    home = tempfile.mkdtemp(prefix="devhook-test-")
    try:
        print("Hook verification suite")
        test_never_fails(home)
        test_stays_fast(home)
        test_bounded_output(home)
        test_no_text_retained(home)
        test_identifiers_are_keyed(home)
        test_classification()
        test_damage_tolerated(home)
        test_tally_bounded()
        test_analysis_memory(home)
        test_guard_blocks_leaks()
        test_real_bundle_is_clean(home)
        test_determinism(home)
        test_halts_when_slow(home)
        test_settings_safety()
        test_three_tools(home)
        test_codex_report_metrics()
        test_no_text_from_any_tool(home)
        test_installs_into_three_configs()
        test_permission_decisions()
        test_permission_request_is_attributable(home)
        test_claude_permission_events(home)
        test_session_and_delegation_counts(home)
        test_cli_name_spellings()
        test_verification_is_seen()
        test_codex_specifics()
        test_cursor_specifics()
        test_timing_fixes()
        test_no_network_or_exec()
        test_nothing_untranslated()
    finally:
        shutil.rmtree(home, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        for name in FAIL:
            print("  FAILED:", name)
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
