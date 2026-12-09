---
type: C4 Container
title: Worker isolation (forgeworker)
status: stable
groma:
  id: worker-isolation
  parent: wellforge
  technology: Python, Docker Engine API
description: 'Workspace and worker isolation: one attempt per fenced workspace, on the host or in a container'
---

The forgeworker package and its command line, forge-worker.py (WF-008). It prepares an isolated workspace for one task attempt, runs the worker on the host or in a verified container runtime, fences and seals the attempt, and reconciles or cleans up what it left. Standard library only; it reaches the Docker daemon over a verified unix socket and talks to the forgerun store lazily. The command line holds no logic of its own: each verb maps to one library call. The deterministic layer ships the package and the CLI to every adapter next to forgerun. It is misconfiguration detection and containment for a trusted operator, not a sandbox against a hostile host.
