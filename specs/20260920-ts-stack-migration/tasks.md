---
spec: 20260920
generated: 2026-11-30
synced: 2026-12-01
---

# Tasks: TypeScript stack migration (hono-react)

<!-- Re-synced 2026-12-01 after plan item 7's last wording fix (33acd42): no task changes. -->

- [x] T1: Backend on the target stack — refs: US-0, US-1, AC-0.1, AC-1.1, AC-1.2, AC-1.3, AC-1.4 — deps: none
  - touch: `templates/hono-react/template/{{ repo_path }}/backend/*` (package.json.jinja, tsconfig.json, biome.json, sources and tests for the import order)
  - done when: a fresh render (db=postgres and db=none) passes install, lint (Biome 2, no deprecation output), typecheck, build, unit tests with coverage ≥ 80/70, `pnpm audit --prod --audit-level high`, the integration lane and `drizzle-kit generate`; `node dist/index.js` answers /health and /openapi.json

- [x] T2: Frontend on the target stack — refs: US-0, US-1, AC-0.1, AC-1.1, AC-1.4 — deps: none
  - touch: `templates/hono-react/template/{{ repo_path }}/frontend/*` (package.json.jinja, tsconfig.app.json, eslint.config.js, vitest.config.ts)
  - done when: a fresh render passes install, lint (also after a coverage run), typecheck, build, tests with coverage ≥ 80/70 and the audit

- [x] T3: CI proves it — refs: AC-0.2, AC-1.3 — deps: T1, T2
  - touch: `.github/workflows/ci.yml` (`generated-gates`)
  - done when: `generated-gates (hono-react)` runs the dependency audit and a start-up check of the built backend; the comment recording the gap is gone

- [x] T4: Skills speak zod 4 and pin what the preset pins — refs: US-2, US-3, AC-2.1, AC-2.3, AC-3.1 — deps: T1, T2
  - touch: `wellforge-plugin/skills/hono-ts-backend/**`, `wellforge-plugin/skills/react-ts-vite/**`, `wellforge-plugin/scripts/check-docs.py`, its test
  - done when: no zod 3 idiom left (grep); `project-setup.md`'s table equals the preset's pins and the staleness note is gone; a check-docs rule fails on a copy with a mismatched pin or the note back

- [x] T5: Every skill example compiles — refs: AC-2.2 — deps: T4
  - touch: `scripts/check-skill-examples.py`, `scripts/tests/*`, `scripts/check-all.sh`, `.github/workflows/ci.yml`, the two skills (fragment fences)
  - done when: the script type-checks every non-fragment ts/tsx block against the preset's dependencies, prints the fragment count, passes, and fails on a planted broken block; `--plant` catches all eighteen planted kinds and flags none of its seventeen legitimate look-alikes (plan item 7), and the lint's accepted limits are the ones plan item 7 lists

- [x] T6: Docs and migration note — refs: US-3, Constraints — deps: T1–T5
  - touch: `docs/TEMPLATE-MIGRATIONS.md` (v0.19.0), `docs/FEATURES.md`, `README.md`, `site/index.html`, `docs/plans/PLAN.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`
  - done when: the migration note says what a project's own zod 3 / zod-openapi 0.x code must change; docs name the new versions; `check-docs.py` passes

- [x] T7: Released and proven on the pilot — refs: AC-0.3 — deps: T1–T6
  - touch: none in this repository (releases; `wellforge-pilots/services/storefront`)
  - done when: template v0.19.0 is released; the pilot's storefront upgraded to it is green on GitHub, audit included
