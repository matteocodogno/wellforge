---
type: C4 Component
title: Mutation report
status: stable
groma:
  id: mutation-report
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/mutation-report.py
  technology: Python
description: Says which wrong lines the tests would not catch
---

Reads a mutation-testing report from Stryker (JSON), PIT (mutations.xml) or cargo-mutants (outcomes.json), optionally narrowed to changed lines, and prints the surviving mutants as text, JSON, GitHub annotations or Markdown with the score. Used by the mutation gate and by agents reading a red run.
