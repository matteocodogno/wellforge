---
type: C4 Component
title: forge-run CLI
status: stable
groma:
  id: forge-run
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forge-run.py
  technology: Python
description: Command line over the forgerun package
---

Parses arguments and JSON inputs, calls the public store API and prints canonical JSON. It holds no state logic. Exit codes: 0 ok, 1 refused, 2 usage, 3 store unavailable. Verbs: doctor, info, run, task, event, effect, fact, recover, resolve, export, import, replay.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forge-run.py](../../../../../../wellforge-plugin/scripts/forge-run.py) | [wellforge-plugin/scripts/forgerun/store.py](../../../../../../wellforge-plugin/scripts/forgerun/store.py) | Calls | Python import |
