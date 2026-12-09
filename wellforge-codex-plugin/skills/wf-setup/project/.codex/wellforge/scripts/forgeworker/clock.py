"""Deadline clocks (plan §8.5). Standard library only.

Correctness never depends on a clock: deadlines bound liveness (waits, budgets, the verifier
deadline D_v), never safety. Every deadline uses a **sleep-inclusive monotonic** clock, so a
deadline crossed while the machine slept is expired on wake:

* macOS: `clock_gettime(CLOCK_MONOTONIC)`. Apple's clock_gettime(3) states it "will continue to
  increment while the system is asleep"; the sleep-excluding source is `CLOCK_UPTIME_RAW` and
  is never used here, nor is `time.monotonic()` (on macOS it is `mach_absolute_time`, which
  does not count sleep). UNVERIFIED at runtime: the machine cannot be put to sleep from a test;
  the documentation is what is relied on (plan §8.5 verifies it on Apple Silicon in T3).
* Linux: `CLOCK_BOOTTIME` (includes suspend) when the interpreter exposes it. Without it
  (Python < 3.7 or an exotic kernel) the fallback is `CLOCK_MONOTONIC`, which does NOT count
  suspend: the clock then reports `sleep_inclusive = False` so `doctor` can refuse autonomous use.
* Any other platform: `CLOCK_MONOTONIC`, reported `sleep_inclusive = False` (unverified).

Clocks are injectable: `FakeClock` moves only when told to, so sleep/wake jumps are tests.
"""
from __future__ import annotations

import math
import sys
import time

from .errors import WorkerError


def select_source(platform, time_module):
    """(clock name, clock id, sleep_inclusive) for a platform string and a `time`-like module."""
    mono = getattr(time_module, "CLOCK_MONOTONIC")
    if platform == "darwin":
        return ("CLOCK_MONOTONIC", mono, True)
    if platform.startswith("linux"):
        boot = getattr(time_module, "CLOCK_BOOTTIME", None)
        if boot is not None:
            return ("CLOCK_BOOTTIME", boot, True)
    return ("CLOCK_MONOTONIC", mono, False)


class MonotonicClock:
    """The sleep-inclusive monotonic clock, in float seconds from an arbitrary origin."""

    def __init__(self):
        self.source, self._id, self.sleep_inclusive = select_source(sys.platform, time)

    def now(self):
        return time.clock_gettime(self._id)


class FakeClock:
    """Deterministic clock for tests; time moves only when told to (no sleeping). `advance`
    models any jump, including a sleep/wake."""

    sleep_inclusive = True
    source = "fake"

    def __init__(self, start=0.0):
        self._t = float(start)

    def now(self):
        return self._t

    def advance(self, seconds):
        if not (isinstance(seconds, (int, float)) and math.isfinite(seconds)) or seconds < 0:
            raise ValueError("a clock only moves forward by a finite amount: %r" % (seconds,))
        self._t += seconds
        return self._t


def _budget(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
            or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("a deadline budget is a finite number of seconds >= 0: %r" % (seconds,))
    return float(seconds)


class Deadline:
    """An absolute point on a clock. Expired when `clock.now() >= end`."""

    def __init__(self, clock, seconds):
        self.clock = clock
        self.end = clock.now() + _budget(seconds)

    def remaining(self):
        return max(0.0, self.end - self.clock.now())

    def expired(self):
        return self.clock.now() >= self.end

    def check(self, op):
        """Raise `timeout` when expired: call before every step that must not run late."""
        if self.expired():
            raise WorkerError("timeout", "deadline expired before %s" % op, {"op": op})

    def child(self, seconds):
        """A deadline of `seconds`, never later than this one."""
        return Deadline(self.clock, min(_budget(seconds), self.remaining()))


class TimeoutsInvalid(ValueError):
    """A configuration fault (plan §8.5: "validated at start-up, refused otherwise"). Not a
    WorkerError code: the closed set of plan §5.4 has none for it."""


class Timeouts:
    """connect 2 s < T_op 30 s <= T_boot 30 s < T_v 90 s < D_v 300 s <= 3600 s;
    lease >= 3 x (T_boot + T_op)."""

    def __init__(self, connect=2, t_op=30, t_boot=30, t_v=90, d_v=300, lease=None):
        self.connect = connect
        self.t_op = t_op
        self.t_boot = t_boot
        self.t_v = t_v
        self.d_v = d_v
        self.lease = 3 * (t_boot + t_op) if lease is None else lease

    def validate(self):
        vals = (self.connect, self.t_op, self.t_boot, self.t_v, self.d_v, self.lease)
        for v in vals:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise TimeoutsInvalid("timeouts must be finite and positive: %r" % (vals,))
        if not (self.connect < self.t_op <= self.t_boot < self.t_v < self.d_v <= 3600):
            raise TimeoutsInvalid("need connect < T_op <= T_boot < T_v < D_v <= 3600: %r" % (vals[:5],))
        if self.lease < 3 * (self.t_boot + self.t_op):
            raise TimeoutsInvalid("lease %r < 3 x (T_boot + T_op)" % (self.lease,))
        return self
