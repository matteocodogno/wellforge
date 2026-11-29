---
name: rust-axum
description: >
  Rust + Axum service best practices (the **Rust backend path**). Trigger for ANY change to a
  Rust/Axum service, however small, BEFORE editing it: "add an endpoint", "add a route", "add
  a migration", "fix a handler" — and for reviewing one or scaffolding a new **Rust** service.
  FIRST confirm the stack: TypeScript → `hono-ts-backend`, JVM → `springboot-scaffold`. Covers
  Axum routing, utoipa OpenAPI, error types, sqlx + Postgres, Tokio, testing, clippy.
---

# Rust + Axum — a WellForge service

Conventions for the `rust-axum` preset and any Axum service built the same way. The template
(`templates/rust-axum/`) mirrors this file; where they disagree, fix the template.

## Scaffolding — the Rust path

Confirm the stack before writing a line:

- **Brownfield:** `Cargo.toml` ⇒ Rust (this skill). `package.json` ⇒ `hono-ts-backend`;
  `pom.xml` / `build.gradle(.kts)` ⇒ `springboot-scaffold` / `kotlin-springboot`; Django
  (`manage.py`) ⇒ `python-django`. Match the project; never put Axum into a non-Rust repo.
- **Greenfield:** `/wellforge:new` → preset `rust-axum`. It is a **service without a frontend**;
  a UI is a second project. Never hand-roll the scaffold: the template carries the gates, the
  worktree isolation and the release wiring.

## Versions — read the pin, don't recall it

A version written into a skill goes stale silently (the `springboot-scaffold` skill learned it
the hard way). The pins live in exactly two places: a project's own `Cargo.toml` (crates) and
`mise.toml` (the toolchain, plus cargo-llvm-cov and cargo-deny); for a new project,
`templates/rust-axum/template/` in the wellforge repo. Read them before adding a dependency.

What the *current* major versions change about how you write code:

- **axum 0.8** — path parameters are `/{id}`; 0.7's `/:id` panics when the router is built.
- **sqlx 0.9** — the runtime API (`query`, `query_as`, `bind`); see Database for why not `query!`.
- **edition 2024** — `std::env::set_var` is `unsafe`; another reason config reads a lookup.
- **utoipa 6 + utoipa-axum** — routes registered through `OpenApiRouter` + `routes!` are the
  ones that appear in `/openapi.json`; a plain `.route(..)` is served but undocumented.

## Layout and principles

```
src/main.rs      process wiring only — config, telemetry, pool, migrations, listener, shutdown
src/lib.rs       pub fn app(state: AppState) -> Router — the whole HTTP surface
src/config.rs    Config::from_env() over a testable from_lookup(get)
src/error.rs     AppError → status + { "error", "message" }
src/state.rs     AppState (Clone, cheap): pools and clients
src/routes/      one module per resource, each fn router() -> OpenApiRouter<AppState>
tests/           HTTP tests through app() with tower::ServiceExt::oneshot
migrations/      <timestamp>_<name>.sql, applied at startup
```

- **Library + thin binary.** If a test cannot reach it, it does not belong in `main.rs`.
- **No `unwrap()` / `expect()` outside tests and `main`.** A handler returns
  `Result<T, AppError>`; `?` does the conversion.
- **Clippy's warnings are errors** (`-D warnings` in CI). Fix the code; an `#[allow]` needs a
  comment saying why, on the same item.
- **rustfmt decides formatting.** Run `mise run fmt` before committing — CI runs `--check`.
- **`--locked` everywhere** (build, test, clippy): `Cargo.lock` is committed and is the truth.

## Routing and OpenAPI

```rust
// src/routes/orders.rs
use axum::{Json, extract::{Path, State}};
use utoipa_axum::{router::OpenApiRouter, routes};

use crate::{AppState, error::AppError};

pub fn router() -> OpenApiRouter<AppState> {
    OpenApiRouter::new().routes(routes!(get_order))
}

#[utoipa::path(
    get, path = "/{id}", tag = "orders",
    params(("id" = i64, Path, description = "Order id")),
    responses(
        (status = 200, body = Order),
        (status = 404, body = crate::error::ErrorBody),
    )
)]
async fn get_order(State(state): State<AppState>, Path(id): Path<i64>) -> Result<Json<Order>, AppError> {
    orders::find(&state.db, id).await?
        .map(Json)
        .ok_or(AppError::NotFound { resource: "order", id: id.to_string() })
}
```

Register it in `routes/mod.rs` with `.nest("/orders", orders::router())`. Every handler has a
`#[utoipa::path]` and every response type derives `ToSchema`: `/openapi.json` is the contract,
and a route missing from it does not exist for consumers. Request bodies derive
`Deserialize + ToSchema`; validate in the handler (or a `TryFrom` into a domain type) and
return `AppError::Validation` with a message a caller can act on.

## Errors

- Add an `AppError` variant per failure the **caller** can act on (not found, validation,
  conflict); give it a status and a stable `error` code in `parts()`.
- Everything else is a 500: logged with `tracing::error!`, returned as
  `"internal server error"` — never the cause. `#[from] sqlx::Error` maps database errors there.
- A new variant gets a test asserting its status and JSON body (see `error.rs`'s tests).

## Database (sqlx + Postgres)

- **Runtime queries only**: `sqlx::query`, `query_as::<_, Row>`, `query_scalar`. The `query!`
  macros check SQL against a live database (or prepared `.sqlx` data) **at build time**, and
  the default build and test lane must run without one.
- **Bind, never format**: `.bind(id)`; a `format!` into SQL is an injection, and SAST flags it.
- **Rows**: `#[derive(sqlx::FromRow)]` structs, separate from API types — the wire shape and
  the table shape change for different reasons.
- **Data access as plain async functions** taking `&PgPool` (or `&mut PgConnection` inside a
  transaction): `pub async fn find(db: &PgPool, id: i64) -> Result<Option<Order>, sqlx::Error>`.
  No repository trait until a second implementation exists.
- **Transactions**: `let mut tx = db.begin().await?; … tx.commit().await?;` — dropped without
  commit means rolled back, which is what you want on `?`.
- **Migrations**: `mise run db:migrate:new <name>`, forward-only, never edited once applied
  anywhere; `sqlx::migrate!` embeds them and `main` applies them at startup.
- **Worktrees**: `DATABASE_URL` is derived per checkout by `mise.toml`; never hard-code one
  (`docs/adr/20260920-per-worktree-databases.md` in the wellforge repo).

## Configuration and state

- New setting → a field on `Config`, read in `from_lookup` with an explicit default or a
  `ConfigError::Missing`, and three tests: default, value, invalid. Tests use the lookup
  function, never `std::env::set_var` (process-global, racy across test threads, `unsafe` in
  edition 2024).
- New dependency of handlers (a client, a second pool) → a field on `AppState`; keep it cheap
  to clone (`Arc` inside).

## Testing

- **Test-first** (`tdd` skill): one behavior per test, seen to fail before the code exists.
- **HTTP tests** drive `app(state)` in-process: `app(state).oneshot(Request::get("/x").body(Body::empty())?)`.
  No listener, no port, no sleep.
- **Failure paths are behavior.** The preset tests the health check's DOWN path with a lazy
  pool pointed at a closed port (`connect_lazy` + a short `acquire_timeout`) — no Docker
  needed. Do the same for any handler whose dependency can be unavailable.
- **Integration tests** that need Postgres live in `tests/*.rs` behind
  `#![cfg(feature = "integration")]`, start a Testcontainers database per test file, and run
  with `mise run test:integration`. `cargo test` must stay Docker-free: CI's gate runs it.
- **Coverage** ≥ 80% lines (`mise run coverage`, as CI measures it; `main.rs` excluded).
  **Mutation testing** (cargo-mutants, CI's `service-mutation` job; QE runs the same
  `run-mutation.sh`) tells you which of those lines the tests would not notice changing: at
  `production` the functions a PR touches must score ≥ the gate's threshold on the changed
  lines. A survivor like `replace free_shipping -> bool with true` is a missing assertion.

## Runtime

- **Graceful shutdown** on Ctrl+C **and SIGTERM** (`axum::serve(..).with_graceful_shutdown`) —
  SIGTERM is what `docker stop`, Kubernetes and Cloud Run send. The preset's `main.rs` does it.
- **Never block the runtime**: CPU-heavy or blocking work goes to
  `tokio::task::spawn_blocking`. No `std::thread::sleep`, no blocking file or network I/O in a
  handler.
- **Logs** are `tracing` events with fields (`tracing::info!(order_id = id, "created")`), not
  formatted strings; `TraceLayer` already logs every request.

## Container image (when you add one)

Multi-stage: build with the pinned toolchain (`rust:1.100-slim`, `cargo build --release
--locked`), run on a minimal base (`debian:bookworm-slim` or distroless `cc`), as a non-root
user, with `EXPOSE` matching `PORT`. Copy only the binary; migrations are embedded.

## Checklist before handing over

`mise run lint` (fmt + clippy) · `mise run test` · `mise run test:integration` if you touched
the database · `mise run coverage` · OpenAPI documents every new route · no `unwrap()` in
non-test code · `Cargo.lock` committed.
