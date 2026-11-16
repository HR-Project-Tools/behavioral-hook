---
name: behavioral-hook
title: Behavioural telemetry hook
owner: mehrn79
status: stable
summary: Records how a developer works with Claude Code, Codex and Cursor, in the moment, entirely on their own machine.
language: python
runtime: python >= 3.9
install: ./install.sh
usage: ./wbt status
test: python3 tests/test_all.py
collects_data: true
data_leaves_machine: false
repo: https://github.com/HR-Project-Tools/behavioral-hook
tags: [hook, telemetry, claude-code, codex, cursor]
---

# Behavioural telemetry hook

## The problem it solves

The history a coding tool leaves behind keeps the **result** of the work:
which file changed, which command ran. But the work happens in a moment, and
part of what is plain in that moment does not survive into the history — how
long the developer paused over an output, what they answered when asked for
permission, and whether a test ran *before* moving on or afterwards.

This hook is called in that moment, so it reaches exactly that part. It
collects 40 items across six categories and does all processing locally.

## How it works

Each of the three coding tools calls this program at its own lifecycle
points, handing it the event on standard input. The event names and field
names differ between them; the hook speaks all three and normalises them into
one record, so a developer using two tools produces one comparable dataset. The program turns that into numeric and categorical
values and appends them to a local file. Analysis is a separate step that runs
only when the developer asks for it.

Because this code sits in the critical path of someone's work, its import list
is deliberately small, it has hard ceilings, and it stands down for the rest of
the day if it exceeds its time budget more than 40 times.

| | Measured |
|---|---|
| Net cost per call (Linux / macOS / Windows) | 11.4 / 13.1 / 26.0 ms |
| Peak memory analysing 120,000 events | under 64 MB |

## Limitations

* **It does not know intent.** It records what happened, not why.
* **It does not interpret a pause.** The interval is measured; what filled it
  does not follow from the data.
* **It cannot see outside the tool.** Browser code review and manual edits are
  out of scope.
* **It does not judge final code quality.**
* **Codex must be told to trust it.** Until the participant approves it
  under `/hooks`, Codex records nothing. This is Codex's own safety check.
* **It has no token or cost figures** — the coding tool does not expose them
  to a hook, and the report says so explicitly.
