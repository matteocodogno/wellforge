---
type: C4 Component
title: Skill example check
status: stable
groma:
  id: check-skill-examples
  parent: plugin-drift-guards
  code:
    - scanner: python
      file: scripts/check-skill-examples.py
  technology: Python, TypeScript compiler
description: Type-checks every TypeScript example in the Node stack skills
---

Extracts each ts/tsx block from the hono-ts-backend and react-ts-vite skills into a scratch project pinned to the presets' dependencies and runs tsc, with library imports injected and project names typed any. A lint pass fails zod 3 idioms in every block; --plant proves both halves catch what they claim.
