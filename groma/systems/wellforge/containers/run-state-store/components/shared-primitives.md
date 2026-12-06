---
type: C4 Component
title: Errors, canonical JSON and clock
status: stable
groma:
  id: shared-primitives
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/canonical.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/errors.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/clock.py
  technology: Python
description: The closed error codes, canonical JSON and injectable time
---

What every other component shares: the closed set of store error codes callers branch on, the canonical JSON and fingerprint rules used by requests, exports and replay, and the clock tests replace with a fake so no lease test sleeps.
