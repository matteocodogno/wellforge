---
name: python-django
description: >
  Django + Django Ninja API service best practices (the **Python backend path**). Trigger for
  ANY change to a Django service, however small, BEFORE editing it: "add an endpoint", "add a
  model", "add a migration", "fix a view" — and for reviewing one or scaffolding a new
  **Python** service. FIRST confirm the stack: TypeScript → `hono-ts-backend`, JVM →
  `springboot-scaffold`, Rust → `rust-axum`. Covers Ninja routers, schemas, the ORM, errors,
  pytest-django, uv, mypy.
---

# Django + Django Ninja — a WellForge API service

Conventions for the `python-django` preset and any Django API built the same way. The template
(`templates/python-django/`) mirrors this file; where they disagree, fix the template.

## Scaffolding — the Python path

Confirm the stack before writing a line:

- **Brownfield:** `pyproject.toml` with Django + `manage.py` ⇒ this skill. `package.json` ⇒
  `hono-ts-backend`; `pom.xml` ⇒ `springboot-scaffold`; `Cargo.toml` ⇒ `rust-axum`. A Django
  project on Django REST Framework keeps DRF — do not mix in Ninja; apply the rest of this
  skill (ORM, errors, tests, tooling) as far as it fits.
- **Greenfield:** `/wellforge:new` → preset `python-django`. It is an **API service without a
  frontend** and without server-rendered pages; a UI is a second project. Never hand-roll the
  scaffold: the template carries the gates, worktree isolation and release wiring.

## Versions — read the pin, don't recall it

The pins live in the project's `pyproject.toml` + `uv.lock` (packages), `.python-version`
(Python, managed by **uv**, not mise) and `mise.toml` (uv itself). For a new project,
`templates/python-django/template/` in the wellforge repo. Read them before adding a
dependency; add one with `uv add <pkg>` (or `uv add --dev`), never by editing the lockfile.

What the *current* majors change about how you write code:

- **Django Ninja 1.8** — return `Status(code, body)` for a non-200 response; the old
  `return 201, body` tuple is deprecated (and, with warnings as errors, a 500).
- **Django 6** — the settings are plain environment reads here (`config/settings.py`); there
  is no `settings_local.py` and no dotenv file.
- **Python 3.14** — use `X | None`, `list[...]`, `match`; no `typing.Optional` / `List`.

## Layout and principles

```
config/settings.py  env-driven settings; a missing required variable fails at startup
config/api.py       the one NinjaAPI: routers mounted, exception handlers, /openapi.json, /docs
config/urls.py      the API at the root
<app>/              one Django app per bounded area: models.py, api.py (Router), migrations/
core/errors.py      AppError and its subclasses — the errors a caller can act on
tests/              pytest + pytest-django; tests/integration/ needs Docker (marker)
```

- **One app per bounded area**: `uv run python manage.py startapp orders`, add it to
  `INSTALLED_APPS`, then **delete `admin.py`, `views.py` and `tests.py`** — `startapp` writes them
  with unused imports, ruff fails on them, and an API service has no admin, keeps its routes in
  `api.py` and its tests under `tests/`. Each app exposes `router = Router(tags=[...])` in `api.py`, mounted in
  `config/api.py` with `api.add_router("/orders", orders_router)`.
- **Run everything through uv**: `uv run python manage.py …`, `uv run pytest`. The mise tasks
  already do (`mise run test`, `lint`, `dev`, `db:makemigrations`, `db:migrate`).
- **mypy is strict on the service** (django-stubs plugin; tests are relaxed). No `Any` and no
  `# type: ignore` without a comment saying why.
- **ruff owns formatting and lint** (`mise run fmt`); generated migrations are excluded.

## Thin routes — the logic lives in plain functions

A route parses, delegates and returns; the decision-making is a plain function next to it
(`core/health.py`, `orders/services.py`). Two reasons, one of them mechanical:

- **Mutation testing can only see plain functions.** mutmut skips every decorated function by
  design, and every Ninja route is `@router.get`/`@router.post`. Logic inside a route is never
  mutated, so a feature can score 100% with its rules untested. On the preset's prototype,
  fat routes gave mutmut 3 mutants to work with; thin routes gave it 60.
- **It is testable without HTTP or a database**: the preset unit-tests `health.report("up")`
  — the healthy answer — in the Docker-free lane, which the route alone could not.

The same goes for exception handlers: `config/api.py`'s are one-liners over
`core.errors.error_body` / `validation_body` / `internal_body`.

## Routes, schemas and OpenAPI

```python
# orders/api.py
from datetime import datetime

from django.http import HttpRequest
from ninja import Router, Schema, Status

from core.errors import NotFoundError
from orders.models import Order

router = Router(tags=["orders"])


class OrderIn(Schema):
    customer: str
    total_cents: int


class OrderOut(Schema):
    id: int
    customer: str
    total_cents: int
    created_at: datetime


@router.get("/{order_id}", response=OrderOut)
def get_order(request: HttpRequest, order_id: int) -> Order:
    order = Order.objects.filter(pk=order_id).first()
    if order is None:
        raise NotFoundError("order", order_id)
    return order


@router.post("", response={201: OrderOut})
def create_order(request: HttpRequest, payload: OrderIn) -> Status[Order]:
    return Status(201, Order.objects.create(**payload.dict()))
```

- **Schemas, never dicts or models on the wire.** Input and output are `Schema` (Pydantic)
  classes; `response=` declares every status the route returns, so `/openapi.json` is the real
  contract. Returning a model instance is fine — Ninja serializes it through the schema.
- **Validation** is the schema's job: a body that does not match becomes a 400
  `{"error": "validation_failed", "issues": [...]}` (`config/api.py`). Business rules that a
  schema cannot express raise `InvalidError("...")`.
- **Path and query parameters** are typed function arguments (`order_id: int`).

## Errors

- Raise an `AppError` subclass for anything a caller can act on: `NotFoundError(resource, id)`
  (404), `InvalidError(message)` (400), or a new subclass with its own `status` and `code`.
  `config/api.py` maps it to `{"error": <code>, "message": <text>}`.
- Everything else is a 500: logged with the cause (`exc_info=exc` — not `logger.exception`,
  which outside an `except` logs "NoneType: None"), returned as `"internal server error"`.
- A new error class gets a test for its status and body.

## Models, queries and migrations

- **Migrations**: change the model, `mise run db:makemigrations`, **read** the generated file,
  commit it. Never edit a migration that has run anywhere; add the next one. Data migrations
  use `RunPython` with a reverse function.
- **N+1**: a list endpoint that touches a relation uses `select_related` (FK) or
  `prefetch_related` (M2M / reverse FK). Assert the query count in a test
  (`django_assert_num_queries`) for any endpoint that lists.
- **Transactions**: wrap multi-write operations in `transaction.atomic()`; never call an
  external service inside one.
- **Raw SQL**: only parameterised (`cursor.execute(sql, [params])`); an f-string into SQL is
  an injection and SAST flags it.
- **Worktrees**: `DATABASE_URL` is derived per checkout by `mise.toml`; never hard-code one.

## Configuration

- A new setting is an `env("NAME", default)` read in `config/settings.py`; no default when the
  value must differ between environments (it then fails at startup when missing).
- The `dev-insecure-` `DJANGO_SECRET_KEY` in `mise.toml` is for local development only; the
  settings refuse it unless `DJANGO_DEBUG` is true. Production sets its own key.

## Testing

- **Test-first** (`tdd` skill): one behavior per test, seen to fail before the code exists.
- **HTTP tests** go through `django.test.Client` — URL routing, the schema and the exception
  handlers are all part of the behavior.
- **The default lane never touches a database**: `tests/env_defaults.py` forces `DATABASE_URL`
  to a closed port. A test that needs the ORM is an **integration** test:
  `pytestmark = [pytest.mark.integration, pytest.mark.django_db]` under `tests/integration/`,
  run with `mise run test:integration` (Testcontainers Postgres, needs Docker).
- **Failure paths are behavior**: the preset tests the health check's 503 with the database
  unreachable (`django_db_blocker.unblock()` against the closed port). Do the same for any
  view whose dependency can be down.
- **Coverage** ≥ 80% lines (`mise run coverage`), and the CI gate fails under it at
  `production`.
- **Mutation testing** (mutmut, CI's `service-mutation` job; QE runs the same
  `run-mutation.sh`): at `production` the lines a PR adds or modifies must reach the gate's
  threshold. A survivor such as `return total_cents > 5000` (was `>=`) is a missing boundary
  test. It only reaches plain functions — see Thin routes.

## Running it

- `mise run dev` — Postgres (compose), migrations, `runserver` on :8000.
- Production: a WSGI server (`gunicorn config.wsgi`) or ASGI (`uvicorn config.asgi:application`)
  with `DJANGO_DEBUG=false`, a real `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS` and
  `DATABASE_URL` from the platform; run `python manage.py migrate` as a release step, not at
  import time. Add the server with `uv add gunicorn` when you add the container image.

## Checklist before handing over

`mise run lint` (ruff + mypy strict) · `mise run test` · `mise run test:integration` if you
touched a model or a query · migrations generated, read and committed · every route declares
its responses · no dict or model crossing the API without a schema · `uv.lock` committed.
