"""Injectable clock. Timestamps are fixed-width UTC ISO-8601 with `Z`, so comparing the
stored strings compares the instants (lease expiry relies on that)."""
from __future__ import annotations

import datetime

_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def format_ts(dt) -> str:
    return dt.astimezone(datetime.timezone.utc).strftime(_FMT)


def parse_ts(text):
    return datetime.datetime.strptime(text, _FMT).replace(tzinfo=datetime.timezone.utc)


class Clock:
    """Protocol: `now()` returns a UTC timestamp string."""

    def now(self) -> str:  # pragma: no cover - interface
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> str:
        return format_ts(datetime.datetime.now(datetime.timezone.utc))


class FakeClock(Clock):
    """Deterministic clock for tests; time moves only when told to (no sleeping)."""

    def __init__(self, start="2026-01-01T00:00:00.000000Z"):
        self._dt = parse_ts(start)

    def now(self) -> str:
        return format_ts(self._dt)

    def advance(self, seconds) -> str:
        self._dt = self._dt + datetime.timedelta(seconds=seconds)
        return self.now()

    def set(self, ts) -> None:
        self._dt = parse_ts(ts)
