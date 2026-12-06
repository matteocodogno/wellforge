---
type: C4 Component
title: Crash points
status: stable
groma:
  id: hooks
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/hooks.py
  technology: Python
description: Named crash points, a no-op unless a test driver installs one
---

Places in the package where a crash matters, called by name. Nothing happens unless a test driver process installs an action for the name in its own process; no environment variable or file is read, so no deployment can be made to crash by configuration.
