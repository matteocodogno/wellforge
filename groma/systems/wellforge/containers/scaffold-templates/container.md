---
type: C4 Container
title: Scaffold templates
status: draft
groma:
  id: scaffold-templates
  parent: wellforge
---

The Copier monorepo template (root copier.yml plus six presets: spring-kotlin-react, hono-react, rust-axum, python-django, go-service and pulumi-gcp-ts) that /wellforge:new generates from and /wellforge:upgrade re-templates. A project can be generated at the repository root or, through the repo_path answer, into a subdirectory as one of several projects sharing a repository. Its parts are listed below by what each does; the files are templated text, not WellForge's own code, so no scanner reads them and the container stays a draft.
