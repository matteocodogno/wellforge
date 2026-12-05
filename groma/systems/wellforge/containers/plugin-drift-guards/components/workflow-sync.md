---
type: C4 Component
title: Workflow sync
status: stable
groma:
  id: workflow-sync
  parent: plugin-drift-guards
  code:
    - scanner: python
      file: scripts/workflow-sync.py
  technology: Python
description: Regenerates and drift-checks everything derived from a canonical source
---

workflow-sync.py sync writes, deterministically, the schema-subset copy, the compiled plans, the tier goldens and three generated blocks inside hand-written files (the tier table in the rigor-tiers skill, the check table in the quality-gates skill, the done-gate conditions in the done command); check regenerates them in memory and exits 1 naming any file that differs and the command that fixes it. It runs in CI and in check-all.sh so a derived artifact cannot drift from its source.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [scripts/workflow-sync.py](../../../../../../scripts/workflow-sync.py) | [wellforge-plugin/scripts/workflow.py](../../../../../../wellforge-plugin/scripts/workflow.py) | Compiles and renders with | Subprocess |
| [scripts/workflow-sync.py](../../../../../../scripts/workflow-sync.py) | [wellforge-plugin/scripts/schema_subset.py](../../../../../../wellforge-plugin/scripts/schema_subset.py) | Regenerates | File copy |
| [scripts/workflow-sync.py](../../../../../../scripts/workflow-sync.py) | [adapters/runtime/wellforge_harness/schema.py](../../../../../../adapters/runtime/wellforge_harness/schema.py) | Copies from | File copy |
| [scripts/workflow-sync.py](../../../../../../scripts/workflow-sync.py) | [Workflow compiled plans](../../agent-plugin-content/components/workflow-compiled-plans.md "workflow-compiled-plans") | Regenerates | JSON files |
| [scripts/workflow-sync.py](../../../../../../scripts/workflow-sync.py) | [Workflow definitions](../../agent-plugin-content/components/workflow-definitions.md "workflow-definitions") | Reads | JSON files |
