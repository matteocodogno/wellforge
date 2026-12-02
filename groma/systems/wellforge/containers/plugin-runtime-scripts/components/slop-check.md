---
type: C4 Component
title: UI slop check
status: stable
groma:
  id: slop-check
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/slop-check.py
  technology: Python
description: Flags the tells that make a UI read as generated
---

Scans files, a diff since a ref or the tracked files of a repo for deterministic signs listed in slop-signs.yml (default palettes, placeholder copy, generic layouts) and reports each with its fix. Advisory unless --strict; used by the frontend agents and the ui-slop gate.
