"""forgerun - durable run state (WF-007). Standard library only.

Public API: `Store` and its errors, clocks and the version constants. WF-009 imports this
package (schema v3 adds its run requests, task execution rows and edges, approvals, budgets, deadlines,
usage, deliveries, run heads and node journal, and requeue / cancel_queued / reopen_run, API 0.2);
`forge-run.py` is a thin CLI over the same calls.
"""
from . import lifecycle, migrations
from .clock import Clock, FakeClock, SystemClock
from .errors import CODES, StoreError
from .store import Store, doctor
from . import canonical, export, importer, obligations, recovery, replay  # noqa: E402 - after store: recovery reads its plan validator

API_VERSION = "0.2"
SCHEMA_VERSION = migrations.SCHEMA_VERSION

__all__ = ["Store", "StoreError", "CODES", "Clock", "SystemClock", "FakeClock", "doctor",
           "API_VERSION", "SCHEMA_VERSION", "lifecycle", "obligations", "recovery", "replay", "export", "importer", "canonical"]
