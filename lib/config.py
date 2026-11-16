"""Shared locations and analysis budgets.

The hot path keeps its own copies of these constants so that it imports
nothing; this module is for the analysis side, which may take its time.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hook  # noqa: E402  — single source of truth for paths and vocabulary

ROOT = hook.ROOT
EVENTS_DIR = hook.EVENTS_DIR
STATE_DIR = hook.STATE_DIR
SALT_FILE = hook.SALT_FILE
HALT_FILE = hook.HALT_FILE
SLOW_FILE = hook.SLOW_FILE
OUT_DIR = os.path.join(ROOT, "out")

# ── analysis budgets ─────────────────────────────────────────────────────────
# Analysis runs once, on demand, so it may be slower than the hook — but it
# still runs on the participant's laptop, so it stays bounded in memory.

MAX_EVENTS = 2_000_000      # stop reading past this many records
MAX_LINE_BYTES = 64 * 1024  # a longer line is damage, not data
MAX_FILE_BYTES = 64 << 20   # refuse to stream a file larger than this
MAX_SESSIONS = 2_000        # live per-session states held at once
MAX_KEYS = 2_000            # distinct keys kept in any one tally

# ── interpretation thresholds ────────────────────────────────────────────────

EPISODE_GAP_S = 15 * 60     # silence longer than this ends a unit of work
GLANCE_S = 2.0              # a pause shorter than this is not a reading pause
MAX_REVIEW_PAUSE_S = 30 * 60  # longer than this is a break, not review
MIN_OBSERVATIONS = 8        # fewer samples than this and a metric is withheld
