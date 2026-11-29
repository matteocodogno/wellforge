---
name: go-service
description: >
  Go net/http service best practices (the **Go backend path**). Trigger for ANY change to a Go
  service, however small, BEFORE editing it: "add an endpoint", "add a handler", "add a query",
  "add a migration" — and for reviewing one or scaffolding a new **Go** service. FIRST confirm
  the stack: TypeScript → `hono-ts-backend`, JVM → `springboot-scaffold`, Rust → `rust-axum`.
---

# Go + net/http — a WellForge service

Conventions for the `go-service` preset and any Go service built the same way: the standard
library's router, pgx + sqlc + goose for Postgres. The template (`templates/go-service/`)
mirrors this file; where they disagree, fix the template.

## Scaffolding — the Go path

Confirm the stack before writing a line:

- **Brownfield:** `go.mod` ⇒ Go (this skill). `package.json` ⇒ `hono-ts-backend`;
  `pom.xml` / `build.gradle(.kts)` ⇒ `springboot-scaffold` / `kotlin-springboot`; `Cargo.toml`
  ⇒ `rust-axum`; Django (`manage.py`) ⇒ `python-django`. A Go repo on chi, Echo or Gin keeps
  its router: the error, database and testing conventions below still apply.
- **Greenfield:** `/wellforge:new` → preset `go-service`. It is a **service without a
  frontend**; a UI is a second project. Never hand-roll the scaffold: the template carries the
  gates, the worktree isolation and the release wiring. Set `go_module` to the real module
  path (`github.com/acme/orders`) — every import starts with it.

## Versions — read the pin, don't recall it

The pins live in a project's `go.mod` (the `go` line and the modules) and `mise.toml` (Go,
golangci-lint, sqlc); for a new project, `templates/go-service/template/` in the wellforge
repo. Read them before adding a dependency, and add one with `go get <module>@<version>` then
`go mod tidy` — CI runs `go mod tidy -diff`.

What the language and libraries in use change about how you write code:

- **`ServeMux` patterns (Go 1.22+)** — `GET /orders/{id}`, read with `r.PathValue("id")`; a
  known path with the wrong method gets 405 from the mux itself. No router library needed.
- **`errors.AsType[T]` (Go 1.26)**, the generic `errors.As`, `t.Context()` in tests (1.24), `for i := range n`.
- **pgx v5** — `pgx.ErrNoRows` for "no row"; sqlc's generated code takes a `pgx.Tx` via
  `q.WithTx(tx)`.
- **goose v3 `Provider`** — migrations embedded with `embed.FS`, applied in `main`.
- **golangci-lint v2** — `.golangci.yml` is `version: "2"`; formatters (gofmt, goimports) are
  their own section and run as `golangci-lint fmt`.

## Layout and principles

```
cmd/server/main.go      process wiring only — config, logger, pool, migrations, listener, shutdown
internal/config/        Config from FromLookup(os.LookupEnv) — testable without env vars
internal/httpapi/       New(Deps) http.Handler — the whole HTTP surface
  api.go                routes() (the one list of endpoints), Store, Deps, logging, panic recovery
  errors.go             *Error, NotFound, Invalid, handle(), writeJSON()
  <resource>.go         handlers + wire types for one resource; <resource>_test.go beside it
  openapi.json          the contract, served at /openapi.json, checked against routes()
queries/<resource>.sql  SQL that sqlc turns into internal/db (generated — never edit)
migrations/             goose files, embedded, applied at startup
```

- **Thin main.** If a test cannot reach it, it does not belong in `cmd/`.
- **`internal/`** for everything: nothing here is a library for other modules.
- **No globals, no `init()` doing I/O.** What a handler needs arrives through `Deps`.
- **Formatting is not a choice**: `mise run fmt` (gofmt + goimports) before committing.
- **Lint findings are fixed, not silenced.** A `//nolint:<linter> // reason` names the linter
  and says why, on the line it excuses.

## Routing, handlers and OpenAPI

A handler is `func(w, r) error`; `handle` turns the error into the response. One file per
resource, its routes added to `routes()`:

```go
// internal/httpapi/orders.go
func getOrder(store Store) handlerFunc {
	return func(w http.ResponseWriter, r *http.Request) error {
		id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
		if err != nil {
			return Invalid("id must be an integer")
		}
		o, err := store.GetOrder(r.Context(), id)
		if errors.Is(err, pgx.ErrNoRows) {
			return NotFound("order", id)
		}
		if err != nil {
			return fmt.Errorf("get order %d: %w", id, err)
		}
		writeJSON(w, http.StatusOK, toOrder(o))
		return nil
	}
}

// in routes():
{http.MethodGet, "/orders/{id}", handle(d.Logger, getOrder(d.DB))},
{http.MethodPost, "/orders", handle(d.Logger, createOrder(d.DB))},
```

- **Wire types are not rows.** `Order` (JSON tags, the API's names) is built from `db.Order`
  by a `toOrder` function: the API and the table change for different reasons.
- **Request bodies** go through one decoder: `http.MaxBytesReader` (1 MiB),
  `DisallowUnknownFields`, and `dec.More()` false after the object — each failure an
  `Invalid(...)`. Validate after decoding and return `Invalid` with a message the caller can
  act on. Add the helper with the first handler that reads a body.
- **`openapi.json` changes in the same commit as the route.** A test compares its paths and
  methods with `routes()`, so a route missing from the document fails CI. Document every
  status the handler can return, with `#/components/schemas/Error` for the error ones.

## Errors

- Return `NotFound(resource, id)`, `Invalid(msg)` or a new `*Error{Status, Code, Message}` for a
  failure the **caller** can act on; give it a stable `Code`.
- Anything else is a 500: logged with its cause, sent as `"internal server error"` — never the
  cause. Wrap with `fmt.Errorf("…: %w", err)` so the log says where; `errors.As` still finds an
  `*Error` through the wrapping.
- `panic` is for programmer errors; `recoverPanics` turns one into the same 500.

## Database (pgx + sqlc + goose)

- **SQL lives in `queries/<resource>.sql`**, one `-- name: GetOrder :one` (or `:many`,
  `:exec`, `:execrows`) per query; `mise run db:generate` writes typed methods on `db.Queries`.
  Commit the generated code: CI runs `sqlc diff` and fails when it is stale.
- **sqlc reads the schema from `migrations/`**: write the migration first, then the query.
- **Parameters, never formatting**: `$1` in the query file. A `fmt.Sprintf` into SQL is an
  injection, and SAST flags it. A dynamic filter is `sqlc.narg('sku')` with
  `(sqlc.narg('sku')::text IS NULL OR sku = sqlc.narg('sku'))` — the method takes a
  `pgtype.Text`, `{String: s, Valid: s != ""}` — not string building.
- **Handlers depend on `Store`**, the interface in `api.go` listing the generated methods they
  call. Add a method there when a handler starts calling one; `*db.Queries` satisfies it.
- **Transactions**: `tx, err := pool.Begin(ctx)`, then
  `defer func() { _ = tx.Rollback(ctx) }()` (a no-op after commit; a bare `defer tx.Rollback`
  fails errcheck), `q := queries.WithTx(tx)`, … `return tx.Commit(ctx)`. A function that needs
  one takes the pool, not `Store`.
- **Migrations**: `mise run db:migrate:new <name>` writes a goose file with `-- +goose Up` and
  `-- +goose Down`; forward-only in practice, never edited once applied anywhere; `main`
  applies them at startup.
- **Worktrees**: `DATABASE_URL` is derived per checkout by `mise.toml`; never hard-code one
  (`docs/adr/20260920-per-worktree-databases.md` in the wellforge repo).

## Configuration

New setting → a field on `Config`, read in `FromLookup` with an explicit default or a wrapped
`ErrMissing`, and three tests: default, value, invalid. Tests pass a map-backed lookup — never
`os.Setenv` / `t.Setenv` for config (process-global; `t.Setenv` also forbids `t.Parallel`).

## Testing

- **Test-first** (`tdd` skill): one behavior per test, seen to fail before the code exists;
  **table-driven** when the cases share a shape.
- **HTTP tests** drive `New(Deps{...})` with `httptest.NewRecorder` and
  `httptest.NewRequestWithContext(t.Context(), …)`. No listener, no port, no sleep.
- **Fakes embed the interface**: `type fakeOrders struct{ Store; orders map[int64]db.Order }`
  overrides only what the test needs — a method it does not override panics, naming the
  missing stand-in. No mocking library.
- **Failure paths are behavior**: the not-found row (`pgx.ErrNoRows`), the invalid body, the
  database error that must not leak, the health check's 503.
- **Integration tests** that need Postgres carry `//go:build integration`, start a
  Testcontainers database, apply the embedded migrations and run with
  `mise run test:integration`. `go test ./...` must stay Docker-free: CI's gate runs it.
- **The race detector is on** (`-race`) in every lane. A data race is a failing test.
- **Coverage** ≥ 80% statements (`mise run coverage`, as CI measures it; `package main` and
  generated files excluded). **Mutation testing** (gremlins, CI's `service-mutation` job; QE
  runs the same `run-mutation.sh`) tells you which of those statements the tests would not
  notice changing: at `production` the Go files a PR touches must score ≥ the gate's threshold
  on the changed lines. A survivor like `CONDITIONALS_BOUNDARY` on `port > 65535` is a missing
  boundary test — the scaffold's own first run found exactly that.

## Runtime

- **Graceful shutdown on SIGTERM** (`signal.NotifyContext` + `srv.Shutdown`) — what
  `docker stop`, Kubernetes and Cloud Run send. The preset's `main.go` does it.
- **The request's context goes everywhere** I/O happens. An outbound call is
  `http.NewRequestWithContext` on a client with a `Timeout`, never `http.Get`; `noctx` and
  `bodyclose` catch the misses.
- **A goroutine has an owner**: it ends when its context does, and its error reaches someone.
  No fire-and-forget from a handler — the request's context is cancelled when it returns.
- **Logs** are `slog` with attributes (`logger.InfoContext(ctx, "order created", "id", id)`),
  never formatted strings; `logRequests` already logs every request.

## Container image (when you add one)

Multi-stage: build with the pinned Go (`golang:1.27`, `CGO_ENABLED=0 go build -trimpath
-ldflags='-s -w' -o /server ./cmd/server`), run on `gcr.io/distroless/static-debian12:nonroot`,
`EXPOSE` matching `PORT`. Copy only the binary; migrations and `openapi.json` are embedded.

## Checklist before handing over

`mise run lint` (tidy, fmt, golangci-lint, `sqlc diff`) · `mise run test` ·
`mise run test:integration` if you touched the database · `mise run coverage` · `openapi.json`
documents every new route · no `//nolint` without a reason · `go.mod` / `go.sum` tidy.
