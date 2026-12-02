---
type: C4 Component
title: Self CI workflow
status: draft
groma:
  id: self-ci-workflow
  parent: repo-release-and-ci
---

.github/workflows/ci.yml, the one workflow with real triggers: lints this repo's own commits, keeps history linear, guards drift, smoke-tests all six presets by scaffolding each and running their gates, and upgrades every preset from the last release with copier update. A release tag waits on its release-guard job. The reusable gates only ever run from generated projects.
