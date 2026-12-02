---
type: C4 Component
title: OTel cost sink
status: stable
groma:
  id: otel-sink
  parent: plugin-runtime-scripts
  code:
    - scanner: python
      file: wellforge-plugin/scripts/otel-sink.py
  technology: Python, OTLP/HTTP JSON
description: Local receiver for Claude Code's cost events
---

Listens on 127.0.0.1 for the OpenTelemetry log events Claude Code emits, including cost_usd per API call, and spools them so run reports can show measured rather than estimated cost per agent. Started detached by the session-start hook when OTel export is on; binds without a DNS lookup.
