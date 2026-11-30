# Templates

[Copier](https://copier.readthedocs.io) templates, one per stack preset. They are versioned
**together**, by a repo-wide `vX.Y.Z` git tag — there is no per-preset tag series, and the
`templates/<name>/vX.Y.Z` scheme this file used to describe never existed. A release moves
every preset, which is why the table below has no version column: the answer is always the
newest `vX.Y.Z` (see [`docs/VERSIONING.md`](../docs/VERSIONING.md)).

| Preset | Stack |
|---|---|
| `spring-kotlin-react/` | Spring Boot 4 + Kotlin + jOOQ + Liquibase / React + TS + Vite |
| `hono-react/` | Hono + TS + Drizzle / React + TS + Vite |
| `python-django/` | Python service, backend only — Django + Django Ninja (OpenAPI) + Postgres via the ORM; uv, ruff, mypy strict, pytest; Testcontainers integration lane |
| `rust-axum/` | Rust service, backend only — Axum + Tokio + sqlx (Postgres, migrations) + utoipa OpenAPI; Testcontainers integration lane |
| `go-service/` | Go service, backend only — net/http (stdlib router) + pgx + sqlc (generated queries) + goose (migrations), OpenAPI checked against the routes; golangci-lint, race-detector tests; Testcontainers integration lane |
| `pulumi-gcp-ts/` | Pulumi Infrastructure-as-Code (TypeScript) on GCP — stacks, ComponentResources, CrossGuard policy, mock tests |
| `_shared/CONTRACT.md` | the binding contract every template must satisfy (questions, required files, versioning) |

Generate from the **repo root** (one copier.yml serves all presets — required for
`copier update` to work):

```bash
uvx copier copy --trust <wellforge repo/URL> <dest> --data preset=<preset>
```

— or use `/wellforge:new`, which interviews, recommends, generates, and verifies.
Upgrades: `/wellforge:upgrade` in a generated project (releases = repo-wide `vX.Y.Z` tags).

**One of several projects in a repository** (v0.18.0+): every preset's files live under
`template/{{ repo_path }}/`; the question `repo_path` (default `.`, the repository root) puts
the project in a subdirectory instead. The destination is then the repository root, and the
answers file goes inside the project:

```bash
uvx copier copy --trust <wellforge repo/URL> . --data preset=<preset> \
  --data repo_path=services/<slug> --answers-file services/<slug>/.copier-answers.yml
```

Only CI stays at the root (`.github/workflows/quality-<slug>.yml`), because GitHub reads it
from there only. `scripts/check-root-render.sh` and `scripts/check-subdir-render.py` keep both
layouts honest; see [`_shared/CONTRACT.md`](_shared/CONTRACT.md).

## Contract

Every template MUST emit:

- `.forge/manifest.json` — `{ template, version, answers }`, the upgrade contract
- `.copier-answers.yml` — Copier's own update record
- a project-local `CLAUDE.md` + `.claude/settings.json` pre-wired for the wellforge plugin
- CI workflows that **call** `gates/workflows/` (pinned tag), never copy them

Preset count: the original Phase 7 pilot rule capped this at 2 presets. `pulumi-gcp-ts`
was added as a deliberate third — an Infrastructure-as-Code path is orthogonal to the two
application stacks (it reuses the existing `quality-node.yml` gate, adds no new toolchain to
the gates), so the pilot risk it guarded against does not apply. Do not add a fourth without
revisiting the pilot decision.

**Revisited 2026-11-29: `rust-axum` is the fourth**, at the owner's request. Unlike
`pulumi-gcp-ts` it does add a toolchain to the gates (`quality-rust.yml`), which is exactly
the sprawl risk the cap named — so it came with what keeps a gate honest: a scaffold that
passes its own gate in CI (`generated-gates` runs lint, tests, 80% coverage and the RustSec
check on every push), and the gate's tools pinned centrally. A fifth needs the same bar.

**`python-django` is the fifth (2026-11-29), and met it**: a new gate (`quality-python.yml`) with
its tools pinned centrally, and a scaffold that passes it in this repo's CI on every push
(`generated-gates` runs ruff, mypy strict, tests, 80% coverage and pip-audit).

**`go-service` is the sixth (2026-11-29), on the same bar**: a new gate (`quality-go.yml`) with
golangci-lint, sqlc and govulncheck pinned centrally, and a scaffold that passes it in this repo's
CI on every push (`generated-gates` runs golangci-lint, race-detector tests, 80% statement
coverage, govulncheck and the Testcontainers lane).
