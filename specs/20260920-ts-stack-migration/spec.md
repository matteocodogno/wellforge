---
id: 20260920
slug: ts-stack-migration
status: done
rigor: production
created: 2026-09-20
updated: 2026-11-30
approved: 2026-11-30
done: 2026-12-01
---

# TypeScript stack migration — bring the Node presets to current majors

## Problem

**Since 2026-11-30 this is a security-floor failure, not only debt.** The B-01 pilot ran a
`hono-react` project's own gates in GitHub CI for the first time (wellforge-pilots,
`services/storefront`), and its dependency audit (`pnpm audit --prod --audit-level high`, part
of the security floor, never ratcheted) fails on two high advisories in the preset's pins:

| Package | Pinned | Advisory | Fixed in |
|---|---|---|---|
| `drizzle-orm` | `^0.37.0` | SQL injection via improperly escaped identifiers (GHSA-gpj5-g38j-94v9) | 0.45.2 |
| `zod` (via `@hono/zod-openapi` 0.18) | `^3.24.1` | memory exhaustion on oversized constrained collections (GHSA-mrhx-c7xc-m3w5) | 4.6.6 — no 3.x fix |

The zod fix exists only in zod 4, and `@hono/zod-openapi` 0.18 cannot use zod 4. So every
project generated from the preset is born with a red security floor, and the way out is
exactly the migration this spec has described since 2026-09-20.

The original problem still stands. The `hono-react` preset and the `hono-ts-backend` /
`react-ts-vite` skills pin a TypeScript stack one to three majors behind, and the skills'
examples use the pinned versions' idioms. Checked against the npm registry on 2026-11-30:

| Package | Pinned | Current | Gap |
|---|---|---|---|
| `zod` | `^3.24.1` | 4.6.7 | major — `.uuid()` → `z.uuid()`, `error.errors` → `error.issues` |
| `@hono/zod-openapi` | `^0.18.4` | 1.6.3 | major — **requires zod 4** |
| `drizzle-orm` / `drizzle-kit` | `^0.37.0` / `^0.28.1` | 0.45.4 / 0.31.11 | 0.x minors (each may break) |
| `@biomejs/biome` | `^1.9.4` | 2.6.9 | major — config migration (`biome migrate`) |
| `vitest` (+ `@vitest/coverage-v8`) | `^2.1.8` | 5.1.2 | three majors |
| `vite` | `^6.0.0` | 8.4.0 | two majors |
| `typescript` | `^5.7.2` | 7.0.2 | two majors |

Raising the numbers alone would ship a preset whose own examples don't compile, which is why
it was deferred on 2026-09-20 (`hono-ts-backend/references/project-setup.md` records that
decision). The blocker named then, no green baseline to compare against, is gone. Template
v0.18.1 is green on lint, typecheck, test, build and coverage (99%/100%) in CI and in the
pilot; only the audit is red.

## User stories

### US-0: A new hono-react project passes its own security floor
As a developer running `/wellforge:new` with `hono-react`, I want the generated project to
pass the dependency audit its gate runs, so that its first CI run is not red on a known
vulnerability in the template's own pins.

**Acceptance criteria:**
- AC-0.1: Given a fresh `hono-react` render (`db=postgres` and `db=none`), when
  `pnpm audit --prod --audit-level high` runs in `backend/` and `frontend/`, then it reports
  no high or critical advisory.
- AC-0.2: Given this repository's CI, when `generated-gates (hono-react)` runs, then it runs
  that audit, which closes the gap recorded in the job until this change.
- AC-0.3: Given the B-01 pilot's `services/storefront`, when it is upgraded to the release
  carrying this change, then its `quality · storefront` workflow is green, audit included.

### US-1: A new project scaffolds on a current, coherent stack
As a developer running `/wellforge:new`, I want the generated Node project to use current
major versions, so that I am not starting a new codebase on a migration I will have to do.

**Acceptance criteria:**
- AC-1.1: Given the `hono-react` preset, when `mise run install && mise run build && mise run test`
  runs on a freshly generated project, then all three succeed with the bumped pins.
- AC-1.2: Given the generated backend, when `mise run lint` runs under Biome 2.x, then it
  passes with a migrated config and no deprecated-option warnings.
- AC-1.3: Given the generated project, when `node dist/index.js` runs after `mise run build`,
  then the process reaches runtime (env validation is the only acceptable failure).
- AC-1.4: Given the generated project, when the gate's coverage runs (`vitest run --coverage`
  with the central thresholds), then backend and frontend still meet 80% lines / 70%
  branches. The coverage scope added in v0.18.1 survives the Vitest upgrade.

### US-2: Skill examples compile against the versions they pin
As an agent writing code from `hono-ts-backend` or `react-ts-vite`, I want every example to
use the idioms of the pinned major, so that code I copy runs.

**Acceptance criteria:**
- AC-2.1: Given the skills' zod examples, when reviewed against zod 4, then no example uses
  `.uuid()` as a string method or reads `error.errors`.
- AC-2.2: Given every TypeScript block in both skills, when extracted and type-checked
  against the bumped versions, then each compiles.
- AC-2.3: Given the version table in `project-setup.md`, when compared against the preset's
  `package.json`, then every shared package matches — one source of truth, no second list.

### US-3: The deferral note stops lying once it's done
As a maintainer, I want the "pins are a major behind" warning removed in the same change
that bumps them, so that the docs never describe a state that no longer exists.

**Acceptance criteria:**
- AC-3.1: Given the migration is complete, when `project-setup.md` is read, then the
  staleness note is gone and the pins shown match the preset.
- AC-3.2: Given this spec, when the work lands, then its status is `done` via
  `/wellforge:done` — or `archived` with a reason, if the decision is reversed.

## Non-goals

- **The JVM preset.** Spring Boot moved to 4.0.10 in template v0.18.2 for the same audit
  reason (B-01). Its frontend shares the React/Vite stack, and its audit is clean. Moving
  its `vite`/`vitest` pins to match is a follow-up, not part of this change.
- **Tailwind 4.** CSS-first with no JS config: a frontend restyle, not a pin bump. Split it
  out unless the frontend build forces it.
- **Effect 4 and postgres-js 4.** Both majors appeared after this spec was written. Effect
  stays on 3.x (the latest 3.x minor) and postgres-js on 3.x. Adding two more majors to an
  already wide migration is how it stops being finishable.
- **Chasing the newest version at merge time.** Pick the majors, verify them, land them. A
  migration that re-targets mid-flight never finishes.
- Changing what the presets *do*. This is a version migration, not a redesign.

## Constraints

- Templates change, so landing this requires a template release to reach existing projects,
  and existing projects adopt it through `/wellforge:upgrade`, not automatically. Projects
  that wrote zod 3 / `@hono/zod-openapi` 0.x code of their own migrate that code
  themselves; the migration note must say what changed and how to find it.
- **TypeScript 7** may lag one major if the planning spike finds the preset's config
  (`moduleResolution: "bundler"`, `isolatedModules`, `verbatimModuleSyntax`) unsupported or
  its ecosystem (Biome, Vitest, Drizzle types) not ready. That is a plan-level decision
  recorded in plan.md. It is not a reason to block US-0, which needs only zod, the OpenAPI
  layer and drizzle.

## Open questions

All three are accepted as planning risks: the architect answers them in plan.md with a
measured spike on a fresh render, before tasks are derived.

- [x] Does `@hono/zod-openapi` 1.x change the route-definition API beyond the zod 4
      requirement? — accepted: answered in plan.md by building the preset's health route
      against it
- [x] Is TypeScript 7 safe for the preset's config? — accepted: see Constraints. Lag one
      major if not
- [x] Does Vitest 2 → 5 break the coverage config that feeds the gate? — accepted: AC-1.4
      makes it verifiable
