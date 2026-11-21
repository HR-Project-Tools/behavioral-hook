"""Reading the event store without letting it read us.

Every function here streams. Nothing loads a file into memory, nothing grows
without a ceiling, and a damaged line is counted and skipped rather than
raised — a hook that was interrupted mid-write must not cost the participant
their whole dataset.
"""

import math
import json
import os

from . import config


class Tally(dict):
    """A counter that refuses to grow without bound.

    Once `limit` distinct keys exist, further new keys are folded into a
    single `~other` bucket. Totals stay correct; only the long tail of rare
    keys loses its individual identity, which no metric here depends on.
    """

    def __init__(self, limit=config.MAX_KEYS):
        super().__init__()
        self.limit = limit
        self.overflow = 0

    OVERFLOW = "~other"

    def add(self, key, amount=1):
        if key is None:
            return
        if key not in self and len(self) >= self.limit:
            # The long tail folds into one bucket, which is always allowed to
            # exist: totals must stay correct even when identity is lost.
            self.overflow += amount
            key = self.OVERFLOW
        self[key] = self.get(key, 0) + amount


# Fine logarithmic bins for quantiles: each is 5% wider than the last, so a
# median read from them is within about 2.5% of the exact one, and a value
# range of a millisecond to a year needs only ~500 bins.
_QBASE = math.log(1.05)


class Stats:
    """Running count, sum, extremes and quantile bins — never the samples.

    Timings are heavily skewed: most pauses last seconds and a few last
    half an hour. A mean is dragged up by the few (the report once showed a
    330-second "typical" pause), so the reported figure is the median, read
    from bounded logarithmic bins rather than from a stored list of samples.
    """

    __slots__ = ("n", "total", "lo", "hi", "buckets", "_hist", "_q", "_zero")

    def __init__(self, buckets=None):
        self.n = 0
        self.total = 0.0
        self.lo = None
        self.hi = None
        self.buckets = buckets
        self._hist = [0] * (len(buckets) + 1) if buckets else None
        self._q = {}
        self._zero = 0

    def add(self, value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        if value != value:                      # NaN
            return
        self.n += 1
        self.total += value
        self.lo = value if self.lo is None else min(self.lo, value)
        self.hi = value if self.hi is None else max(self.hi, value)
        if value <= 0:
            self._zero += 1
        else:
            index = int(math.floor(math.log(value) / _QBASE))
            self._q[index] = self._q.get(index, 0) + 1
        if self._hist is not None:
            for i, edge in enumerate(self.buckets):
                if value < edge:
                    self._hist[i] += 1
                    break
            else:
                self._hist[-1] += 1

    @property
    def mean(self):
        return self.total / self.n if self.n else None

    def _at(self, k):
        """The k-th smallest sample (0-based), as its bin's geometric middle."""
        seen = self._zero
        if k < seen:
            return 0.0
        for index in sorted(self._q):
            seen += self._q[index]
            if k < seen:
                value = math.exp((index + 0.5) * _QBASE)
                return min(max(value, self.lo), self.hi)
        return self.hi

    def quantile(self, q):
        """The q-quantile (0..1), interpolated between neighbouring ranks."""
        if not self.n:
            return None
        rank = q * (self.n - 1)
        low = int(math.floor(rank))
        below = self._at(low)
        if rank == low:
            return below
        return below + (self._at(low + 1) - below) * (rank - low)

    @property
    def median(self):
        return self.quantile(0.5)

    def histogram(self):
        return list(self._hist) if self._hist is not None else None


class Ratio:
    """A share of a whole, carrying the denominator that justifies it."""

    __slots__ = ("hit", "n")

    def __init__(self):
        self.hit = 0
        self.n = 0

    def add(self, condition):
        self.n += 1
        if condition:
            self.hit += 1

    @property
    def value(self):
        return self.hit / self.n if self.n else None


def event_files(events_dir=None):
    """Day files, oldest first, skipping anything implausible."""
    directory = events_dir or config.EVENTS_DIR
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    out = []
    for name in names:
        if not (name.startswith("events-") and name.endswith(".jsonl")):
            continue
        path = os.path.join(directory, name)
        try:
            size = os.stat(path).st_size
        except OSError:
            continue
        if 0 < size <= config.MAX_FILE_BYTES:
            out.append(path)
    return out


def stream(events_dir=None):
    """Yield `(path, line)` for every line of every day file, in order."""
    for path in event_files(events_dir):
        try:
            handle = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                yield path, line


def read_all(events_dir=None, max_events=None):
    """Stream every record, newest ordering preserved per file.

    Memory is bounded by one line at a time. The returned report says how much
    was skipped so a damaged store shows up as a number rather than as silence.
    """
    limit = max_events or config.MAX_EVENTS
    report = {"read": 0, "damaged": 0, "oversize": 0, "truncated": False,
              "files": 0}
    seen_files = set()

    def generate():
        for path, line in stream(events_dir):
            if path not in seen_files:
                seen_files.add(path)
                report["files"] += 1
            if report["read"] >= limit:
                report["truncated"] = True
                return
            if len(line) > config.MAX_LINE_BYTES:
                report["oversize"] += 1
                continue
            line = line.strip()
            if not line or line[0] != "{":
                if line:
                    report["damaged"] += 1
                continue
            try:
                record = json.loads(line)
            except ValueError:
                report["damaged"] += 1
                continue
            if not isinstance(record, dict) or "t" not in record or "e" not in record:
                report["damaged"] += 1
                continue
            report["read"] += 1
            yield record

    return generate(), report
