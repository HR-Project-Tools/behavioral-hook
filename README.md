# Behavioural telemetry hook

If you received this tool for a study, start with the [participant guide](PARTICIPANT_GUIDE.md).

A hook is a short program that a coding tool calls by itself, at the moment
each event happens, handing it the details of that event. This hook installs on
a developer's own machine, records **how the work was done**, processes
everything locally, and produces a report made entirely of numbers.

It works with **Claude Code, Codex CLI and Cursor**. Each has its own hook
system, its own event names and its own payload fields; the hook speaks all
three and normalises them into one record, so a developer who uses two tools
produces one comparable dataset.

It exists because the history a coding tool leaves behind keeps the **result**
of the work — which file changed, which command ran — while the work itself
happens in a moment that the history does not preserve. How long the developer
paused over an output. What they answered when asked for permission. Whether a
test ran *before* moving on, or afterwards. The hook is called in that moment,
so it can see those things.

---

## Requirements

| | |
|---|---|
| Operating system | macOS, Linux or Windows |
| Coding tool | Claude Code, Codex CLI or Cursor 1.7+ (any, or several) |
| Software | Python 3.9 or newer |
| External packages | none — nothing is installed |
| Network access | not required; the hook has no network code at all |
| Administrator rights | not required |

---

## Step by step

### 1. Get the package onto your machine

Put this folder anywhere you like. After installing, do not move it — the
registration records an absolute path.

```sh
git clone https://github.com/HR-Project-Tools/behavioral-hook.git
cd behavioral-hook
```

### 2. Check your Python

```sh
python3 --version        # must be 3.9 or newer
```

### 3. Install

```sh
./install.sh             # macOS and Linux
.\install.ps1            # Windows PowerShell
```

It detects which of the three tools you have and registers with each of them.
Every config file is backed up with a timestamp before anything changes, and
hooks belonging to other tools are left exactly as they were.

```
Hook installed
----------------------------------------------------
  Claude Code  12 events ->  /Users/you/.claude/settings.json
               backup: /Users/you/.claude/settings.json.backup-20261116-094132
  Cursor       10 events ->  /Users/you/.cursor/hooks.json
               backup: /Users/you/.cursor/hooks.json.backup-20261116-094132

  Not found on this machine, so skipped: Codex CLI
  Install one later and run this again to pick it up.

  Recording starts with your next session in each tool. Sessions
  already open are not covered.

  Status: ./wbt status     Remove: ./uninstall.sh
```

In practice Claude Code re-reads its settings while running, so recording
usually begins straight away, even in a session that was already open. Codex
and Cursor have not been observed, so the message stays cautious: treat "from
the next session" as the promise and anything earlier as a bonus.

To register with one tool only:

```sh
./install.sh --tool=cursor
```

**Codex asks you to trust the hook.** On its next start it will say hooks need
review. Run `/hooks`, approve it, and recording begins. Until you do, Codex
records nothing — this is Codex's own safety check, not a fault.

If the hook noticeably slows your machine, reinstall with `--light`. That drops
the single highest-frequency event, halving the per-tool-call cost at the price
of one metric (the permission approval rate).

```sh
./install.sh --light
```

### 4. Start a new session

Open a new session in your coding tool.

Claude Code was observed picking the hook up immediately in a session that was
already open, because it re-reads its settings while running. Opening a new
session is still the reliable way to be sure, and is required if `./wbt
status` shows no data after you have worked for a while.

### 5. Work normally

The regular hooks record as you work. For Codex approval outcomes and timing,
use the [tracked Codex session](#record-codex-approval-decisions). Metrics
depend on the events your coding tool emits and the actions you take.

Check in whenever you like:

```sh
./wbt status
```

```
Hook status
────────────────────────────────────────
  Data directory       /Users/you/.devhook
  Recording            active
  Stored data          41.5 KB
  Slow runs today      0 (budget 40)
```

### 6. Produce your report

At the end of the period, generate the bundle under your own name:

```sh
./wbt report --name yourname
```

```
Report written
────────────────────────────────────────
   /Users/you/.devhook/out/Hook_yourname.html
   /Users/you/.devhook/out/Hook_yourname.json

  Names from your environment that appear in the output:
    model_mix      claude-opus-5
    tool_calls     Bash
    tool_calls     Edit

  Before sending: open the HTML file, then run ./wbt review.
```

The name may contain only letters, digits, `-` and `_`, and must be 2 to 40
characters long.

### 7. Review before sending

Two things, in this order.

**Open the HTML file** in a browser and read it. It is your report; you should
know what it says before anyone else does.

**Run the review command**, which inspects every value in the bundle and tells
you exactly what would leave your machine:

```sh
./wbt review
```

```
What would be sent
────────────────────────────────────────
  Numbers              96
  Text labels          183
  True/false values    42

  Message text             none
  File contents            none
  File or project names    none (salted identifiers only)
  Command arguments        none (category only)

  OK    No raw text, file path or personal identifier found.

  These names come from your environment. If any is
  sensitive, do not send the bundle:
     mcp_servers    internal-billing-api
     model_mix      claude-opus-5
```

That last section matters. MCP server names are legitimate data — the study
wants to know which extensions were in use — but they come from *your*
environment and may name something internal. You see them here and decide.

### 8. Send

Send both files to the research team. Sending is manual and entirely yours:
the hook has no network code, so it cannot transmit anything on its own.

---

## What the output looks like

Two files, both named after you.

### `Hook_yourname.json`

The same results as structured data, for aggregate analysis across
participants. Six categories, forty metrics, each carrying the question it
answers and the number of observations behind it:

```json
{
  "schema": 1,
  "source": {"events_read": 4821, "damaged_lines": 0, "files": 7},
  "span": {"days": 7, "sessions": 23},
  "categories": [
    {
      "key": "timing",
      "title": "Timing",
      "items": [
        {
          "key": "pause_after_stop",
          "title": "Pause after the tool finishes",
          "question": "Once the tool stopped, how long did the developer wait?",
          "value": 18.4,
          "unit": "seconds",
          "n": 212,
          "thin": false
        }
      ]
    }
  ]
}
```

### `Hook_yourname.html`

The readable version of the same numbers: a self-contained page with no
scripts and no external references, grouped into the six categories. Each
metric shows its value, the question it answers, and how many observations
support it. A metric with too few observations is marked rather than quietly
presented as confident.

---

## The six categories

| Category | Metrics | What it shows |
|---|---|---|
| Timing | 9 | Intervals between events — whether output was read or skipped past |
| Decisions and real outcomes | 7 | What actually happened, not what was reported |
| Event ordering | 4 | Where each action sits in the sequence |
| Working environment and session cycle | 8 | Instruction files, session starts and ends, settings changes |
| Volume and size | 8 | Scale of the work: operations, lines, file kinds |
| Method properties | 4 | Coverage, determinism, continuity |

One metric, **token and cost consumption**, is reported as *not available*: the
coding tool does not expose it to a hook. It is listed with that reason rather
than silently omitted.

**Timings are medians.** Pauses are heavily skewed: most last seconds and a
few last half an hour, so a mean describes the rare long pause rather than the
usual one. Each timing shows its median, with the value nine in ten fall under
beside it; the mean is kept in the JSON bundle. Pauses longer than 30 minutes
are breaks and are not counted at all.

**How a check is recognised.** Agents rarely run a bare `pytest`; they write
`cd repo && python -m pytest -q`, `npm run test:unit` or
`bash -lc "go test ./..."`. Every part of a command line is classified, and a
test or lint anywhere in it makes the line a check. Only the kind is stored,
never the command. "Time to first check" is measured from the start of each
stretch of work (a gap of 15 minutes ends one), because a resumed session can
span several days.

**The same step under three names.** Each tool names its tools differently:
Claude Code's `Bash` is Codex's `Bash` and Cursor's `Shell`; an edit is
`Edit`/`Write` in Claude Code, `apply_patch` in Codex and `Write` in Cursor;
handing work to a subagent is `Agent`, `spawn_agent` and `Task`. All of them
map to the same kinds of step, so the three tools are measured alike. Codex
patches are counted line by line from the patch itself; Cursor's edits are
counted from its `afterFileEdit` event.

**How a permission decision is known.** A permission request is recorded the
moment it is raised, before anyone has answered it, so the record itself
cannot say what was chosen. For Claude Code and Cursor, the analysis reads
the answer from what followed: if the call then ran, it was approved; if the
turn ended without it running, it was declined or interrupted. Requests still
open when recording stopped are reported as unresolved and excluded from the rate.
For Codex, outcomes and timing come from matched App Server responses captured
by the tracked client or bridge. Hook requests alone are counted but never
used to infer a person's decision.

Claude Code's `PermissionRequest` event is what marks a request: it fires the
moment the prompt appears. Its `Notification` arrives about six seconds later
and only if nobody has answered, so relying on it would miss every quick
decision and see only the slow ones. A call that was approved and then failed
reaches `PostToolUseFailure` rather than `PostToolUse`, and counts as approved.
Refusals by auto mode's classifier are recorded separately and kept out of the
person's rate, because nobody was asked. Cursor can report a refused call as a failure of
type `permission_denied`; that is counted as a refusal, not as an error.

Decision time is measured for approvals only. No event marks the moment
someone refuses, and Claude Code does not even end the turn after a refusal,
so the next thing recorded is usually the person's next message. Timing a
refusal would measure how long they took to write again: a live test gave
27 seconds for a refusal against 5 and 7 for the approvals beside it.

To check this against a real session on your own machine:

```sh
python3 tests/live_permission_check.py start
# ...in a new Claude Code session: approve one command, refuse one,
#    and approve one that fails...
python3 tests/live_permission_check.py check
```

---

## Effect on your machine

The hook sits in the critical path of your work, so every design decision
follows from that one fact.

## Where it runs, and where it does not

Hook configuration is per user, not per window, so the same file serves every
surface of a given tool. That holds for all three. What differs is which
surfaces consult it at all.

| Surface | Records? | Why |
|---|---|---|
| Claude Code in a terminal | yes | reads `~/.claude/settings.json` |
| Claude Code in VS Code or JetBrains | yes | same engine, same file |
| Claude Code desktop app | yes | same engine, same file |
| **Claude Code on claude.ai/code** | **no** | runs in a cloud container; your local config is never read |
| Cursor (the editor) | yes | reads `~/.cursor/hooks.json` |
| Codex CLI in a terminal | yes | reads `~/.codex/hooks.json` |
| **Codex IDE extension** | **unverified** | see below |
| **Codex cloud / Work Cloud** | **no** | OpenAI documents that command hooks from local configuration do not run in that mode |

**The Codex IDE extension is the one genuine unknown.** Sources agree the
extension reads the same `~/.codex` configuration as the CLI, but disagree on
whether the hooks engine actually fires there. We have not been able to test
it. If a participant works mainly through the Codex extension rather than the
terminal, check `./wbt status` after a day: if the stored size has not grown,
the hooks are not firing and that participant should use the CLI instead.

**Cursor autocomplete is deliberately not recorded.** Cursor offers `Tab`
events that fire on every inline completion — potentially hundreds a minute.
Registering them would break the latency budget this hook is built around, so
only Agent events are registered. Tab-driven work is therefore invisible here.

### Record Codex approval decisions

On macOS or Linux, install the Codex hooks and start a tracked session in one step:

```sh
./install.sh --run-codex
```

For later sessions, use `./wbt codex` from the project. Enter your prompts in
the terminal and choose approve or deny when Codex requests approval. Type
`/exit` to write `Hook_codex_approvals.html` and its JSON companion to the
report directory. For a single prompt and a named report, run
`./wbt codex --name approval-test "your prompt"`.

For a client that lets you configure its Codex App Server stdio command, launch
the server through this bridge:

```sh
python3 /absolute/path/to/behavioral-hook/codex_approval_bridge.py
```

Use that command as the client's App Server executable and arguments. Additional
arguments are passed to `codex app-server`. Approve or decline a command or file
change in that client, then run `./wbt report --name your-name`. The report uses
matched responses to calculate the approval rate, outcomes, and elapsed time.
The bridge works on its own connection. Approvals made in the standard Desktop
app and historical hook records are outside its coverage.

Where each tool keeps its configuration:

| Tool | Config file | Events registered |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | 12 |
| Codex CLI | `~/.codex/hooks.json` | 10 |
| Cursor | `~/.cursor/hooks.json` | 10 |

Cursor also offers `beforeShellExecution` and `afterShellExecution`, which are
deliberately not registered: its `preToolUse` and `postToolUse` already fire
for every shell command, so the shell events would double the hook's cost per
command for no extra information. `afterFileEdit` is registered because it is
the only event that carries Cursor's edit list, from which lines are counted.

Verified on 2026-11-16 across every platform and interpreter the study
covers. The suite ran on each; these are the figures it measured there.

| Platform | Net cost per call | p90 | Slowest of 25 | Checks |
|---|---|---|---|---|
| Ubuntu 22.04, Python 3.9 | **7.1 ms** | 17.0 ms | 22.3 ms | 127 passed |
| Ubuntu 26.04, Python 3.12 | **13.5 ms** | 33.3 ms | 34.8 ms | 127 passed |
| macOS, Python 3.9 | **11.2 ms** | 40.5 ms | 59.8 ms | 127 passed |
| macOS, Python 3.12 | **4.2 ms** | 79.3 ms | 92.7 ms | 127 passed |
| Windows, Python 3.9 | **28.0 ms** | 58.4 ms | 64.4 ms | 125 passed |
| Windows, Python 3.12 | **20.8 ms** | 82.1 ms | 101.2 ms | 125 passed |

Net cost is the hook's own overhead above starting a bare interpreter,
measured as the median of 25 paired differences. Windows costs roughly twice
what the others do, because creating a process there is inherently more
expensive than fork/exec — not because the hook does more work.

Two checks are skipped on Windows: POSIX file-mode bits, which carry no
meaning there, which is why its total is 125 rather than 127.

| | Measured |
|---|---|
| Size per event | 160 bytes |
| Peak memory, analysing 120,000 events | under 64 MB |
| 400 concurrent invocations | 0 corrupted records |

How that is achieved:How that is achieved:

* **The import list is deliberately tiny.** `re`, `typing`, `pathlib`, `enum`,
  `dataclasses` and `secrets` each cost milliseconds of interpreter start-up
  and none is needed. `hook.py` imports nothing from `lib/`; the analysis side
  imports *it* instead, so the classification tables have one definition.
* **It runs under `-I -S`**, skipping site initialisation and making the hook
  immune to anything installed in your site-packages.
* **Nothing can block.** No network, no subprocess, no lock, no fsync, no
  retry. Every path through `main` returns 0.
* **Hard ceilings.** 2 KB per event, 8 MB per day, 1 MB read from stdin.
* **It stands down by itself.** The hook times its own work; if it exceeds
  250 ms more than 40 times in one day it stops for the rest of that day and
  resumes automatically tomorrow. `./wbt status` shows this.

---

## Commands

```sh
./wbt status                  # is recording active, how much is stored
./wbt analyze                 # compute every metric, print a summary
./wbt report --name yourname  # write Hook_yourname.html and .json
./wbt review                  # show exactly what would be sent
./wbt resume                  # resume after a stand-down
./wbt purge --yes             # delete every record stored locally
```

On Windows use `wbt.cmd` in place of `./wbt`.

## Removing it

```sh
./uninstall.sh                # unregisters only; your data is left alone
./wbt purge --yes             # deletes the data too
```

`uninstall.sh` removes only this installation's entries and leaves every other
hook and setting untouched.

---

## Privacy

Message text is never read. File and project names are read, converted to a
keyed digest and dropped. Command arguments are never stored. The full account,
with the automated check that defends each claim, is in [PRIVACY.md](PRIVACY.md).

## Verification

```sh
python3 tests/test_all.py
```

81 checks, grouped by the promise each one defends: the hook stays quiet,
stays bounded, retains no text, and does not damage the settings file it was
asked to edit.

There is no CI. Nothing runs these for you, so run them yourself before
calling a change done — and on every platform your colleagues use, because
that is where the failures have actually been.

Found exactly that way: `resource` does not exist on Windows; Windows
consoles cannot encode non-ASCII by default; POSIX file-mode bits mean
nothing there; and a timing test that subtracted two separately-measured
medians reported 27ms of cost for a module that takes 0.66ms to import.

The table above records the last full cross-platform run. If you change
anything that could affect it, that table is stale until someone re-runs the
suite on each platform.

```sh
python3 tests/test_install_matrix.py   # the installer, against all three config shapes
```

## Layout

```
hook.py        the hot path — standalone, minimal imports, never blocks
run.py         launcher for the analysis commands
setup.py       registration and removal in settings.json
lib/config.py  paths and ceilings
lib/ingest.py  bounded streaming reader, tolerant of damaged lines
lib/metrics.py six categories of metric, one pass, bounded accumulators
lib/review.py  the output guard — catches paths, addresses and raw text
lib/report.py  the self-contained HTML report
lib/cli.py     the commands
tests/         81 checks
```
