---
type: C4 Component
title: Store API
status: stable
groma:
  id: store
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/store.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/lifecycle.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/__init__.py
  technology: Python
description: Runs, tasks, leases, effects and idempotent requests
---

The public face of the package: opening the store and every state-changing call. Each mutation is one short write transaction that commits the state change and its journal event together, checks lease holder, token and expiry in that same transaction, and looks up its request id first so a repeat returns the recorded result. Lifecycle transitions are validated in code against one transition table; the database's triggers guard only immutability and append-only history, not transitions. Runtime events are keyed by execution id and sequence; an external effect records its intent before it happens. Recovery, replay and the exports are separate components that use it.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forgerun/store.py](../../../../../../wellforge-plugin/scripts/forgerun/store.py) | [wellforge-plugin/scripts/forgerun/db.py](../../../../../../wellforge-plugin/scripts/forgerun/db.py) | Opens through | Python import |
| [wellforge-plugin/scripts/forgerun/store.py](../../../../../../wellforge-plugin/scripts/forgerun/store.py) | [wellforge-plugin/scripts/forgerun/canonical.py](../../../../../../wellforge-plugin/scripts/forgerun/canonical.py) | Fingerprints with | Python import |
