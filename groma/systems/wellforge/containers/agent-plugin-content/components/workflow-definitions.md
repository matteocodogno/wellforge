---
type: C4 Component
title: Workflow definitions
description: Declares each rigor tier's pipeline as data
status: stable
groma:
  id: workflow-definitions
  parent: agent-plugin-content
  technology: JSON
---

config/workflows holds spike.json, mvp.json and production.json (workflow/0.1) plus catalogue.json, the shared vocabulary of stages, roles, gates and goal types, and the two JSON schemas that describe them. They are the single declaration of what a tier runs; the validator checks them and the compiler turns them into plans. The commands' and skills' prose still describes the same pipeline for people, and tests compare the two.
