---
type: C4 Container
title: Run-state store (forgerun)
status: stable
groma:
  id: run-state-store
  parent: wellforge
  technology: Python, SQLite
description: Durable, crash-tolerant run state in one local SQLite store
---

The forgerun package and its command line, forge-run.py. One local SQLite store per repository (in a private run-state directory under the git common directory, `<git-common-dir>/wellforge/run-state/`, shared by every worktree, never committed) holds runs, tasks, attempts, leases, runtime events, external-effect intents and an append-only journal. It is a library and CLI only: no existing command writes to it yet, and it schedules, dispatches and retries nothing (WF-009). Fencing protects store operations, not files or services (WF-008); the store is not tamper-proof (WF-010). It refuses a Python whose linked SQLite is older than 3.51.3.
