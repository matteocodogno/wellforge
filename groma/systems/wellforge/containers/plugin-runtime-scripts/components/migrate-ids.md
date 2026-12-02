---
type: C4 Component
title: Id migration
status: stable
groma:
  id: migrate-ids
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/migrate-ids.py
  technology: Python
description: Renames legacy sequential spec and ADR ids to date ids
---

Dry run by default; with --apply it renames specs/NNN-slug/ and docs/adr/NNNN-title.md to date ids on a clean tree, rewrites every reference, records old to new in .forge/id-migration.json and leaves the result staged for one reviewable commit. Offered by /wellforge:upgrade.
