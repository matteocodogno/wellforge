---
type: C4 Component
title: Replay
status: stable
groma:
  id: replay
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/replay.py
  technology: Python
description: Rebuilds the tables from the journal and compares
---

Applies the append-only journal to empty tables and reports every difference from the stored rows, and any journal problem, without repairing the store. It makes the journal the proof that the materialised tables mean what they say.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forgerun/replay.py](../../../../../../wellforge-plugin/scripts/forgerun/replay.py) | [wellforge-plugin/scripts/forgerun/lifecycle.py](../../../../../../wellforge-plugin/scripts/forgerun/lifecycle.py) | Applies rules of | Python import |
