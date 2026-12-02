---
type: C4 Container
title: Adapter generators
status: stable
groma:
  id: adapter-generators
  parent: wellforge
---

Build-time generators that project the Claude Code plugin onto GitHub Copilot, OpenCode and OpenAI Codex, ship the deterministic layer into their output, and smoke-test it. The Claude Code plugin stays the source of truth; the committed Codex package is regenerated, never edited by hand.

## Relationships

| Source | Target | Description | Technology |
| --- | --- | --- | --- |
| [Adapter generators](container.md "adapter-generators") | [GitHub Copilot](../../../../externals/github-copilot.md "github-copilot") | Generates files for | File output |
| [Adapter generators](container.md "adapter-generators") | [OpenCode](../../../../externals/opencode.md "opencode") | Generates files for | File output |
