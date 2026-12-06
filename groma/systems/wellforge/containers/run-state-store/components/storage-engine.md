---
type: C4 Component
title: Storage engine
status: stable
groma:
  id: storage-engine
  parent: run-state-store
  code:
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/db.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/location.py
    - scanner: python
      file: wellforge-plugin/scripts/forgerun/migrations.py
  technology: SQLite
description: Where the store lives, how it opens and its schema
---

Resolves the store from the git common directory into its own private `wellforge/run-state/` directory (0700, files 0600, owner and symlink checked; the shared `wellforge/` parent is left alone) or the self-excluding fallback outside git, refuses a database left at the earlier location with `store_relocated`, refuses a SQLite older than 3.51.3 before creating any file, applies and reads back the pragmas (WAL, synchronous FULL, macOS fullfsync), provides the BEGIN IMMEDIATE write and snapshot read helpers, and migrates the forward-only schema in one transaction. A store that is inaccessible, corrupted or newer is refused with a distinct error and never replaced by an empty one.
