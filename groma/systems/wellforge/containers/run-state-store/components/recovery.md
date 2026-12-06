---
type: C4 Component
title: Recovery
status: stable
groma:
  id: recovery
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/recovery.py
  technology: Python
description: Resolves what a crash or expired lease left, only on evidence
---

One reconciliation pass over expired leases and unresolved attempts and effects. It asks a caller-supplied session probe and effect verifier and resolves only on an observation; an exception, a timeout or an unknown answer resolves nothing and goes to needs_human. Writes are compare-and-set, a second pass over unchanged state writes nothing, a plan switch request is never honoured, and on a run that is not open it records a lapsed lease as an operational fact only (never reopens the run, makes a task ready, creates an attempt or calls the probe). A person decides with resolve, only in a run that allows it: from needs_human a task is made ready only while its run is open and only by naming its open attempt and deciding every effect; from recovery_required a person can only end a task or run administratively, which leaves attempts and effects unresolved and recorded. A waiting run is closed administratively only over terminal, never-started (abandoned) or ready tasks, never as completed, with ready tasks listed with their attempt history.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forgerun/recovery.py](../../../../../../wellforge-plugin/scripts/forgerun/recovery.py) | [wellforge-plugin/scripts/forgerun/store.py](../../../../../../wellforge-plugin/scripts/forgerun/store.py) | Records through | Python import |
