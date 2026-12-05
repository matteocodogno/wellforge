---
type: C4 Component
title: Schema subset validator (generated copy)
status: stable
groma:
  id: schema-subset-copy
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/schema_subset.py
  technology: Python
description: Plugin's generated copy of the stdlib JSON Schema validator
---

schema_subset.py is the stdlib JSON-Schema-subset validator copied byte for byte, under a header naming its source and sha256, from adapters/runtime/wellforge_harness/schema.py by workflow-sync. The copy exists because a marketplace install ships only wellforge-plugin/. Unknown keywords are errors, never passes. Edit the source and run sync, never this file.
