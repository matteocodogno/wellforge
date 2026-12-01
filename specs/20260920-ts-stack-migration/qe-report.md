## QE verdict: PASS   (measured at 70382c3, working tree clean before this report; rigor production, full mode)

Fresh renders of `hono-react` at db=postgres and db=none from this worktree (HEAD includes the
ESLint 10 commit 70382c3), Node 22 / pnpm 10 via mise. All checks below were executed by QE.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC-0.1 audit, backend + frontend, both db variants | no high/critical | `pnpm audit --prod --audit-level high` exit 0 x4; frontend "No known vulnerabilities"; backend 1 moderate only | ✓ |
| AC-0.2 CI `generated-gates (hono-react)` audits | step runs the audit for hono-react | ci.yml "dependency audit at the gate level" covers hono-react (backend+frontend), gap comment gone; job green at cafc1e2 (CI run 46530969201). HEAD 70382c3 not yet run in CI | ✓ |
| AC-0.3 pilot storefront on template v0.19.0 | quality workflow green, gates ran | run 46526682240 ("upgrade to template v0.19.0") success; Backend and Frontend quality: Lint, Type check, Tests + coverage, Dependency audit, Semgrep all `success` (not skipped) | ✓ |
| AC-1.1 install, build, test | all succeed | install/build/test exit 0 in both halves, both variants | ✓ |
| AC-1.2 Biome 2 lint | passes, no deprecation output | `biome check .` "Checked 24 files ... No fixes applied", no warnings | ✓ |
| AC-1.3 built backend starts | reaches runtime | postgres, unreachable DATABASE_URL: /health 503 (database down), /openapi.json 3.1.0 with /health; db=none: /health 200, /openapi.json served | ✓ |
| AC-1.4 coverage 80 lines / 70 branches | >=80 / >=70 | backend postgres 100 lines / 90 branches (10 tests); backend none 100 / 83.3 (9 tests); frontend 2 tests, thresholds met (exit 0) | ✓ |
| Typecheck (TS 6.0.3) | clean | tsc exit 0, all 4 packages | ✓ |
| Frontend lint ESLint 10, also after coverage run | exit 0, max-warnings 0 | exit 0 both before and after coverage | ✓ |
| Integration lane (db=postgres, Docker) | pass | `test:integration` 2/2 against real Postgres | ✓ |
| `drizzle-kit generate` | no breakage | "No schema changes, nothing to migrate" | ✓ |
| AC-2.1 no zod 3 idioms in skills | none | grep: no `error.errors`, no string-method `.uuid()/.email()`; `.datetime()` hits are `z.iso.datetime()` (zod 4) | ✓ |
| AC-2.2 skill examples compile | 0 failing | `check-skill-examples.py`: 97 checked, 32 fragments skipped, 0 failing; `--plant`: broken block caught (TS2339 `errors`) | ✓ |
| AC-2.3 / AC-3.1 check-docs pin rule | pass; fails on mismatch/note | `check-docs.py` ok (version 2.76.0 in sync); `check-docs-drift.test.py` 12 passed, 0 failed incl. "mismatched pin fails" and "'a major behind' note returns fails"; no "major behind" text left in project-setup.md | ✓ |
| AC-3.2 spec status `done` | done via /wellforge:done | spec.md `status: in-progress` | pending (closing step, not a defect; run /wellforge:done after this verdict) |
| ESLint 10 commit regression | no AC broken | all frontend ACs above measured on HEAD including it | ✓ |
| Mutation (backend db=postgres, run-mutation.sh + mutation-report.py) | advisory at this stage | score 39.8% (covered 47.1%), 108 mutants, 46 survived, 16 uncovered; survivors are OpenAPI metadata strings, env/logger literals, health route schemas | ADVISORY |

Defects: none.

Advisory notes (not defects, no fix round):
1. Mutation score 39.8% on the scaffold. No baseline from before the migration was measured, so
   this cannot be attributed to the migration; survivors are mostly literal/metadata mutants in
   scaffold code.
2. Vite 8 prints "config uses features unsupported by configLoader: 'native' - `__dirname`
   (vitest.config.ts, vitest.integration.config.ts)" on every vitest run in the backend and
   frontend. Harmless today; a future Vite major makes native the default. Use
   `import.meta.dirname` in the template configs.
3. pnpm install warns of deprecated subdependencies (esbuild-kit via drizzle-kit, glob, whatwg-encoding). Upstream.
4. The ESLint 10 commit 70382c3 is local only; CI has not run on it. CI run e265b29 failed on
   `generated-gates (rust-axum)` and the release guard, unrelated to hono-react.

Environment faults:
- First mutation run exited 2 ("DATABASE_URL expected string") because the sandbox had no env
  file; the CI gate has an "Export env file" step. Re-run with DATABASE_URL set succeeded. Not a defect.

Blocked: none. Tests added: none. Temp renders removed. owasp-reviewer pass: recommended per
plan.md Security (the lockfile / transitive-zod-3 check); the audit result here covers
advisories only.

---

# Re-verification after the eval fix round (2026-12-01)

## QE verdict: PASS (production mode)        (measured at 3865e60)

3865e60 = 0f8310c (eval fix round) + commits of other specs on top; also in range since 70382c3:
4a0eb7e (hardening), f0d1c0f (mise pin). Tree clean when measured. Nothing in this pass changed
the tree except this section; no test added. I found one non-AC residual (advisory note 1).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing | ✓ |
| `--plant` | all 3 kinds caught | 100 checked, 3 failing, all caught: zod3-error (TS2339 `errors`), zod3-deprecated (`z .string() .email(` split across lines), typo (TS2552 `useEfect`, did you mean `useEffect`) | ✓ |
| AC-2.1 own search (plugin + codex copy) | no `.uuid()`/string-format method, no `error.errors` | own multi-line regex over every file under both trees: 0 hits for `z.string().email/uuid/url/datetime/ip/...` (incl. split across lines, with arguments), 0 for `error.errors`/`err.errors`, 0 for `required_error`/`invalid_type_error`/`errorMap`/`nativeEnum`/`.merge(`/`.flatten`/`.format`. validation-errors.md:51-53 and :660 now `z.email({ error })` / `z.uuid({ error })`. Only hits outside skills: `wellforge-plugin/scripts/tests/fixtures/mutation/hono-backend.json:613,2106` (a recorded mutation-tool fixture, not a skill) | ✓ |
| Codex copy in sync | identical | `diff -rq` of hono-ts-backend and react-ts-vite, plugin vs codex: no difference | ✓ |
| Fresh render hono-react db=postgres + db=none, install `--ignore-scripts` | exit 0 | 0 in backend and frontend, both variants (deprecated-subdependency warnings only, upstream) | ✓ |
| Lint (Biome 2 backend, ESLint 10 `--max-warnings 0` frontend) | 0 | 0 x4; frontend lint 0 again after a coverage run | ✓ |
| Typecheck | 0 | 0 x4 | ✓ |
| Build | 0 | 0 x4 | ✓ |
| Coverage, thresholds enforced (`--coverage.thresholds.lines=80 --coverage.thresholds.branches=70`) | >=80 / >=70 | exit 0 x4. backend postgres 10 tests, 100 lines / 90 branches; backend none 9 tests, 100 / 83.33; frontend 2 tests, 100 / 100 (both) | ✓ |
| `pnpm audit --prod --audit-level high` | exit 0 | exit 0 x4; frontend "No known vulnerabilities"; backend 1 moderate only | ✓ |
| Integration lane (db=postgres, Testcontainers) | pass | `test:integration` 2/2 | ✓ |
| Built server (`node dist/index.js`, port 3901/3902) | /health, /openapi.json | postgres, unreachable DB: /health 503 `database: down`, /openapi.json 3.1.0 `['/health']`; none: /health 200, /openapi.json 3.1.0 | ✓ |
| Vite 8 `__dirname` warning | gone | no "__dirname", "configLoader" or "unsupported" in any install/lint/typecheck/build/coverage/integration log, both variants; vitest/vite configs use `import.meta.dirname` | ✓ |
| plan.md amendment | describes context resolution | plan.md item 7 "Amended in implementation (2026-12-01, after the eval)": per-name `any` stubs, real imports for forgotten library exports, near-miss typo fails, fragments by design, zod 3 lint over all blocks, `--plant` proves 3 kinds. Matches script behaviour measured above | ✓ |
| TEMPLATE-MIGRATIONS v0.19.0 note | no overclaim | now says typecheck lists what zod 4 REMOVED; what it only DEPRECATED (`z.string().email()` etc., `message:` params, `.merge()`) compiles, so search for those, with the replacements listed | ✓ |
| AC-0.1 audit, both halves, both variants | no high/critical | see audit row | ✓ |
| AC-0.2 CI `generated-gates (hono-react)` audits | step present | ci.yml audit step unchanged since cafc1e2 (green, run 46530969201); only diff since is the mise pin (f0d1c0f). CI for 3865e60 is still `in_progress`; not awaited | ✓ (carried, step unchanged) |
| AC-0.3 pilot storefront on v0.19.0 | green | not re-run; carried from the 70382c3 pass (run 46526682240) | ✓ (carried) |
| AC-1.1 install/build/test | all succeed | install, build, test/coverage exit 0 | ✓ |
| AC-1.2 Biome 2 lint | passes, no deprecation output | exit 0, no warnings | ✓ |
| AC-1.3 built backend starts | reaches runtime | see server row | ✓ |
| AC-1.4 coverage 80/70 | met | see coverage row | ✓ |
| AC-2.1 | none | see own-search row (spec wording: no string-method `.uuid()`, no `error.errors`) | ✓ |
| AC-2.2 | 0 failing | 0 failing, and the checker now fails typos | ✓ |
| AC-2.3 / AC-3.1 | pass | `check-docs.py` ok (version 2.76.0 in sync); `check-docs-drift.test.py` 12 passed, 0 failed | ✓ |
| AC-3.2 spec status `done` | done | spec.md still `in-progress` | pending (closing step via /wellforge:done, not a defect) |

Defects: none.

Eval findings, each re-checked: (1) AC-2.1 two zod 3 idioms: fixed, no occurrence left. (2) typo passed as `any`: fixed, `--plant` proves it. (3) plan.md silent on context resolution: amended. (4) migration note overclaim: corrected.

Advisory notes (not defects):
1. Residual zod 3 forms in skills that zod 4 deprecates, outside AC-2.1's wording and outside the new lint: `.refine(..., { message: '...' })` at hono-ts-backend/references/validation-errors.md:74, :160 and routing-middleware.md:165 (and the codex copy), and `code: z.ZodIssueCode.custom` at validation-errors.md:178-179. They compile and work in zod 4 (`error` is the preferred name). The v0.19.0 migration note itself tells users to search for `message:` params, so the skills still teach what the note says to migrate. Suggest `{ error: '...' }` / `code: 'custom'` and adding both to the ZOD3 lint. Not blocking: the AC text is met.
2. Mutation score 39.8% on the scaffold from the previous pass is unchanged and still has no baseline; no `mutation.json` in the spec dir (eval note).
3. CI for 3865e60 was in progress at measuring time; the last completed ci runs (e265b29) failed in rust-axum and the release guard, unrelated to hono-react.

Environment faults: first install failed in each render with "mise config not trusted" (render dir outside the trust list). Re-run with `MISE_TRUSTED_CONFIG_PATHS` set to the render root; not a defect.

Blocked: none. Tests added: none. Renders were under /Users/hermes/claude-workspace/qe-render-tmp and are removed; worktree status clean apart from this file. owasp-reviewer: already passed per the run trace; the lockfile/transitive-zod-3 point is covered by the audit rows.

---

# Re-verification after the SECOND eval fix round (2026-12-01)

## QE verdict: PASS (production mode)        (measured at 089ae7a, tree clean)

I read the checker and attacked it with my own plants in a scratch copy (deleted afterwards).
Nothing else in the tree was touched and no test was added.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing; the 53 names typed `any` are printed | ✓ |
| `--plant` | all 7 kinds caught | 104 checked, 7 failing, 7 caught (typo-case, typo-unimported, typo, zod3-chained, zod3-deprecated, zod3-error, zod3-refine-message) | ✓ |
| Own plants (26, scratch copy) | evaluator-style attack | 13 caught, 13 got through: 6 real gaps, 4 valid-code non-gaps, 3 by design (see below) | accepted limit |
| Real skill content vs the gaps | none present | own multi-line search over both skills and the codex copy: no string format after a chain with parens, no `{ message }` on a zod call, no `.passthrough/.flatten/.format/.merge(`, no `ZodTypeAny`; `{ message }` hits are Effect error classes only | ✓ |
| `check-docs.py` | ok | ok, version 2.76.0 in sync | ✓ |
| `check-docs-drift.test.py` | pass | 12 passed, 0 failed | ✓ |
| CI step `db=none` (ci.yml) | correct | read: renders with `--data db=none`, trusts mise, lint, typecheck, coverage at thresholds read from quality-node.yml, audit at its level, build, starts on 3998, requires /health 200 and OpenAPI 3.x. Consistent with the db=postgres step. CI run 46542913176 (089ae7a): job `generated-gates (hono-react)` completed success, with that step success; the run as a whole was still in_progress when read | ✓ |

Own plants. Caught: `useStae` (camel typo), `useEffet` (imported), `OpenAPIHonoo`, `QueryClinet`,
`useQueryClinet`, `React.useEfect`, `HTTPExeption` with another import, `Efect.succeed`,
`z.string().min(1).email()`, split `.string().min(3).uuid()`, `.url().optional()`,
`.trim().datetime()`, `.refine(...).ip()` (tsc), and the chained form inside a fragment.

Got through, and what each means:
1. `defineConfg(` (typo of an ambiguous or lower-case library name) typed `any`. Listed in the
   "typed any" output but not failed. Gap of the lower-case rule, as recorded.
2. `new Hnoo()` (short PascalCase, similarity under the 0.85 cutoff). Gap of the cutoff.
3. `z.string().regex(/a(b)/).email()`: the chain pattern `[^()]*` cannot cross a call with
   nested parentheses. Real gap in the lint.
4. `z.string().min(1, { message })`: `message:` is only linted inside `.refine`/`.superRefine`.
5. `.passthrough()`, `.merge(lowerCaseVar)`, `.flatten()`: deprecated in zod 4 but compile; not
   in the lint (already advisory note 1 of the previous pass for related forms).
6. `zerr.errors` on an untyped variable: the `.errors` lint only knows a few variable names.
7. `dbb.select()` (typo of a lower-case project name): typed `any` by design.
Not gaps (valid or by design): `React.FC` unimported (valid, gets the React import),
`z.ZodTypeAny` (listed here in error: zod 4.6.7's `compat.d.ts:38` marks it deprecated — corrected after the third eval, and now linted), a typo inside a ```ts fragment (fragments are skipped
by design; the zod lint still covers them).

Judgement. None of the 7 leftover gaps leaves an AC unmet. AC-2.1 and AC-2.2 are statements
about the skill content, and the content is clean by my own search that does not use the
checker's patterns. The remaining holes are limits of an automated guard against future
regressions. plan.md item 7 records the lower-case-names limit, fragments by design, and the
`.d.ts` vocabulary for PascalCase only; gaps 2, 3, 4 and 6 are NOT written there, and 5 only
in the migration note. They are accepted limits, not defects, but item 7 should name them (or
the lint should be widened: allow one level of nested parens in the chain, lint `{ message` on
any zod call, add `.passthrough/.flatten/.format`, a `\w*[eE]rr\w*\.errors` pattern).

Defects: none.

Advisory notes (non-blocking, no owner assigned):
1. plan.md item 7: name the gaps 2, 3, 4, 6 above as accepted limits, or widen the lint.
2. Previous notes 1 and 2 (residual `message:`/`ZodIssueCode` in skills, mutation baseline) were
   not re-examined here; the ZodIssueCode and `z.ZodSchema` forms are now linted and absent.
3. CI run 46542913176 had not finished at read time; the hono-react job is green with the new step.

Environment faults: none. Blocked: none. Scratch plants copy under /tmp removed; worktree clean
apart from this file. owasp-reviewer: not needed for this round (script and CI step only).

DECISIONS
- Verdict PASS at 089ae7a: all 9 evaluator escapes are fixed (confirmed by own plants) and the new CI step is right and green.
- The 7 leftover plant gaps are accepted limits, not AC failures; recommended plan.md item 7 wording or lint widening, owner: caller.
- CI run as a whole not awaited; only the hono-react job read.


---
## Round 4 (2026-12-01): narrow re-QE of f41ce8d, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at f41ce8d)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing | ✓ |
| `--plant` | 11/11 caught | 11/11 caught, exit 0 | ✓ |
| `check-docs.py` (wellforge venv) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Own attacks, false positives (legit code) | none | 1 realistic, 3 contrived (below) | ✗ |
| Own attacks, escapes vs plan item 7 | every escape listed | 6 escapes NOT listed (below) | ✗ |
| Plan item 7 text vs behaviour | match | 1 overclaim ("every string format") | ✗ |

Method: ZOD3 regex and `lint_text` exec'd from the script into a scratch harness (about 70 probes,
scratch deleted). Correct, by design: `z.object({ message: z.string() })`, rhf `formState.errors`,
URL/`//` inside a string, `z.coerce.string().min()`, `.refine(fn, { error })`, `z.email()` (no hit).
Block-comment and full-line `//` comments inside a chain are handled.

False positives:
1. Realistic: `.refine(...)` followed, in a semicolon-free file (this repo's style), by any
   `{ message:` within 700 chars with no `;` between. `const A = z.string().refine(v => v.length > 1)`
   then `notifications.show({ message: 'Saved' })` is flagged as a zod 3 idiom. Cause: the pattern is
   `\.(?:refine|superRefine)\s*\([^;]{0,700}?\{\s*message\s*:`, bounded by `;`, not by the call's closing paren.
   Mantine `notifications.show({ message })` is taught in react-ts-vite, so a future example hits this.
2. `\w*[eE]rr(?:or)?\w*\.errors` matches any name containing "err": `terrain.errors`, `referrer.errors`,
   `interrupt.errors`, `errors.errors`. Contrived.
3. `\b(?:z|zod)\s*\.` also matches after a dot: `foo.z.string({ message })`. Contrived.
4. `z.string().min(1)` newline `.time(...)` (an unrelated call on the next statement) matches. Contrived.

Escapes NOT listed in plan item 7 (the listed ones were confirmed as escapes: variable-held schema,
non-error-named `.errors`, other alias, deeper-than-one nesting, `.merge(lower)`):
1. A trailing comment on a chain line: `z.string() // trim` newline `.email()` is missed (only full-line comments are blanked).
2. Unbalanced parentheses inside a string or regex argument: `z.string().regex(/\(/).email()`,
   `.describe('see (x').email()`. Not the same as "deeper nesting".
3. `/*` inside a string (a glob) opens a "block comment" that runs to the next `*/`, blanking real code in between:
   `'src/*'` newline `z.string().email()` newline `'lib/*/x'` is missed. Vite/tailwind/vitest globs make this plausible.
4. The message param on a non-first argument: `.min(1, { message })`, `z.enum([...], { message })`.
   Item 7 says only `z.<type>({ message })`.
5. `.refine(v => { const n = ...; ... }, { message })`: a `;` in the callback body (or more than 700 chars) ends the match.
6. `.merge(Base)` with a PascalCase name not ending in `Schema`; `.format()`; `.xid()`/`.ksuid()` string formats.

Plan item 7 overclaim: "knows every string format zod 4 moved to the top level". `xid` and `ksuid` (and `cidrv4/6`) are not matched.

Defects (none is an AC failure: the skills contain none of these forms; AC-2.1 and AC-2.2 stay met):
1. False positive 1 above, root cause: the `;` bound. Fix: bound the match by balanced parens (reuse ARGS), or
   widen to `[^;]` only after the callback closes.
2. Item 7 is incomplete: add escapes 1-6 as accepted limits (or lint them) and reword "every string format".
   Cheapest fix for escape 3: blank `/* ... */` only when `/*` is not inside a quote.
Environment faults: none. Blocked: none.
Worktree note: `scripts/tests/subdir-isolation.test.sh` shows an uncommitted +11-line change that I did not make; it predates this pass and is out of scope. I did not touch or commit anything.
owasp-reviewer: not needed.
