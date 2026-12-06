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

One reconciliation pass over expired leases and unresolved attempts and effects. It asks a caller-supplied session probe and effect verifier and resolves only on an observation; an exception, a timeout or an unknown answer resolves nothing and goes to needs_human. Writes are compare-and-set, a second pass over unchanged state writes nothing, a plan switch request is never honoured, and a person decides with resolve: from needs_human a task is made ready only by naming its open attempt and deciding every effect, and from recovery_required a person can only end a task or run administratively, which leaves attempts and effects unresolved and recorded.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forgerun/recovery.py](../../../../../../wellforge-plugin/scripts/forgerun/recovery.py) | [wellforge-plugin/scripts/forgerun/store.py](../../../../../../wellforge-plugin/scripts/forgerun/store.py) | Records through | Python import |
