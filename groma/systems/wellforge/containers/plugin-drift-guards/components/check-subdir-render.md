---
type: C4 Component
title: Subdirectory render check
status: stable
groma:
  id: check-subdir-render
  parent: plugin-drift-guards
  code:
    - scanner: python
      file: scripts/check-subdir-render.py
  technology: Python, Copier
description: Renders every preset into a subdirectory of one repository
---

Generates all presets side by side under services/ and checks layout, prefixed paths, valid workflow YAML, per-project check names and heartbeat labels, and that invalid repo_path values are refused with the validator's message.
