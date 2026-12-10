# Template migrations — project-side notes, per template version

`.forge/manifest.json` records the **template** version a project was generated from or last
upgraded to. `copier update` re-renders the files; this file records what a human has to know
or do **around** that re-render — the part copier cannot perform and a diff does not explain.

**Read by `/wellforge:upgrade`**, which compares the recorded template version against the
target and surfaces every entry in between. The sibling file for the plugin series is
[`PLUGIN-MIGRATIONS.md`](../wellforge-plugin/PLUGIN-MIGRATIONS.md); the two series are independent
([`VERSIONING.md`](VERSIONING.md)).

## What belongs here

Only what a **project** must absorb: a new file it needs to run, a task that changed meaning,
a pinned dependency whose bump it must reconcile, a one-off command to run after the update.
A cosmetic re-render does not belong here — copier already shows it in the diff.

The test: *after a clean `copier update`, would something still be wrong, surprising, or
need a human?* If no, it is not a migration.

An entry with no project-side action still gets a line saying so — silence is ambiguous
between "nothing to do" and "nobody wrote it down".

---

## v1.1.3 — spring-kotlin-react no longer logs SQL bind values outside `spring-boot:run`

**Action: check where your service's logs went** (spring-kotlin-react only). Until this
version the base `application.yml` set `<base_package>: DEBUG` and, with `db=postgres`,
`org.jooq.tools.LoggerListener: DEBUG`. The template has no other profile, so every launch
(tests, the packaged jar, a deployed container) logged each executed statement with its
bind values inlined, plus a preview of the rows fetched. If a deployed instance ran on those
defaults, its logs may hold the personal data the service stores. Review their retention.

After `copier update`: the base profile logs at `INFO` (`LoggerListener: WARN`). The DEBUG
levels move to a new `backend/src/main/resources/application-dev.yml`, and
`spring-boot.run.profiles=dev` in `backend/pom.xml` keeps them for `mvn spring-boot:run` /
`mise run backend:run`. If you edited the `logging:` block, or already have an
`application-dev.yml` or a `spring-boot.run.profiles`, copier shows a conflict: keep your own
profile and make sure the base levels end up quiet.

## v1.1.2 — new projects pin `gates-v23`: the template-drift heartbeat runs at all

**Action: move `gates_ref` to `gates-v23`** (`copier update --data gates_ref=gates-v23`, or
`/wellforge:upgrade`). Every heartbeat on gates-v7 through gates-v22 failed at startup in a
generated project ("error parsing called workflow ... workflow was not found"). template-drift
called `./.github/workflows/heartbeat-report.yml`, and from a consumer GitHub resolves `./`
against the consumer's repository. gates-v23's template-drift files its issue itself. The
scheduled gate checks and the per-project issues start working with that pin; nothing else
changes. gates-v23 also retries the mutation tools' download (cargo-mutants, gremlins).

## v1.1.1 — database overrides move to `.wellforge/local.env` (they were silently ignored)

**Action: only if you set `WF_DB_BASE_PORT` or `WF_DB_NAME` in `.mise.local.toml`.** Move
those lines to `.wellforge/local.env` as `WF_DB_BASE_PORT=7432` / `WF_DB_NAME=shared_db`
(one `KEY=value` per line; the file is gitignored by this version), and delete them from
`.mise.local.toml`.

Why: mise evaluates the project's `mise.toml` [env] **before** `.mise.local.toml`, so an
override there never reached `DATABASE_URL`, which `mise.toml` composes. `mise run wt:info`
showed the new port and name while the app, `mise env` and `mise exec` kept the old ones: on a
port collision the documented remedy did nothing, and a deliberately shared database was not
shared. `.wellforge/worktree-id.sh` now reads those two keys — and nothing else — from
`.wellforge/local.env`, and derives `WF_DB_NAME` as well, so every consumer sees one value.
Database presets only (spring-kotlin-react, hono-react, rust-axum, python-django, go-service
with `db=postgres`); nothing changes for a project that never set an override.

Also: a project in a subdirectory whose slug is longer than 35 characters got a
`template-drift-<slug>` label over GitHub's 50-character limit. Both per-project labels are now
capped at 50 characters. **Action: none** for slugs up to 35 characters, whose labels are
unchanged. A longer slug's template-drift label changes once; close the old issue by hand if
one was ever filed.

## v1.1.0 — React frontends on ESLint 10; new projects pin `gates-v22`

**Action: none required.** `hono-react` and `spring-kotlin-react` frontends move to ESLint
10 (ESLint 9 is deprecated upstream) with @eslint/js 10, typescript-eslint 8.74,
eslint-plugin-react-hooks 7 and eslint-plugin-react-refresh 0.5. Lint behaves as before.
react-hooks 7's `recommended` now also enables the React Compiler rules; the config names
the two rules it used to (`rules-of-hooks`, `exhaustive-deps`), so nothing new fires. To opt
in, spread `...reactHooks.configs.recommended.rules` instead. After the update, run
`pnpm install` in `frontend/` and commit the lockfile. spring-kotlin-react's ESLint also
ignores `coverage/` now: lint failed after a local coverage run. The `gates_ref` default
moves to `gates-v22`, whose security floor retries its scanner download (a transient from
GitHub no longer turns the secret scan red), and whose gates pin mise to 2026.11.14:
2026.11.15 and .16 fail a random tool's install verification on GitHub Actions
(jdx/mise#16285, #16287), so a project's CI could go red with nothing wrong in it. The
pin makes it rare, not impossible (2026.11.14 has been seen failing too), so the gates also
retry `mise install` up to three times. Verification still fails closed: a retry downloads
the tool again, it never runs an unverified one.

Also, from the security review of the monorepo and TS-migration features:
- hono-react's request logger logs the path, not the full URL, because query strings can
  carry tokens.
- In a repository with several projects, each project's heartbeat and template-drift issues
  are its own (`heartbeat-<slug>`, `template-drift-<slug>`). They used to share one label,
  so one project's green run closed another's open finding. Existing subdirectory projects
  get the heartbeat label with the update. The template-drift label needs `gates_ref`
  gates-v22 too, which `/wellforge:upgrade` offers. An issue still open under the old shared
  label can be closed by hand.
- `repo_path` refuses segments starting with `.` (`.git`, `.github`).
- `repo_path` accepts only `[a-z0-9._-/]`.
- The Vite and Vitest configs use `import.meta.dirname`, which silences Vite 8's warning on
  every run.

None of these needs action.

## v1.0.0 — the template contract is stable

**Action: none.** v1.0.0 renders exactly what v0.19.0 renders. The number is a promise
(see [VERSIONING](VERSIONING.md)): the question set, the layout, the manifest and the
answers file are stable, and a change that would break an existing project's update now
needs a major version with `_migrations`. It was cut after the B-01 pilot: every preset
generated into one repository plus an adopted project, every one green on its own gates in
GitHub Actions, and the defects that pilot found fixed (v0.18.1, v0.18.2, v0.19.0).

## v0.19.0 — hono-react on zod 4, @hono/zod-openapi 1, drizzle 0.45, Biome 2, Vitest 5, TypeScript 6

**Action: hono-react projects, take the update and migrate your own code. Other presets:
none.** The preset's pins carried two high advisories, so every hono-react project's
dependency audit (security floor) was red: drizzle-orm SQL injection through identifiers
(fixed in 0.45.2), and zod 3 memory exhaustion (fixed only in zod 4, which
`@hono/zod-openapi` 0.18 cannot use). `copier update` brings the new `package.json`,
`tsconfig`, `biome.json` and the scaffold's own sources. **Code you wrote** on zod 3 and
`@hono/zod-openapi` 0.x must move with it. `pnpm run typecheck` lists what zod 4 REMOVED
(`error.errors`, `components` in `doc()`, response typing). What it only DEPRECATED
(`z.string().email()` and the other string formats, `message:` params, `.merge()`) still
compiles, so search for those too:

- zod 4: `z.string().email()` / `.uuid()` / `.url()` → `z.email()` / `z.uuid()` / `z.url()`;
  `z.string().datetime()` → `z.iso.datetime()`; `error.errors` → `error.issues`;
  `a.merge(b)` → `a.extend(b.shape)`. The full list is in zod's v4 migration guide.
- `@hono/zod-openapi` 1: a handler's `c.json(body, status)` must match the schema declared
  for that status (return once per declared response); `components` move from `doc()` to
  `app.openAPIRegistry.registerComponent(...)`. Narrow errors with `instanceof ZodError`,
  not `err.name`.
- Biome 2: run `pnpm exec biome migrate --write`, then `pnpm run lint:fix` (import order
  changes: packages before `@/` paths). Add `!src/db/migrations` to `files.includes` if you
  generate migrations.
- TypeScript 6: remove `"baseUrl"` from your tsconfigs (`paths` resolve without it). TS 7
  waits for typescript-eslint.
- Vitest 5: the backend needs `vite` as a dev dependency (the template adds it). Coverage
  config is unchanged.
- drizzle 0.45 reads existing schemas as before (`drizzle-kit generate` reports no changes
  on the scaffold).

## v0.18.2 — spring-kotlin-react: Spring Boot 4.0.10

**Action: `spring-kotlin-react` projects, take the update (or bump the parent yourself).** The
preset pinned Spring Boot 4.0.0, whose managed Tomcat (11.0.14), logback and log4j carry 69
known vulnerabilities, 11 of them critical. The JVM gate's dependency audit (osv-scanner,
part of the security floor) therefore failed on every project (B-01 pilot). 4.0.10 manages the
fixed versions. Testcontainers 1.21.4, the last 1.x, still pins `commons-compress` 1.24.0,
which the pom now manages to 1.28.0. A fresh scaffold scans clean. If you already moved the
parent past 4.0.10, keep yours.

## v0.18.1 — scaffolds born green on coverage; new projects pin `gates-v21`

**Action: for `rust-axum` and `python-django` projects, bump the gate pin; for `hono-react`
and `spring-kotlin-react` projects, nothing is required.** Found by the B-01 pilot, the first
time every preset ran its own gates in its own GitHub CI.

- **`rust-axum`, `python-django`: the secret scan failed on every project from day one.** Their
  test fixtures connect to `postgres://nobody:nothing@127.0.0.1:1/none`, a deliberately
  unreachable URL, and the floor's placeholder allowlist did not know `nothing`. `gates-v21`
  adds it. The scan walks the whole history, so no template change could fix an existing
  project: bump `gates_ref` (`/wellforge:upgrade` offers it). In a repository with several
  projects, every project's floor saw that finding.
- **`hono-react`, `spring-kotlin-react`: coverage, measured as the gate measures it, was far
  below the gate on a fresh scaffold.** Lines: hono-react backend 22%, frontend 47%;
  spring-kotlin-react backend 0%, frontend 17%. Coverage is now scoped to `src/`, excluding
  entry points a unit test cannot reach (`index.ts`, `main.tsx`) and the database wiring,
  which the integration lane covers. The scaffolds ship tests for their own code. JaCoCo
  ignores the Kotlin `Result` class, because its `inline` functions never execute at the
  declaration. A fresh scaffold now measures 92–100%.
  `copier update` brings the new `vitest.config.ts` / `pom.xml` sections and tests. If you
  edited those files, expect a conflict to merge, and keep your `include`/`exclude` lines
  alongside the new ones. Thresholds did not change. A project that had a `coverage-*-baseline`
  for this reason can raise it now (raise-only).

## v0.18.0 — a project can live in a subdirectory of its repository (`repo_path`); new projects pin `gates-v20`

**Action: none for existing projects.** The `gates_ref` default moves from `gates-v19` to
`gates-v20` (new scaffolds only; existing projects move with `/wellforge:upgrade`). `gates-v20`
runs mise from the gate's `working-directory`, so a multi-service preset's `backend/` or
`frontend/` gate also reads that service's own `mise.toml`. Nothing else changed. A new question, **`repo_path`** (default `.`), puts
the project at the repository root (as before) or in a subdirectory, one of several
projects in one repository. A root-level render is byte-identical to v0.17.0: CI renders
every preset and the answer variants from both versions and diffs them. The update re-renders
nothing; it records `repo_path: .` in `.copier-answers.yml` and `"repo_path": "."` in
`.forge/manifest.json`.

A project in a subdirectory (`--data repo_path=services/orders`):

- **Copier runs from the repository root**, with the answers file inside the project:
  `copier copy … . --data repo_path=services/orders --answers-file
  services/orders/.copier-answers.yml`. Every later `copier update` runs the same way.
  Run from the project directory, copier renders a nested copy. `/wellforge:new` and
  `/wellforge:upgrade` do this for you.
- It needs **`gates-v20`** or later: from gates-v20 the gate workflows read the toolchain
  (`mise.toml`) from the project's directory. `copier.yml` refuses an older `gates_ref`.
- **CI stays at the root**, as GitHub requires: `.github/workflows/quality-<slug>.yml`
  (and `heartbeat-<slug>.yml`), named `quality · <slug>`, with every path prefixed. A
  `changes` job runs the project's gates only when something under its directory, or the
  workflow itself, changed. Linear history, commit messages and the secret scan run on
  every push. **Check names end in ` · <slug>`**: GitHub names a check after its job, so
  without the suffix two projects reported identically named checks. A branch-protection
  rule for a subdirectory project names the suffixed checks.
- **Releases are per project**: tags are `<slug>-v<version>`, each project's changelog
  holds only commits under its directory, and the previous release is found by
  `<slug>-v*`. A root project keeps `v<version>`.
- **Local databases are per project**: the worktree identity hashes the checkout path plus
  the project's place in the repository. Two projects of one checkout get different
  databases, and different ports (in the primary tree too) except for a 1-in-1,000 chance per
  pair, since the port is the base plus a hash modulo 1000. If two collide, set another
  `WF_DB_BASE_PORT` in one project's `.mise.local.toml`. A root project resolves exactly the
  values it did before.
- Open the Claude Code session **in the project directory**: `specs/`, `.forge/` and the
  hooks are per project. Known limitation: Claude Code reads `.worktreeinclude` only at the
  repository root, so for a subdirectory project list its local-only files (relative to the
  root) in a `.worktreeinclude` there.

## v0.17.0 — a sixth preset, `go-service`; new projects pin `gates-v19`

**Action: none for existing projects.** The `gates_ref` default moves from `gates-v18` to
`gates-v19` (new scaffolds only; existing projects move with `/wellforge:upgrade`). `gates-v19`
adds `quality-go.yml` and gremlins support in `quality-mutation.yml`; nothing a `gates-v18`
project calls changed behavior. A new preset only: `--data preset=go-service` generates a
single Go service (Go 1.27, the standard library's `net/http` router, pgx + sqlc + goose on
Postgres or `db: none`, golangci-lint, race-detector tests with a Docker-free lane and a
Testcontainers one). Every other preset renders exactly as before.

- It calls the new `quality-go.yml` gate, from **`gates-v19`**; `copier.yml` refuses
  `preset=go-service` with an older `gates_ref`.
- A new question, **`go_module`** (default: the slug) — the module path every import starts
  with. Set the real one at generation: changing it later means rewriting every import.
- `go.sum` and sqlc's generated code (`internal/db`) are rendered and committed; after
  changing `queries/` or `migrations/`, `mise run db:generate` — CI fails (`sqlc diff`) on
  stale generated code.
- `openapi.json` is hand-written; a test fails when its paths differ from the routes.

## v0.16.0 — a fifth preset, `python-django`; new projects pin `gates-v18`

**Action: none for existing projects.** The `gates_ref` default moves from `gates-v17` to
`gates-v18` (new scaffolds only; existing projects move with `/wellforge:upgrade`). `gates-v18`
adds `quality-python.yml` and mutmut support in `quality-mutation.yml`; nothing a `gates-v17`
project calls changed behavior. A new preset only: `--data preset=python-django`
generates a single Python API service (Django 6.1, Django Ninja, the Django ORM on Postgres or
`db: none`, uv, ruff, mypy strict, pytest with a Docker-free lane and a Testcontainers one).
Every other preset renders exactly as before.

- It calls the new `quality-python.yml` gate, from **`gates-v18`**; `copier.yml` refuses
  `preset=python-django` with an older `gates_ref`.
- No `uv.lock` is rendered: `mise run install` (`uv sync`) writes it and the project commits
  it — the gate requires it (`--locked`). Python itself comes from uv (`.python-version`), not
  from mise.
- `mise.toml` sets a `dev-insecure-` `DJANGO_SECRET_KEY` for local development; the settings
  refuse it whenever `DJANGO_DEBUG` is not true. Production must set its own.
- Its `quality.yml` calls `quality-mutation.yml` (mutmut) as `service-mutation`. mutmut skips
  decorated functions, so the preset keeps Ninja routes thin and the logic in plain functions.

---

## v0.15.0 — a fourth preset, `rust-axum`; new projects pin `gates-v17`

**Action: none for existing projects.** The `gates_ref` default moves from `gates-v16` to
`gates-v17` (new scaffolds only; an existing project keeps its pin and moves with
`/wellforge:upgrade`). `gates-v17` adds `quality-rust.yml` and cargo-mutants support in
`quality-mutation.yml`; nothing a `gates-v16` project calls changed behavior. A new preset only: `--data preset=rust-axum` generates
a single Rust service (Axum, Tokio, sqlx + Postgres migrations or `db: none`, utoipa OpenAPI,
a Docker-free test lane plus a Testcontainers one). `spring-kotlin-react`, `hono-react` and
`pulumi-gcp-ts` render exactly as before.

- It calls the new `quality-rust.yml` gate, which exists from **`gates-v17`**. `copier.yml`
  refuses `preset=rust-axum` with an older `gates_ref` rather than render a CI that calls a
  missing workflow.
- No `Cargo.lock` is rendered: `mise run install` writes it on first install and the project
  commits it — the gate requires it (`--locked`).
- Its `quality.yml` also calls `quality-mutation.yml` (cargo-mutants) as `service-mutation`:
  at `rigor: production` the lines a PR adds or modifies must score the central threshold.

---

## v0.14.0 — new projects pin `gates-v16`: mutation testing and the UI-slop check in CI

**Action: none to render; one decision to make.** The `gates_ref` default moves from
`gates-v15` to `gates-v16`, so **new** scaffolds get the jobs below from their first commit;
an existing project keeps its recorded pin through `copier update` and moves with
`/wellforge:upgrade` (the raise-only gates step) or `copier update --trust --data
gates_ref=gates-v16`. `gates-v16` also carries eval rubric `default-v4`. `hono-react` and `spring-kotlin-react` gain
three jobs in `.github/workflows/quality.yml` — `backend-mutation`, `frontend-mutation` and
`ui-slop` — **rendered only when the project's `gates_ref` is `gates-v16` or later**. A project
still on `gates-v15` gets an identical file after `copier update`; the jobs appear when
`/wellforge:upgrade` raises the pin (an explicit step, as always).

- At `rigor: production`, the mutation jobs fail a PR whose **changed lines** score under the
  central threshold (60%, provisional): the tests must notice those lines being wrong. Older
  code in the same files is not judged. `rigor: mvp`: advisory.
- If the first PRs after raising the pin go red on code the team is not ready to test yet,
  add `mutation-score-baseline: <n>` under `with:` of the mutation job — a per-project floor,
  raise-only, reviewed like the coverage baseline. Removing the jobs is not the fix.
- Stryker and PIT are added to `package.json` / `pom.xml` **for the CI run only**: nothing to
  install or commit. Locally, `run-mutation.sh <pkg> --install` does the same and restores the
  files afterwards.
- `ui-slop` is advisory at every tier: annotations on the PR, never a red build.
- `pulumi-gcp-ts`: nothing changes.

---

## v0.13.1 — `pulumi-gcp-ts`: the Pulumi CLI is pinned to an exact version

**Action (pulumi-gcp-ts only): none beyond the update.** `mise.toml` now pins
`pulumi = "3.274.1"` instead of `"3"`. The floating major resolved to 3.275.0, whose release
asset was re-uploaded after mise's checksum metadata was cached, so `mise install` failed
with a checksum mismatch in every project generated from this preset — and in WellForge's
own CI, which left `v0.13.0` red. An exact pin keeps a new Pulumi release from breaking an
install that worked yesterday; bump it deliberately, like any other pinned tool.

- If you already pinned Pulumi yourself, keep your line when copier shows the conflict.
- `hono-react` and `spring-kotlin-react`: nothing changes.
- `v0.13.0` is otherwise identical; prefer `v0.13.1` for pulumi projects.

---

## v0.13.0 — every project gets a release runbook, `RELEASING.md`

**Action: review one new file.** `copier update` adds `RELEASING.md` at the root: the
project's own release steps — `## Before` (checks before the dry-run), `## After` (what
follows the tag: deploy, publish, verify, announce) and `## Never` (rules) — which
`/wellforge:release` loads in Claude Code, Codex, Copilot and OpenCode alike. `AGENTS.md`
gains one line pointing to it.

- It is **yours**: listed in `_skip_if_exists`, so later updates never overwrite it. Fill it
  in when you next release, or leave the `(none yet — …)` lines.
- A step that is a command (a check, a deploy, a publish) belongs in a release-it hook in
  `.release-it.json` (`before:init`, `after:release`), not in the file: a hook runs for
  everyone who releases, an agent or not. `/wellforge:release` points out lines that should
  move.
- Needs plugin 2.63.0 for `/wellforge:release` to read it; an older plugin ignores the file.

---

## v0.12.1 — new projects pin `gates-v15`

**Action: none required.** The `gates_ref` default moves from `gates-v12` to `gates-v15`, so
only **new** scaffolds get it: an existing project keeps its recorded answer through
`copier update`. To move one, run `/wellforge:upgrade` (it offers the gates bump as a
separate, raise-only step) or `copier update --trust --data gates_ref=gates-v15`. No caller
change is needed: the inputs added since `gates-v12` are optional, and the one renamed
(`gitleaks-version` → `betterleaks-version`) is not passed by any template.

---

## v0.12.0 — secret files are denied by permission rules, and worktrees get their env

**Action: none required.** `copier update` adds both files; review the diff.

- `.claude/settings.json` gains a `permissions.deny` list: `Read` and `Edit` of `.env*` (not
  `.env.example`), `.envrc`, keys/certs and `secrets.y*ml` are denied, and so is `Read` of
  `.mise.local.toml` and `credentials.json`. Deny rules hold in every permission mode,
  including auto, and also stop `cat .env`. If your project keeps a secret file under another
  name, add it to the list yourself; if you had allowed reading one of these on purpose, the
  deny now wins — move that value into `.mise.local.toml` and read it through `mise env`.
- `.worktreeinclude` (new) lists the gitignored env files Claude Code copies into every
  worktree it creates, so a parallel agent no longer starts with an environment that resolves
  to nothing. Add any other small gitignored config your app needs to run.

---

## v0.11.0 — the security floor runs at every tier, and the frontend loses its dotenv file

**Action: two, both small** — a `gates_ref` bump and one file that disappears. Details at the
end.

**The floor was called in exactly one tier, and it was the tier nobody ships**

Every preset's `quality.yml` called `security-floor.yml` from inside
`{% if rigor == 'spike' %}` and `commit-lint.yml` only from the `else` branch. So the two
gates the docs call non-negotiable were each other's blind spot: a `spike` project had no
commit-message gate, and every `mvp` and `production` project — including the default — had
**no secret scan in CI at all**. Their only secret check was the semgrep regex rule, which
excludes test and example paths and scans the working tree rather than history.

All three tier-independent gates (`linear-history`, `commit-lint`, `security-floor`) are now
called outside the rigor branch. Nothing about the tier work changed: `mvp`/`production`
still call `quality-<stack>.yml`, `spike` still gets a build-sanity job.

Nothing caught this, because every existing check reads the *template*, where both strings
are plainly present. CI now renders each preset at `mvp` and `production` and asserts the
calls are in the output — and that the output parses as YAML, since a gate named in a file
GitHub cannot read is not a gate.

**The spike build job is now advisory**

`rigor-tiers` puts lint/typecheck/build in the advisory column at `spike`; the generated job
blocked. The job now carries `continue-on-error: true` and writes PASS/FAIL to the step
summary, so the debt stays visible without stopping the fast lane. The skill was already
right; the workflow was aligned to it rather than the other way round.

**What the security floor actually is**

The skills promised "secret scan, hardcoded credentials, CRITICAL-CVE audit". The first two
are the same check. The third has never run, and after measuring, it should not: the floor is
stack-neutral and blocks everywhere, and no CVE tool satisfies both today. `pnpm audit` is
Node-only. `osv-scanner` is stack-neutral — `quality-jvm.yml` already uses it — but reports
dev and production dependencies alike (no `--prod` flag, no dependency group in its JSON,
measured on 2.6.0), so blocking on it would contradict `quality-node.yml`'s own `--prod`
policy and fail every fresh scaffold today on a **dev** dependency.

The prose now says what the workflow does. CVE audits stay in `quality-node.yml` /
`quality-jvm.yml` at `mvp`/`production`, and the consequence is stated rather than implied:
**a `spike` has no CVE gate in CI.**

*Worth knowing regardless of tier:* `osv-scanner` reports `vitest@2.1.9` /
GHSA-5xrq-8626-4rwp at CVSS 9.8 in all three presets. It is a dev dependency, so
`pnpm audit --prod` does not see it, and the fix is a vitest major bump already tracked as
`specs/20260920-ts-stack-migration`. Nothing in this release changes it; it is recorded here
because it is currently invisible to every gate.

**The frontend dotenv file is gone**

The presets shipped a committed `frontend/.env` holding two non-secret `VITE_*` defaults, and
the project contradicted itself about it. The `connections` skill puts non-sensitive defaults
in `mise.toml` `[env]` and secrets in `.mise.local.toml`, "not a dotenv file". The plugin's own guards
refuse to read or write anything named `.env` — so the agent could not maintain the file that
`vite-env.d.ts` told it to keep in step. And in v0.10.1 the bare `.env` ignore rule excluded
that very tracked file.

The defaults moved to the root `mise.toml` `[env]` block. Vite reads `VITE_`-prefixed vars
from the process environment and prefers them over a dotenv file (measured on a real
scaffold, all three ways round), so `mise run frontend:dev` / `:build` resolve them with no
`envDir` or `envPrefix` configuration. `.gitignore` now ignores every dotenv file with no
exception, because the project commits none. Adding a browser-exposed var now touches
`frontend/src/vite-env.d.ts` for the type and root `mise.toml` for the value.

### The two actions

1. **`gates_ref` does not move on its own.** It is a recorded answer, so `copier update`
   keeps `gates-v11` and your project keeps calling the old floor — including the version
   with no checksum verification and no working `op://` allowlist. Raise it deliberately:

   ```sh
   copier update --data gates_ref=gates-v12
   ```

   `/wellforge:upgrade` does this as an explicit, raise-only step.

2. **If you edited `frontend/.env`,** copy anything you still need into the root `mise.toml`
   `[env]` block before updating — `copier update` deletes the file. Values never changed
   from the defaults need nothing; they are already in the new block. Anything in there that
   was actually secret was public the moment it was built, since Vite inlines `VITE_*` into
   the bundle — rotate it and move it server-side.

---

## v0.10.2 — spring-kotlin-react passes its own gates, and the compose promise is real

**Action: one command, and only if your `project_slug` contains a hyphen** — see the end.

`generated-gates` (added in v0.10.1) covered hono-react and pulumi-gcp-ts. Turning it on for
spring-kotlin-react found that a fresh scaffold failed its own gates too, and that two things
the preset documents were never wired.

**The docker-compose promise**

`AGENTS.md` and the `backend:run` task description both say Docker Compose starts
automatically. It did not. Spring Boot's compose support resolves the file against the
**process working directory** — `backend/`, because Maven runs there — while
`docker-compose.yml` lives at the monorepo root. It found nothing and said nothing.
`spring.docker.compose.file: ../docker-compose.yml` makes the documented behaviour the actual
behaviour: verified live in a linked worktree, `Using Docker Compose file …/docker-compose.yml`
then the container started and went healthy.

**The event publication registry**

With compose finally starting, the app got far enough to fail on something else:
`BadSqlGrammarException` on a missing `EVENT_PUBLICATION` table. `spring-modulith-starter-jdbc`
stores the registry there and nothing created it. `spring.modulith.events.jdbc.
schema-initialization.enabled: true` applies Modulith's own DDL on startup. This was latent
before: the POM used to name `spring-modulith-starter-jooq`, an artifact that has never been
published in any Modulith release, so the POM did not parse and the app never started at all.

**Gates that could not pass**

- The frontend had no test at all, and `mise run frontend:test` therefore failed on an empty
  run. It now ships `src/features/home/HomePage.test.tsx` with a jsdom `vitest.config.ts` and
  a `matchMedia` stub (Mantine needs it), plus the three dev dependencies they require.
- `eslint.config.ts` was not covered by any `tsconfig` include and could not be linted or
  type-checked; it is now `eslint.config.js`, which is what flat config expects anyway.
- `backend:run` and `backend:generate` are named in `AGENTS.md` but had no delegation tasks,
  so both failed with `task not found` — the exact failure the comment above that section
  warns about.
- `.claude/settings.json` pre-allowed `Bash(./mvnw:*)`. No wrapper is shipped; the tasks call
  `mvn` from mise. Now `Bash(mvn:*)`.
- The generated application class was `OrderserviceApplication`: `capitalize` was applied to
  the package's last segment, which is already lowercased with the word boundaries stripped.
  It now derives from `project_name`, which still has them.
- `db = none` did not compile — `Result.kt` imported `org.springframework.dao` unconditionally
  while the dependency is Postgres-only. Both the import and its `catch` are now guarded.

**Version tables that had drifted**

`AGENTS.md` claimed jOOQ 3.19.18 and Testcontainers 1.20.4 while the POM pinned 3.19.38 and
1.21.4 — and 3.19.18 was never published as a BOM, so a reader who trusted the table got a 404.
The table now points at `backend/pom.xml` instead of copying it. The `kotlin-springboot` skill
carried the same two wrong numbers and the phantom `-jooq` starter; both are corrected there.

**The one action.** `WF_DB_NAME` now replaces hyphens with underscores, matching hono-react
(Postgres accepts a hyphenated name only when quoted). If your `project_slug` has a hyphen,
your local dev database is about to be addressed under a new name, and the old one's data will
look like it vanished. It has not — it is still in the old database. Either re-run your
migrations against the fresh one (`mise run db:up`), or rename in place:

```sh
psql -h localhost -p "$WF_DB_PORT" -U postgres \
  -c 'ALTER DATABASE "my-service" RENAME TO my_service;'
```

CI, tests and throwaway environments need nothing: they create the database from scratch.

---

## v0.10.1 — the presets pass their own gates

**Action: none, beyond `copier update`** — with one thing to check, at the end. Every change
is inside files the template owns.

Until now a freshly scaffolded hono-react or pulumi-gcp-ts project failed its OWN
`mise run lint / typecheck / test / build` before anyone had written a line of code. CI
never caught it: the scaffold job asserted the contract files existed and never ran what the
preset ships. The new `generated-gates` job does.

**pulumi-gcp-ts**

- The root `mise run install / build / test / lint / dev` never worked at all. They declare
  `depends = ["infra:install"]` and so on, but no `infra:*` delegation tasks existed, so
  each failed with `task not found`. The other two presets carry that delegation block for
  backend/frontend; this preset shipped without it.
- `tsconfig.json` and `policy/tsconfig.json` paired `module: commonjs` with
  `moduleResolution: node16`, which tsc rejects outright (TS5110) — so typecheck and build
  failed before reading a single file. Now `node10`, keeping the CommonJS that Pulumi's
  Node runtime requires. The `pulumi-gcp-ts` skill's reference carried the same broken pair
  and is fixed with it.

**hono-react**

- `backend/vitest.config.ts` had no `test.exclude`, so the default `vitest` run picked up
  `src/db/*.integration.test.ts` and tried to reach a real database: `mise run test` failed
  with ECONNREFUSED on any machine without Postgres. Integration tests now have exactly one
  entry point, `mise run backend:test:integration`.
- The frontend's `test` block moved out of `vite.config.ts` into its own
  `vitest.config.ts`. It could not type-check where it was: the preset pins vite ^6 and
  vitest ^2, and vitest 2 bundles vite 5, so each of the two possible `defineConfig`
  imports produces a different TS2769. Splitting the files removes the conflict without
  moving the pins (that is specs/20260920-ts-stack-migration).
- `"typecheck": "tsc --noEmit"` ran against a solution-style `tsconfig.json` (`"files": []`)
  and therefore checked **nothing**, passing whatever the app contained. It is now
  `tsc -b --noEmit`.
- `@types/node` was missing although `vite.config.ts` uses `node:path` and `__dirname`;
  `vite-env.d.ts` needed a real `eslint-disable` for the declaration-merging exception its
  own comment already described; and the template's sources had never been run through the
  preset's own formatter.
- **`.gitignore` no longer ignores `frontend/.env`.** The bare `.env` rule excluded the very
  file the template ships, so `git add -A` silently dropped it and the frontend lost its
  non-secret `VITE_` defaults. The rules now match the spring preset: `.env` committed,
  `.env.local` and `.env.*.local` ignored.

  **This is the one thing to check after updating.** If your project has a
  `frontend/.env`, it was never tracked — git will now offer it as a new file. Look at it
  before committing: anything secret in there has been living untracked and should move to
  `.mise.local.toml`, which stays ignored.

**spring-kotlin-react is not covered by this release.** Its frontend lint/build (an
outdated `jiti`), its frontend test lane ("No test files found") and its backend ktlint
are still red on a fresh scaffold; the `generated-gates` job reports them on every push.
Nothing here regresses that preset — it is simply untouched.

**For the repo, not for projects:** `scripts/format-templates.sh` renders each preset, runs
the preset's own formatter over the output, and copies the result back into the template —
so the next edit is judged by the formatter the generated project will use. It never
rewrites a `.jinja` source automatically (its render has the answers baked in); those are
reported with a diff and applied by hand.

## v0.10.0 — per-worktree databases

**Action: one command, plus two reconciliations if you pinned things yourself.**

Both application presets now derive the database name, published host port and compose
project from the checkout's own path, so two git worktrees of one repo can no longer resolve
to the same database ([ADR 20260920-per-worktree-databases](adr/20260920-per-worktree-databases.md)).

1. **Run `mise trust` after the update.** This is the one required step. The update adds an
   `[env]` block that computes those values by executing `.wellforge/worktree-id.sh`, and
   mise refuses to run a config it has not been told to trust. The failure mode if you skip
   it is the quiet one: the variables resolve to nothing and every checkout falls back to the
   same database — exactly the situation the change removes. `mise run wt:info` prints what
   this checkout actually resolved; run it once and look.

2. **Your existing dev database is untouched.** The primary tree keeps the plain name and
   port 5432 on purpose; only linked worktrees are suffixed. Nothing to migrate, no data to
   move.

3. **Check the new scripts are executable** — `.wellforge/worktree-id.sh` and
   `.wellforge/db-guard.sh`. Copier preserves the mode on a clean create, but a three-way
   merge on an existing file can drop it:

   ```bash
   chmod +x .wellforge/*.sh
   ```

4. **`mise run test` and `mise run dev` now depend on `db:guard`.** It refuses when the
   configured database is not this checkout's. If it refuses on your primary tree, something
   in `.mise.local.toml` is pointing the project at a different database — that is a real
   finding, not a false positive. Setting `WF_DB_NAME` makes the guard agree with you; do it
   deliberately or not at all.

5. **New lane: `mise run backend:test:integration`** (Testcontainers, needs Docker). The
   default `mise run test` stays Docker-free. If your CI ran integration tests through
   `mise run test`, point it at the new task.

6. **JVM preset only — two pins moved**, and if you overrode either in your own `pom.xml`
   you must reconcile:
   - `spring-modulith-starter-jooq` → **`spring-modulith-starter-jdbc`**. The jOOQ starter
     has never existed in any published Spring Modulith release, so this dependency made the
     POM unparseable and the backend could not build at all. Your data access stays jOOQ;
     only the event-registry storage is JDBC.
   - Testcontainers `1.20.4` → **`1.21.4`**. 1.20.4 cannot find a Docker environment under
     OrbStack (its Docker-Desktop strategy throws before any other strategy is tried), so
     integration tests failed on machines where `docker ps` works fine. Do not jump to 2.x
     without a migration: it restructured the BOM and
     `org.testcontainers:postgresql`/`junit-jupiter` stop resolving.

**Optional knob, not a copier answer:** `WF_DB_BASE_PORT` in `.mise.local.toml`, if 5432 is
already taken on your machine. It is machine-local, which is why it is not a question — a
persisted answer would replay one machine's port choice into every future render.
