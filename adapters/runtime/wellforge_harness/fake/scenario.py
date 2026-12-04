"""Scenario files for the fake runtime adapter: load, validate, name.

A scenario is data (fake/scenarios/<name>.json, shaped by fake/scenario.schema.json). The schema
subset validator has no `oneOf`, so "a step is exactly one of wire, raw, eof" and "time never
goes backwards" are checked here.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Mapping

from .. import schema as _schema
from ..interface import Artifact

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(HERE, "scenario.schema.json")
SCENARIO_DIR = os.path.join(HERE, "scenarios")

DEFAULT_USAGE_MODE = "cumulative"


class ScenarioError(ValueError):
    """A scenario does not validate. `problems` lists every reason."""

    def __init__(self, source, problems):
        self.source = source
        self.problems = list(problems)
        super().__init__(f"{source}: " + "; ".join(self.problems))


@dataclass(frozen=True)
class Step:
    at: float
    wire: Mapping[str, Any] | None = None  # {"type": ..., "data": {...}} before expansion
    raw: str | None = None
    eof: bool = False


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    steps: tuple[Step, ...]
    session_id: str | None = None
    usage_mode: str = DEFAULT_USAGE_MODE
    stderr: str | None = None
    launch_error: str | None = None
    cancel_at: float | None = None
    artifacts: tuple[Artifact, ...] = ()


def schema() -> dict:
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def validate(data) -> list[str]:
    """Every problem `data` has as a scenario (empty = valid)."""
    problems = _schema.validate(data, schema())
    if problems:
        return problems
    last = 0.0
    for i, step in enumerate(data["steps"]):
        kinds = [k for k in ("wire", "raw", "eof") if k in step]
        if len(kinds) != 1:
            problems.append(f"steps[{i}]: exactly one of wire, raw, eof is required, got {kinds}")
        if step["at"] < last:
            problems.append(f"steps[{i}]: time goes backwards ({step['at']} < {last})")
        last = max(last, step["at"])
    return problems


def parse(data, source="<memory>") -> Scenario:
    problems = validate(data)
    if problems:
        raise ScenarioError(source, problems)
    steps = tuple(Step(at=float(s["at"]), wire=s.get("wire"), raw=s.get("raw"),
                       eof=bool(s.get("eof", False))) for s in data["steps"])
    return Scenario(
        name=data["scenario"], description=data["description"], steps=steps,
        session_id=data.get("session_id"), usage_mode=data.get("usage_mode", DEFAULT_USAGE_MODE),
        stderr=data.get("stderr"), launch_error=(data.get("launch") or {}).get("error"),
        cancel_at=data.get("cancel_at"),
        artifacts=tuple(Artifact(a["path"], a["kind"]) for a in data.get("artifacts", [])))


def load(name: str, directory: str = SCENARIO_DIR) -> Scenario:
    path = os.path.join(directory, f"{name}.json")
    with open(path, encoding="utf-8") as fh:
        sc = parse(json.load(fh), source=path)
    if sc.name != name:
        raise ScenarioError(path, [f"scenario name {sc.name!r} must equal the file name {name!r}"])
    return sc


def names(directory: str = SCENARIO_DIR) -> list[str]:
    return sorted(n[:-5] for n in os.listdir(directory) if n.endswith(".json"))


def load_all(directory: str = SCENARIO_DIR) -> dict[str, Scenario]:
    return {n: load(n, directory) for n in names(directory)}
