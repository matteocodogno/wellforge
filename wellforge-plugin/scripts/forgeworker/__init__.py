"""forgeworker - workspace and worker isolation (WF-008). Standard library only.

T1 ships the base modules: `errors` (the closed code set of plan §5.4), `clock` (sleep-inclusive
deadlines, injectable), `fs` (descriptor-based filesystem hardening) and `procid` (process
identity and verified signalling). The runtime SQLite rule of forgerun does not apply here.
"""
from . import clock, errors, fs, procid
from .errors import CODES, WorkerError

API_VERSION = "0.1"

__all__ = ["API_VERSION", "CODES", "WorkerError", "clock", "errors", "fs", "procid"]
