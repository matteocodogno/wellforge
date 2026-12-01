---
spec: 20260920
status: approved
approved: 2026-11-30
---

# Plan: TypeScript stack migration (hono-react)

Everything below was measured on 2026-11-30 in a spike: a fresh `hono-react` render
(`db=postgres`, template HEAD after v0.18.1), its pins raised to the targets, every check the
gate runs executed. The spike is the evidence; the plan is the spike made repeatable.

## Target versions

| Package | From | To | Where |
|---|---|---|---|
| `zod` | ^3.24.1 | ^4.6.7 | backend |
| `@hono/zod-openapi` | ^0.18.4 | ^1.6.3 | backend |
| `hono` | ^4.6.15 | ^4.13.23 | backend (same major) |
| `drizzle-orm` / `drizzle-kit` | ^0.37.0 / ^0.28.1 | ^0.45.4 / ^0.31.11 | backend, db=postgres |
| `@biomejs/biome` | ^1.9.4 | ^2.6.9 | backend |
| `vitest` / `@vitest/coverage-v8` | ^2.1.8 | ^5.1.2 | both |
| `vite` | ^6.0.0 (frontend) | ^8.4.0 | frontend, **and backend as a dev dependency** (see 3) |
| `@vitejs/plugin-react` | ^4.3.4 | ^6.3.0 | frontend |
| `typescript` | ^5.7.2 | **^6.0.3** (not 7) | both |
| `@testing-library/jest-dom` | ^6.6.3 | ~6.9.1 | frontend (see 4) |

Unchanged on purpose (spec non-goals): `effect` 3.x, `postgres` 3.x, `@hono/node-server` 1.x
(it works unchanged), Tailwind, ESLint 9.

## The open questions, answered by the spike

1. **`@hono/zod-openapi` 1.x and the route API.** No change for the preset. The health route,
   its schemas and `app.doc()` compile and serve the same document under 1.6.3 with zod
   4.6.7. Error-handler test: zod 4's `ZodError.issues[].path` keeps the same shape.
2. **TypeScript 7.** The backend is green on 7.0.2, but `typescript-eslint` (frontend lint)
   declares `typescript <6.1.0` even at its latest (8.74.0). So the preset lags one major, as
   the spec allows: **6.0.3 on both halves**, one version for the preset and the skills.
   TS 7 is a follow-up for when typescript-eslint supports it.
3. **Vitest 2 → 5 and the coverage gate.** The coverage config from v0.18.1 (`include`,
   `exclude`) works unchanged: backend 100% lines / 90% branches, frontend 100%/100%
   (AC-1.4). One break: Vitest 5 resolves its `vite` peer from whatever is hoisted. In the
   backend, which has no Vite of its own, that was Vite 5, and Vitest failed to start
   (`./module-runner` not exported). Fix: declare `vite ^8.4.0` as a backend dev dependency.

Measured after the changes below: backend typecheck, lint, build, unit tests with coverage at
80/70, the Testcontainers lane (2 tests against real Postgres), `drizzle-kit generate`, and
`node dist/index.js` serving `/health` and `/openapi.json` are all green. Frontend typecheck,
lint, build and tests with coverage are green. **`pnpm audit --prod --audit-level high` is
clean in both** (one moderate in the backend, below the gate's level) — AC-0.1.

## Architecture

No architecture change; the preset does the same things on newer versions. The changes, all
in `templates/hono-react/template/{{ repo_path }}/` unless noted:

1. **`backend/package.json.jinja`, `frontend/package.json.jinja`** — the pins above.
2. **`tsconfig.json` (backend), `frontend/tsconfig.app.json`** — drop `"baseUrl": "."`. TS 6
   deprecates it (TS5101, an error by default) and TS 7 removes it. `paths` already use
   `./src/*`, so they resolve relative to the tsconfig without it.
3. **`backend/biome.json`** — the output of `biome migrate --write`: the `organizeImports`
   assist, `preset: recommended`, `files.includes` with `!` negations, plus
   `!src/db/migrations` (drizzle-kit writes `meta/_journal.json` there, generated, and
   Biome would otherwise fail lint on it after the first `db:generate`). The import order
   Biome 2 sorts differently (package imports first) is applied to the template sources
   and tests.
4. **`frontend/package.json.jinja`** — `@testing-library/jest-dom` `~6.9.1`. 6.10.0 is
   deprecated upstream as "an incorrect minor release with breaking changes", and `^6.6.3`
   resolves to it.
5. **`frontend/eslint.config.js`** — ignore `coverage/` too. A pre-existing bug the spike
   surfaced: after a local coverage run, `pnpm lint --max-warnings 0` fails on the HTML
   report's own `eslint-disable` comments.
6. **`frontend/vitest.config.ts`** — its comment explains the split from `vite.config.ts` by
   the Vite 6 / Vitest 2 type mismatch, which no longer exists. Keep the split (one file per
   tool, like the backend), and correct the comment.
7. **Skills** (`wellforge-plugin/skills/hono-ts-backend`, `react-ts-vite`):
   - zod 4 idioms across both: the spike counted 23 lines with zod 3 usage
     (`.uuid()`/`.email()` as string methods, `error.errors`, `z.string().datetime()`).
   - `hono-ts-backend/references/project-setup.md` — the version table becomes the preset's
     pins (AC-2.3), and the "a major behind" note goes (AC-3.1).
   - **Every TypeScript block compiles (AC-2.2)**: 126 blocks (81 + 45) at planning; 129 by the end, 97 compiled and 32 fragments. A new script,
     `scripts/check-skill-examples.py`, extracts each ```ts / ```tsx block into a scratch
     project that has the preset's dependencies and runs `tsc --noEmit` on it. A block that
     is a fragment by design (it references names defined elsewhere) is fenced
     ```ts fragment and is skipped, with a count printed. That keeps the rule enforceable
     instead of aspirational. Wired into `check-all.sh` and a CI job.
     *Amended in implementation (2026-12-01, after the eval):* fencing every block that uses
     a project name would have left most of them unchecked, so context is resolved first.
     The project's own imports become per-name `any` stubs. A library export a snippet
     forgot to import gets the real import, so its API is still checked. Other missing
     names are declared `any`, except a near-miss of a library or imported name (a typo,
     e.g. `useEfect`), which fails. Fragments remain for blocks that cannot compile alone by
     design: several files in one block, placeholders, anti-patterns, and Effect chains over
     services the snippet does not define. Because zod 4 only *deprecates* the zod 3 string
     formats, which therefore compile, a lint pass over every block, fragments
     included, fails on a listed set of zod 3 idioms (chained calls too) — a list, not a
     parser: what it does not match is recorded below as an accepted limit. *Second fix round, 2026-12-01:*
     - A missing name that one skill block imports from a library elsewhere gets that real
       import, unless several modules export it (`defineConfig`), in which case it stays
       `any`.
     - Near-miss detection compares against the libraries' real vocabulary: the names
       exported by the installed dependencies' `.d.ts` files, for PascalCase names only,
       because lower-case project variables would hit near-misses by sheer volume.
     - The case exemption is only the instance-of-a-class convention (`queryClient`), so
       `usestate` fails.
     - Every run lists the project names typed `any`.
     - `--plant` plants seven failure kinds and requires every one caught.
     *After the second re-QE, the third eval and QE rounds 4–9 (2026-12-01):* the lint reads
     each block through a small scanner. The scanner blanks comments (full-line and
     trailing), string contents and regex-literal bodies, keeping quotes, slashes and
     newlines. A bare identifier string (`'message'`) is kept. So a comment inside a chain,
     a `'src/*'` glob, a `{n}` in a regex or a `'see (x'` string cannot hide or fake code. A
     `/` starts a regex after an operator, an opening bracket, a comma or
     `return`/`typeof`/`case`, the usual heuristic. Template literals are blanked whole. Its
     patterns, each bounded by the call it belongs to:
     - `z.string(…)` / `zod.string(…)` / `z.coerce.string(…)` (not `foo.z.`), any chain of
       calls two parenthesis levels deep, then one of the string formats it lists (`email`,
       `uuid`, `url`, `datetime`, `date`, `time`, `duration`, `cuid`, `ulid`, `xid`, `ksuid`,
       `ip`, `jwt`, `base64url`, …);
     - `.errors`, `.format()`, `.flatten()` on `e` or a name ending in `err`/`error`;
       `.passthrough()`, `.merge(PascalCase…)`, `required_error`, `invalid_type_error`,
       `errorMap`, `nativeEnum`, `ZodIssueCode`, `ZodSchema`, `ZodTypeAny`;
     - an object with a `message` key anywhere in it (`message:`, shorthand `message`, quoted
       `'message'`) in one of four positions:
       - inside a `.refine(…)`/`.superRefine(…)` call (its own parentheses, not the next
         statement's);
       - as the second argument of a listed check (`.min`, `.max`, `.length`, `.regex`, …),
         or the only argument of a check that takes no value (`.int`, `.positive`,
         `.nonnegative`, `.finite`, `.safe`, `.nonempty`, …); neither check position fires on
         a `Schema.`/`S.` receiver, because Effect Schema has its own `.int({ message })`;
       - as the second argument of a `z.<type>(…)`, a type argument allowed: generics
         three levels deep, function types included unless a parenthesised type sits inside
         another one's parentheses (`<(a: (b) => void) => void>`) (`z.enum([…], {…})`, `z.array(x, {…})`,
         `z.custom<(a: string) => T>(fn, {…})`);
       - as the first argument of a `z.<type>(…)` other than `z.object`, where `message` is
         a field.

     `--plant` plants eighteen broken blocks. It also runs seventeen pieces of legitimate code
     that look close, and fails if any of them is flagged. They include a notification's
     `{ message }`, a schema field named `message`, `ctx.addIssue({ message })` inside
     `.superRefine`, react-hook-form's `min: { value, message }`, `formState.errors`, a
     `'src/*'` glob, a division, Effect Schema's `Schema.int({ message })`, and zod 4's
     `{ error: (iss) => iss.message }` and `{ error: message }` (a property read and a
     variable, not keys: the key must follow `{` or `,`). The `.d.ts` vocabulary is read in full, in sorted order,
     so it is the same on macOS and CI.

     **Accepted limits.** The lint matches text against a list. It does not parse and does
     not resolve types, so it misses what the list does not name. The skills contain none of
     these forms (QE and eval searches):
     - a format method on a schema held in a variable (`S.uuid()` where `S = z.string()`);
     - `.errors` on a variable whose name does not end in `err`/`error`;
     - an alias other than `z`/`zod`, a chain nested deeper than two parenthesis levels, and
       a type argument nested deeper than three levels;
     - a `{ message }` nested inside the params object is not reached: the lint reads a
       nested `{ … }` whole. So a destructured parameter in zod 4's error function,
       `{ error: ({ message }) => … }`, is not flagged (harmless: zod 4's raw issue has no
       `message`, so the form does not arise);
     - the receiver test is by name: a zod schema held in a variable named `Schema` or `S`
       (`S.positive({ message })`) is not checked, and an Effect chain whose `.int(` starts a
       new line after a bare `Schema` is flagged;
     - the other way round: a non-zod validator with zod's check names on a receiver other
       than `Schema`/`S` (yup's or joi's `.positive({ message })`) is flagged. The stack
       teaches neither library;
     - zod code inside a template literal's `${…}`, which is blanked with the rest of the
       literal;
     - a regex literal the heuristic reads as a division (after `)` or an identifier, as in
       `x = cond ? a : b /re/`): telling them apart for certain needs a parser;
     - a `{ message }` params object in a position the list does not name (a check outside
       the list, a custom method, a third argument), or nested deeper than one brace level
       inside it;
     - `.merge(lowerCase)` (the name collides with lodash);
     - a typo of a lower-case or short name (`defineConfg`, `Hnoo`) stays `any`: near-miss
       detection is PascalCase-only, with a 0.85 cutoff;
     - a typo inside a fragment (fragments are not compiled; the lint still reads them).
8. **`.github/workflows/ci.yml`** — `generated-gates (hono-react)` gains the dependency audit
   (closing the gap the job records, AC-0.2). The frontend test step's coverage keeps
   working unchanged.
9. **Docs** — `docs/TEMPLATE-MIGRATIONS.md` (the next minor, v0.19.0: zod 4 and
   `@hono/zod-openapi` 1 change code a project wrote itself — what to look for and the zod
   4 changelog), FEATURES/README/site where they name versions, `PLAN.md`.

## Data model

None. drizzle-orm 0.45 reads the existing schema and generates no migration ("No schema
changes, nothing to migrate").

## API contracts

Unchanged: the scaffold's `/health` and `/openapi.json` answer the same (measured).

## Test strategy

| AC | Test | Level |
|---|---|---|
| AC-0.1, AC-1.1, AC-1.4 | `generated-gates (hono-react)`: install, lint, typecheck, test, build, coverage at the gate thresholds and now the audit, on a fresh render | CI |
| AC-0.2 | the same job's audit step, hono-react included | CI |
| AC-0.3 | the pilot's `services/storefront` upgraded to v0.19.0; `quality · storefront` green on GitHub | pilot |
| AC-1.2 | Biome 2 lint in the same job, with no deprecated-option output (`biome check` exits 0 and the migrated config has no `recommended`) | CI |
| AC-1.3 | a new step: `node dist/index.js` with an unreachable `DATABASE_URL` answers `/health` (503) and `/openapi.json` | CI |
| AC-2.1, AC-2.2 | `check-skill-examples.py` (compiles every non-fragment block) + a grep for the zod 3 idioms | unit, CI |
| AC-2.3 | `check-docs.py` rule: `project-setup.md`'s table equals the preset's `package.json` pins | unit |
| AC-3.1 | the same rule fails while the staleness note is present | unit |
| root render | `check-root-render.sh` reports the diff; the commits carry `Root-Render: changed` | CI |

## Risks

- **A skill example is wrong in a way the compiler cannot see** (wrong behaviour, right
  types). AC-2.2 is compile-only; the zod 4 behaviour changes (error shapes, defaults
  inside optional fields) are reviewed by hand against the zod 4 migration guide.
- **Projects that wrote zod 3 code** must migrate it themselves; `copier update` cannot.
  The migration note lists the idioms and the guide; a minor template release, not a patch.
- **Fragment fences hide a broken block.** The script prints how many blocks it skipped;
  the count is in the CI log and in the PR, so a jump is visible.
- **ESLint 9 is deprecated upstream** (spike warning). Out of scope here; filed as a
  follow-up with TS 7.

## Security

Security-sensitive: **YES** — the point of US-0 is closing two high advisories (SQL
injection in drizzle-orm identifiers, memory exhaustion in zod). The owasp-reviewer pass
checks that no code path keeps a vulnerable version (lockfile, transitive zod 3 through
another package) and that the audit gate is truly wired for hono-react.
