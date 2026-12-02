---
type: C4 Component
title: Workflow call check
status: stable
groma:
  id: check-workflow-calls
  parent: plugin-drift-guards
  code:
    - scanner: python
      file: scripts/check-workflow-calls.py
  technology: Python
description: Keeps reusable workflows callable from other repositories
---

Refuses a reusable workflow that calls another one by ./, which GitHub resolves against the caller's repository, and keeps template-drift's copy of the tracking-issue step identical to heartbeat-report's.
