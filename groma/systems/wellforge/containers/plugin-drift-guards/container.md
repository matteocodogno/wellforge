---
type: C4 Container
title: Repo self-checks
status: stable
groma:
  id: plugin-drift-guards
  parent: wellforge
---

Self-checks that fail the repo's CI when something that ships drifts from what it claims: the plugin's docs, model routing and session-injection budget, the TypeScript examples in the stack skills, the presets rendered into a subdirectory, and reusable workflows that must stay callable from other repositories. Run by mise run check and CI, never by users of the plugin.
