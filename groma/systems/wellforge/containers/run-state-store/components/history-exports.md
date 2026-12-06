---
type: C4 Component
title: Exports and historical import
status: stable
groma:
  id: history-exports
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/export.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/importer.py
  technology: Python
description: Derived JSONL and v3 trace exports; read-only import of old traces
---

Exports are derived and never read back as state: the journal as JSONL, and a closed run as a wellforge-run/v3 trace, published atomically (an open run is refused). The importer brings a v1-v3 trace in as a read-only historical run with its original bytes and hash, and reconstructs nothing the trace did not record.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/forgerun/export.py](../../../../../../wellforge-plugin/scripts/forgerun/export.py) | [wellforge-plugin/scripts/forgerun/canonical.py](../../../../../../wellforge-plugin/scripts/forgerun/canonical.py) | Serialises with | Python import |
| [wellforge-plugin/scripts/forgerun/export.py](../../../../../../wellforge-plugin/scripts/forgerun/export.py) | [wellforge-plugin/scripts/run-report.py](../../../../../../wellforge-plugin/scripts/run-report.py) | Feeds v3 traces to | wellforge-run/v3 JSON |
| [wellforge-plugin/scripts/forgerun/importer.py](../../../../../../wellforge-plugin/scripts/forgerun/importer.py) | [wellforge-plugin/scripts/run-report.py](../../../../../../wellforge-plugin/scripts/run-report.py) | Validates shape with | importlib |
