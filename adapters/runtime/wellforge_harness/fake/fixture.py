"""What the fake supplies to the runtime conformance suite (adapter-specific setup lives here).

`full_fixture()` is the fake as declared (everything with an operation, except isolation);
`reduced_fixture()` makes more capabilities unsupported, so the suite's negative paths run.
The suite never imports this module: a test hands the fixture to it.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable, Mapping, Sequence

from ..conformance.runtime_suite import RuntimeFixture
from ..interface import Artifact, Event, EventType, PermissionProfile, RuntimeAdapter, StartRequest
from . import scenario as _scenario
from .adapter import FakeAdapter

# probe key -> the scenario that plays it
PROBE_SCENARIOS: Mapping[str, str] = {
    "basic": "success", "long_running": "long_running", "denied_tool": "denied_tool",
    "resume_seed": "resume_seed", "timeout": "long_running", "interrupted": "interrupted",
    "malformed_terminal": "malformed_terminal", "duplicate_terminal": "duplicate_terminal",
    "cancel_race": "cancel_race"}

# What a reduced fake gives up: a minimal adapter with no cancel, resume or usage (isolation is
# already unsupported in the full fake).
REDUCED_OVERRIDES: Mapping[str, str] = {c: "unsupported" for c in ("cancel", "resume", "usage")}


def probes() -> dict[str, StartRequest]:
    out = {}
    for key, name in PROBE_SCENARIOS.items():
        kw: dict = {}
        if key == "timeout":
            kw["timeout_s"] = 1.0
        if key == "denied_tool":
            kw["permissions"] = PermissionProfile("read-only", ("Read",))
        out[key] = StartRequest(prompt=f"probe {key}", cwd="/tmp/conformance",
                                metadata={"scenario": name}, **kw)
    return out


def resume_kept_history(seed: Sequence[Event], cont: Sequence[Event]) -> bool:
    """The scripted continuation states how many turns of history it sees: at least the seed's."""
    for e in cont:
        if e.type is EventType.MESSAGE:
            m = re.fullmatch(r"history: (\d+) turns", str(e.data.get("text")))
            if m:
                return int(m.group(1)) >= 1
    return False


def harness_transcript(key: str) -> list[EventType]:
    """The event types the scripted harness writes for a probe, in order (parseable ones only)."""
    sc = _scenario.load(PROBE_SCENARIOS[key])
    return [EventType(s.wire["type"]) for s in sc.steps if s.wire is not None]


def fixture(overrides: Mapping[str, str] | None = None,
            only_probes: Iterable[str] | None = None) -> RuntimeFixture:
    overrides = dict(overrides or {})
    p = probes()
    if only_probes is not None:
        p = {k: v for k, v in p.items() if k in set(only_probes)}

    def factory() -> RuntimeAdapter:
        return FakeAdapter(overrides=overrides)

    def with_hook(hook: Callable[[RuntimeAdapter, str], None]) -> RuntimeAdapter:
        return FakeAdapter(overrides=overrides, on_pending=hook)

    return RuntimeFixture(
        factory=factory, declaration=FakeAdapter(overrides=overrides).declaration(), probes=p,
        resume_prompt="continue", resume_kept_history=resume_kept_history, denied_tool="Bash",
        harness_transcript=harness_transcript, factory_with_pending_hook=with_hook,
        expected_artifacts=(Artifact("plan.md", "file"),))  # what scenarios/success.json lists


def full_fixture() -> RuntimeFixture:
    return fixture()


def reduced_fixture() -> RuntimeFixture:
    return fixture(REDUCED_OVERRIDES)
