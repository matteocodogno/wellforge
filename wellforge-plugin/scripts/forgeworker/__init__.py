"""forgeworker - workspace and worker isolation (WF-008). Standard library only.

T1 ships the base modules: `errors` (the closed code set of plan §5.4), `clock` (sleep-inclusive
deadlines, injectable), `fs` (descriptor-based filesystem hardening) and `procid` (process
identity and verified signalling). T4 adds `dockerapi` (the Docker Engine client over a verified unix
socket: endpoint policy and peer allowlist, plan §19 A1), T5 `fence` (per-attempt locks, seal, journal,
roles; plan §5.2, §8.1-8.5), T6 `runtime` (the runtime ledger, continuity, retirement), T7 `quiesce`,
`inspector` and `reconcile` (settlement and the worker's `reconcile_attempt`, the one sealing protocol of
plan §19 A2). The runtime SQLite rule of forgerun does not apply here: `forgerun` is imported lazily, only
by the modules that talk to the store.
"""
from . import clock, dockerapi, errors, fence, fs, inspector, procid, quiesce, reconcile, runtime
from .errors import CODES, WorkerError

API_VERSION = "0.1"

__all__ = ["API_VERSION", "CODES", "WorkerError", "clock", "dockerapi", "errors", "fence", "fs", "inspector",
           "procid", "quiesce", "reconcile", "runtime"]
