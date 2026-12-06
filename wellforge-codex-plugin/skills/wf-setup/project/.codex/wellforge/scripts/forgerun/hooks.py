"""Named crash points — a no-op registry.

Production code calls `point("name")` at the places a crash matters. Nothing happens
unless a test driver process has called `install(name, action)`; the action is whatever
the driver wants (the crash suites pass one that terminates the process). Nothing outside
this process - no variable, file or argument - is consulted here, so no deployment can be
made to crash by configuration.
"""
from __future__ import annotations

_installed = {}


def install(name, action) -> None:
    _installed[name] = action


def clear() -> None:
    _installed.clear()


def point(name) -> None:
    action = _installed.get(name)
    if action is not None:
        action()
