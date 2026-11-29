---
name: route-django-add-endpoint
max_turns: 8
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit]
tags: [routing]
---

Add a GET /version endpoint to the service that returns its version from pyproject.toml.

Work in the current directory, which is the repository root.
