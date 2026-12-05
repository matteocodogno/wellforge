---
type: C4 Component
title: Workflow validator
status: stable
groma:
  id: workflow-validator
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/workflow.py
  technology: Python
description: Validates tier workflow definitions and compiles their plans
---

workflow.py validate checks the tier definitions and the catalogue against their schema and runs 35 named plan rules over data only: agent frontmatter, forge-state's GATE_CONDITIONS and the policy configs (spec-frontmatter schema, rigor-budgets.yml, security-triggers.yml, model-routing.yml and model-tiers.yml); compile turns a fully validated tier into its deterministic plan; render prints a tier's pipeline as Markdown; rules lists the rules. Exit 3 means some rules could not be checked and is never success. It compares no command or skill prose; the repository's tests do that.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [wellforge-plugin/scripts/workflow.py](../../../../../../wellforge-plugin/scripts/workflow.py) | [wellforge-plugin/scripts/forge-state.py](../../../../../../wellforge-plugin/scripts/forge-state.py) | Reads gate conditions from | importlib |
| [wellforge-plugin/scripts/workflow.py](../../../../../../wellforge-plugin/scripts/workflow.py) | [wellforge-plugin/scripts/schema_subset.py](../../../../../../wellforge-plugin/scripts/schema_subset.py) | Validates schemas with | Python import |
| [wellforge-plugin/scripts/workflow.py](../../../../../../wellforge-plugin/scripts/workflow.py) | [Workflow definitions](../../agent-plugin-content/components/workflow-definitions.md "workflow-definitions") | Validates and compiles | JSON files |
| [wellforge-plugin/scripts/workflow.py](../../../../../../wellforge-plugin/scripts/workflow.py) | [Workflow compiled plans](../../agent-plugin-content/components/workflow-compiled-plans.md "workflow-compiled-plans") | Compiles into | JSON files |
