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

## Round 5 (2026-12-01): narrow re-QE of 0feafd6, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at 0feafd6)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 13/13 caught, 0 clean flagged | 13/13 caught, 9/9 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (`wellforge-plugin/scripts/`, wellforge venv) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Round 4 false positives re-run | none | all 4 gone (refine then `{ message }` in the next statement, `terrain.errors`, `foo.z.`, `errors.errors`) | ✓ |
| Round 4 escapes re-run | fixed or listed | 6/6 fixed (trailing comment, unbalanced paren in a string, `'src/*'`, `min`/`enum` message, refine statement body, `.merge(Pascal)`/`.format()`/`xid`/`ksuid`); the regex-literal paren is now listed | ✓ |
| New realistic false positives (about 60 probes: Hono, Effect, Mantine, TanStack, rhf, drizzle) | none | none | ✓ |
| New escapes outside plan item 7 | none | 3 (below) | ✗ |
| Plan item 7 text vs behaviour | match | 2 mismatches (below) | ✗ |

Method: ZOD3 and `lint_text` exec'd from the script into a scratch harness (about 130 probes), scratch deleted. Note: check-docs.py lives at `wellforge-plugin/scripts/check-docs.py`, not `scripts/`.
Not flagged, correct: Hono `zValidator` hook `c.json({ message })`, `HTTPException(404, { message })`, `.superRefine` with `ctx.addIssue({ message })` in the callback, `.refine` followed by `notifications.show({ message })` or `c.json({ message })` (also with `/\(/` or a template in the callback: the unbalanced case fails safe), Effect `mapError`/`Data.TaggedError<{ message }>`, rhf `register(..., { min: { value, message } })`/`setError`/`zodResolver`, Mantine `form.errors`/`validate`, TanStack `validateSearch`, drizzle columns, `.pipe(z.coerce.date())`, `z.email().min(3, { error })`.

Escapes NOT listed in item 7 (each reproduced, none is in the skills today):
1. `.regex(/…{n}…/, { message: '…' })` is missed: the check pattern's first-argument class `[^(){},]*` stops at the regex's `{`. `z.string().regex(/^[A-Z]{2}\d{4}$/, { message: 'Invalid code' })` is not flagged; the same without braces, or with parentheses, is. This is the most likely one: `validation-errors.md:663` teaches exactly `.regex(/^\+?[1-9]\d{1,14}$/, { error: … })`, so a regression of that line to `{ message }` passes the lint. Item 7's regex limit names only an unbalanced paren and `//`.
2. `.refine(fn, { path: ['confirm'], message: '…' })`: `message` must be the first key. `{ path, message }` is the usual cross-field-refine shape, so this is realistic. The same for `.min(1, { abort: true, message })`.
3. Shorthand and quoted key: `.refine(f, { message })`, `.min(1, { message })`, `{ 'message': … }`. Item 7 writes the flagged form as `{ message }` but only `message:` matches.
Lower likelihood, same class (not listed): `z.coerce.string().email()` (the chain must start at `z.string`); `z.enum(Object.values(X), { message })` (a call in the values); `` `${z.string().email()}` `` (template expression blanked); a regex literal holding a quote or a backtick (`/'/.test(s) && z.string().email()`, or `/`/g` which blanks to the next backtick, even across lines): item 7 names only paren and `//`; `z.array(z.string(), { message })`, `z.union([…], { message })` (covered only if read as "an argument the list does not name").
Name-based by design, documented by item 7's wording, not a defect: `err.errors` on an `AggregateError`, `error.errors` on an API error body, `err.format()` on a non-zod value are flagged. Contrived: `_.merge(Base, x)`, `.includes(x, { message })`, `.size(n, { message })`.

Item 7 text vs behaviour (verified word for word: the pattern list, the `z.`/`zod.`/`foo.z.`/`$z.` rule, two parenthesis levels (2 flagged, 3 missed), `e`/`err`/`error` names, thirteen plants, nine clean, formats `xid ksuid ip jwt base64url`, sorted `.d.ts` read):
1. The first bullet still says "126 blocks (81 + 45)". The extractor sees 129 (97 checked + 32 fragments). Stale, not amended.
2. The accepted-limits regex bullet is incomplete (quote/backtick in a regex; see escapes 1 and the lower-likelihood list), and "`{ message }` as an argument the list does not name" does not cover escapes 2 and 3, which are named positions. The "Second fix round" line "plants seven failure kinds" is history and is superseded two paragraphs later; harmless.

Defects (none is an AC failure: AC-2.1 and AC-2.2 stay met, the skills contain none of these forms):
1. Escape 1. Root cause: the first-argument class excludes `{}`, so a regex quantifier ends the match. Fix: allow a regex literal there, or blank regex literals in `lint_text`, or list it in item 7.
2. Escapes 2 and 3. Root cause: `\{\s*message\s*:` anchors on the first key and on a colon. Fix: `\{[^{}]*\bmessage\b\s*[:,}]` in the three `{ message }` patterns, or list them.
3. Item 7: fix the 126 count and the limits wording (or lint the forms above).
Environment faults: none. Blocked: none. owasp-reviewer: not needed. Tests added: none (the planted blocks are in the script's `--plant`; adding the three escapes above as plants would turn them into regression guards once fixed). Nothing committed. The worktree was clean at the start of this pass.

## Round 6 (2026-12-01): narrow re-QE of f4dd37c, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at f4dd37c)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 15/15 caught, 0 clean flagged | 15/15 caught, 13/13 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (`wellforge-plugin/scripts/`, wellforge venv) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Round 5 escapes re-run | fixed or listed | 3/3 named escapes fixed (`.regex(/{n}/, {message})`, `{ path, message }`, shorthand and quoted key); the lower-likelihood ones fixed too (`z.coerce.string()`, `z.enum(Object.values(X), {message})`, `z.array`/`z.union` message, quote or backtick in a regex, `xid`/`ksuid`) | ✓ |
| Round 5 false positives re-run | none | none (refine then `{ message }` in the next statement, `terrain.errors`, `foo.z.`) | ✓ |
| New realistic false positives (about 85 probes: division, `</div>`, `<span>{a}/{b}</span>`, `<Foo />`, generics `Array<Record<..>>`, `<T,>`, URLs, `'/api/'`, template literals, zod 4 `error:` forms, `z.object({ message })` and 15 other schema shapes, Hono/rhf/axios/Effect/drizzle `{ message }`) | none | none that is realistic (two contrived, below) | ✓ |
| New escapes outside plan item 7 | none | 2 (below) | ✗ |
| Plan item 7 text vs behaviour | match | counts match (129 = 97 + 32, 15 plants, 13 clean), pattern list, positions, `z.`/`zod.`/`foo.z.`, template and regex limits verified; one wording gap | ✗ (minor) |

Method: `ZOD3` and `lint_text` exec'd from the script into a scratch harness, about 190 probes, scratch deleted, nothing committed, worktree clean before this append.

Escapes NOT covered by item 7 (each reproduced; the skills contain none of these forms):
1. `z.custom<T>(fn, { message })` is missed: the generic `z.<type>(first, {…})` pattern needs `(` right after the name, so a type argument (`z.custom<File>(…)`, `z.custom<string>(…)`) ends it. Item 7 says "the second argument of a `z.<type>(…)`", which reads as covered; `z.custom<T>` is the generic call zod users write most. Root cause: `\w+\s*\(` has no `(?:<[^()]*>)?` slot. Fix: add it, or list it.
2. A no-value check with the params object as its FIRST argument: `.int({ message })`, `.positive({ message: '…' })`, `.nonnegative`, `.nonempty`, `.finite`, `.safe` are missed. These are the zod 3 shapes (`z.number().int({ message })` is in zod 3's docs). Root cause: the check pattern is `\.name\(FIRST,\s*MSGOBJ`, which needs a comma, yet it lists exactly the names (`int`, `positive`, `finite`, `nonnegative`, `nonempty`) that take no value and so can never have a second argument: those entries are dead. Item 7 covers this only through "a position the list does not name", and its text says "second argument of a listed check", so a reader sees `.int` listed and assumes `.int({ message })` is caught. Fix: add `|\.(?:int|positive|…)\s*\(\s*MSGOBJ` or drop the dead names, and name the form in the limits.

Contrived, not findings: `{ error: 'message' }` or `path: ['message', 'x']` (a string value or a non-last array element equal to the bare word `message`) is flagged, because kept identifier strings plus `[:,}]` read it as a key. A contact-form `path: ['message']` (last element) is correctly not flagged. `z.string().cidrv4()` is not matched; it never existed in zod 3, so not an idiom.

Item 7 vs behaviour: verified word for word. The format list, `.errors`/`.format()`/`.flatten()` names, four `message` positions, `z.object` exclusion (and `strictObject`), two paren levels, template blanking, bare-identifier strings kept, division-after-`)` limit, `.merge(lower)` and variable-held schema limits all behave as written. Mismatch: the "second argument of a listed check" bullet and the "second argument of a `z.<type>(…)`" bullet do not say that a type argument (escape 1) or a params-first call (escape 2) is outside them.

Regex-vs-division heuristic: no realistic false positive found. Misreading `}` + `/` (JSX `{done}/{total}`, `<Foo a={x} />`) or `++ /` as a regex start only blanks text, which cannot create a match; the cost is a possible miss on the same line, within item 7's accepted heuristic limit.

Defects (none is an AC failure: AC-2.1 and AC-2.2 stay met):
1. Escape 1 (`z.custom<T>(fn, { message })`). Fix as above, or list it in item 7.
2. Escape 2 (params-first checks, dead list entries). Fix as above, or list it in item 7 and drop the dead names.
3. Item 7: one sentence naming both forms as accepted limits if they are not linted.
Environment faults: none. Blocked: none. Tests added: none (add both forms as plants once fixed). owasp-reviewer: not needed.

## Round 7 (2026-12-01): narrow re-QE of 0ae28cb, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at 0ae28cb)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 17/17 caught, 0 clean flagged | 17/17 caught, 14/14 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (venv on PATH) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Round 6 escapes re-run (`z.custom<T>(fn, { message })`, `.int/.positive/.nonempty({ message })` params-first) | caught | both caught (also `.finite`, `.nonpositive`, `.safe`, multi-line, chained, quoted key, shorthand) | ✓ |
| Round 6 false positives re-run | none | none | ✓ |
| New probes on the two new patterns (68 plus 27 follow-ups) | no realistic FP, no unlisted escape | 1 realistic FP, 1 realistic escape (below) | ✗ |
| Plan item 7 vs behaviour | match | counts (97 + 32 = 129, 17 plants, 14 clean) and positions match; one wording gap | ✗ (minor) |

Method: `ZOD3` and `lint_text` exec'd from the script into a scratch harness, scratch deleted, nothing committed, only this append written.

Defects (none is an AC failure: AC-2.1 and AC-2.2 stay met, the skills contain none of these forms):
1. Realistic false positive: Effect Schema filters take an annotations object with a `message` key, and the new params-first pattern flags them. `Schema.Number.pipe(Schema.int({ message: () => 'whole' }), Schema.positive({ message: () => '>0' }))` is flagged, and so are `Schema.finite({ message })` and `Schema.nonNegative`/`.nonempty`-style calls with annotations. The same already happens for `Schema.length(3, { message })`, `Schema.startsWith('a', { message })` and `Schema.includes('a', { message })` through the second-argument pattern (found now, not new in 0ae28cb). The stack ships Effect (the skills use `Schema.nonEmptyString()`), so a skill that documents Effect Schema messages would fail the gate. Root cause: the patterns key on `.name(` without requiring a zod receiver, so any receiver with a listed method name matches. Fix: require the call to sit in a chain that began with `z.`/`zod.` (as the string-format pattern does), or add the Effect forms to the accepted limits, or exempt a `Schema.` receiver.
2. Escape outside item 7: a function type as the type argument, `z.custom<() => void>(fn, { message })`, `z.custom<(a: string) => void>(…)`, is missed, because the `=>` carries a `>` that closes `TARGS` early. Item 7 says "a type argument allowed", which a reader takes to include it. Same for three-deep generics (`z.custom<Record<string, Array<number>>>`). Simple types, unions, literals, template types, `typeof x`, `Promise<Foo>`, `Array<{ a: string }>`, `React.ReactNode` and `Map<string, number>` are caught. Fix: add one sentence to item 7 ("a function-typed or deeply nested type argument ends the match"), or widen `TARGS`.
3. Item 7: the wording gap in 2, plus no mention that the no-value-check pattern also fires on a non-zod receiver (defect 1). Either fix the pattern or list it under accepted limits.

Not findings (checked): `.step(5, { message })` and `z.record/map/discriminatedUnion/intersection/preprocess(a, b, { message })` are missed, but item 7 already lists "a check outside the list, a third argument". `joi`/`yup` `.positive({ message })`, `z.infer<T>(…)`, `z.object<T>(a, { message })` flagged: contrived. Hono `zValidator<Foo>(…)`, `useQuery<T>({…})`, `new Hono<{ Bindings }>()`, `Effect.fail<E>({ message })`, `Effect.tryPromise<A, E>({ … new DbError({ message }) })`, `HTTPException(400, { message })`, `z.custom<T>(isT); reply({ message })` on the next statement: all correctly not flagged.

Environment faults: none. Blocked: none. owasp-reviewer: not needed. Tests added: none (add the Effect Schema form as a clean look-alike, and the function-type argument as a plant, once settled). Nothing committed.

## Round 8 (2026-12-01): narrow re-QE of 327947e, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at 327947e)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 18/18 caught, 0 clean flagged | 18/18 caught, 15/15 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (venv on PATH) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Round 7 probes re-run | fixed or listed | Effect `Schema.int/positive/finite/length/startsWith/includes({ message })` no longer flagged; `z.custom<() => void>`, `<(a: string) => void>`, `<Record<string, Array<number>>>` caught | ✓ |
| New attacks on 327947e (about 190 probes: `=>` mapping, NOT_EFFECT, TARGS, Hono / Effect / Mantine / TanStack / react-hook-form / drizzle / zod 4 code) | no realistic FP, no unlisted escape | 1 realistic FP (below); 1 item 7 wording gap; no regression from `=>` or `Schema.`/`S.` | ✗ |
| Plan item 7 vs behaviour | match | counts (18 plants, 15 clean, 97 + 32 = 129) and positions match; two wording gaps | ✗ (minor) |

Method: `ZOD3` and `lint_text` exec'd from the script into a scratch harness, the 0ae28cb copy used to date each finding, scratch deleted, nothing committed, only this append written. Worktree clean at the start.

Checked and fine:
- `=>` to `=:`: no existing pattern reads an arrow, and `=:` cannot start a key (`message` followed by `=` is never `[:,}]`). Arrow-heavy realistic code (`.map((m) => ({ message }))`, Hono `onError`, `zValidator` hooks, `Effect.catchAll`/`mapError`, TanStack `onError`, Mantine `notifications.show`, `useQuery` with `queryFn: () => …`) is not flagged. `>=`, `>` in generics and `<T,>` are unaffected.
- NOT_EFFECT: `UserSchema.min(1, { message })`, `userSchema.…`, `mySchema.int({ message })`, `PROPS.…` and `z.object(…).shape.n.min(…)` are still flagged (the lookbehind needs a word boundary), and so is a chain that starts `z.`. Effect `Schema.`/`S.` forms are clean, including `Schema.between/greaterThan/minLength/maxLength/filter(…, { message })`.
- TARGS: realistic generics are not flagged and not missed (`z.custom<File>`, `<Date>`, `<Promise<() => void>>`, `<ReadonlyArray<(a: number) => void>>`, `<(typeof ROLES)[number]>`, `<React.ComponentType<{ a: string }>>`, `<z.infer<typeof X>>`, `<Foo['a']>`, `<new () => Foo>`, `<{ cb: () => void }>`); `zValidator<…>`, `useForm<z.infer<typeof s>>`, `useMutation<A, B, C>`, `new Hono<{ Variables: … }>()` followed by `{ message }` are not flagged. No catastrophic backtracking (unclosed 30-deep generics and 3000-argument input finish in 0.01 s).

Defects (none is an AC failure: AC-2.1 and AC-2.2 stay met, the skills contain none of these forms):
1. Realistic false positive, **missed earlier** (identical at 0ae28cb; not caused by 327947e): a `message` property READ, as the last thing in a zod 4 `error` function, is flagged as the zod 3 `message` key. `z.string().min(1, { error: (iss) => iss.message })`, `z.string({ error: (iss) => iss.message })`, `.int({ error: (i) => i.message })`, `.refine(fn, { error: (iss) => iss.message, path: ['a'] })`, `{ error: ({ message }) => message }` are all flagged, and they are zod 4's own idiom (function-form `error`). `iss.message ?? 'x'`, a template string and `({ message: iss.message })` are not flagged, which shows it is the `[:,}]` terminator after `.message`, not the position. A skill that documents passing zod's message through would fail the gate. Root cause: `MSGOBJ` guards the word with `(?<![\w$])`, which lets `.` through, so `iss.message }` reads as a key. Fix: `(?<![\w$.])`; a key is never preceded by `.`. Add it as a clean look-alike in `--plant`.
2. Item 7 gap, **new in 327947e** (consequence of NOT_EFFECT): the exemption is by receiver NAME, so a zod schema held in a variable called `Schema` or `S` is hidden (`const S = z.string().min(1); S.max(5, { message })`, `S.positive({ message })` are not flagged), and an Effect chain broken onto a new line (`Schema\n  .int({ message })`) is still flagged, because the lookbehind sees whitespace. Item 7 says only "neither check position fires on a `Schema.`/`S.` receiver"; its limits list covers a variable-held schema for string formats only. Single-letter or bare `Schema` zod variables are unusual, so this is a wording gap, not a code defect: add "a zod schema held in a variable named `Schema`/`S`" to the limits, and `Schema` on one line then `.int(` on the next to the same bullet.
3. Item 7 wording, minor: "function types included" overclaims by one case. A function type that contains a parenthesised type (`z.custom<(a: (b: string) => void) => void>`, `z.custom<A | (() => void)>`) is missed, because `(…)` is read one level only. Contrived for `z.custom`; one clause ("a parenthesised type nested inside parentheses") closes it.
4. Cosmetic, not a finding: the failure message prints the mapped text (`>(v =: typeof v === 'string', { message:`), so the `=>` the author wrote shows as `=:`. It could confuse whoever reads the report; printing the original slice by offset would fix it.

Not findings (checked): `Sch.int({ message })` under an alias other than `Schema`/`S`, and yup/joi, are flagged exactly as item 7 says; `z.function<…>(a, b, { message })` and `z.record(a, b, { message })` are a third argument, which item 7 lists; four-deep generics are beyond the stated limit. Item 7's counts, pattern list, positions, the two paren levels, template and regex limits all match behaviour.

Required to turn PASS: fix defect 1 (one character in `MSGOBJ`, plus a clean look-alike in `--plant`, which makes it 16 clean) or list it in item 7; add the two wording clauses in 2 and 3 to item 7. Environment faults: none. Blocked: none. owasp-reviewer: not needed. Tests added: none. Nothing committed.

## Round 9 (2026-12-01): narrow re-QE of 9c2222d, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at 9c2222d)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 18/18 caught, 16/16 clean not flagged, exit 0 | 18/18 caught, 16/16 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (venv on PATH) | consistent | consistent, version 2.76.0 in sync | ✓ |
| Round 8 defect 1 (`iss.message` read flagged) | fixed | fixed: `.message` in `{ error: (iss) => iss.message }` (also `?.`, `e => e.message`, `|| 'x'`, `?? 'x'`, newline before `.message`, two positions) not flagged | ✓ |
| Round 8 defects 2, 3 (item 7 wording) | listed | listed in plan item 7 (receiver by name, `Schema` then `.int(` on a new line, nested parenthesised type); each re-verified against behaviour | ✓ |
| Round 8 defect 4 (`=:` in output) | fixed | fixed: quoted from the original text; offsets verified equal (lint copy length == original) on arrows, multibyte text, unclosed strings, comments; `z.custom<() => void>(…, { message:` prints as written | ✓ |
| Regression probes (about 95: spread, quoted/shorthand keys, Hono/Effect/notifications/TanStack look-alikes, the 16 clean forms, Round 7/8 plants) | no realistic FP, no unlisted escape | 1 realistic FP (below); no regression from the `.` lookbehind | ✗ |
| Plan item 7 vs behaviour | match | counts (18 plants, 16 clean, 97 + 32 = 129) and all listed limits match | ✓ |

Method: `ZOD3` and `lint_text` exec'd from the script into a scratch harness (and the 327947e copy, to date the finding); scratch deleted; nothing committed; only this append written. `git status` clean apart from it.

Does the `.` in the lookbehind hide a real zod 3 form? No. Spread (`{ ...base, message: 'x' }`, `{ path: ['a'], ...rest, message }`), shorthand, quoted `'message'`/`"message"`, `{ abort, message }`, a key after a property read (`{ x: a.b.message, message: 'x' }`), `{ message: a.message }`, `.refine(fn, { path, message })`, and `[k]: 1, message` are all still caught. A key is never preceded by `.`, so no real form is hidden.

Defects (not an AC failure: AC-2.1 and AC-2.2 stay met, the skills contain none of these forms):
1. Realistic false positive, **missed earlier** (identical at 327947e; not caused by 9c2222d): a variable that happens to be named `message`, used as a VALUE, is read as the zod 3 key by the shorthand branch (`message` then `}` or `,`). Flagged: `z.string().min(1, { error: message })`, `z.string({ error: message })`, `.refine(fn, { error: message })`, `z.enum([…], { error: message })`, `{ error: message, abort: true }`, `{ error: msg ?? message }`, `{ error: cond ? 'a' : message }`, `{ error: () => message }`, `.int({ error: message })`. This is the natural zod 4 helper, `const req = (message: string) => z.string().min(1, { error: message })`, which a skill showing localised or shared messages could contain; it is the same class as Round 8 defect 1 (a read of `message` taken for a key). Not flagged: `{ error: t(message) }`, `{ error: message.trim() }`, `{ error: [message] }`, a template. Root cause: `MSGOBJ` does not require the word to be in key position, only not preceded by a word char, `$` or `.`. Fix: require `[{,]` (plus whitespace and an optional `...` spread excluded) directly before the key, e.g. consume `[{,]\s*` in the pattern in place of the lookbehind; add `{ error: message }` as a 17th clean look-alike.
2. Minor, **missed earlier**, only list or ignore: a destructured parameter `{ error: ({ message }) => message }` is flagged (the nested `{ message }` reads as shorthand). zod 4's raw issue carries no `message`, so this is not realistic; item 7 says "property read, not a key" and does not cover it. A clause in item 7 is enough.

Not findings: `iss . message` with spaces around the dot is flagged (contrived formatting); `{ ...{ message: 'x' } }` and `['message']: 'x'` computed key are missed (contrived, nested deeper than the limit); `{ error: (iss) => ({ message: … }) }` is correctly not flagged (valid zod 4, return value of the function).

Required to turn PASS: fix defect 1 (and add the look-alike) or list "a variable named `message` used as a value" in item 7, which would make a real zod 4 form a known false positive, so fixing is the better option. Environment faults: none. Blocked: none. owasp-reviewer: not needed. Tests added: none. Nothing committed.

## Round 10 (2026-12-01): narrow re-QE of f1d6d4b, scripts/check-skill-examples.py only

## QE verdict: FAIL   (measured at f1d6d4b)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 18/18 caught, 17/17 clean not flagged, exit 0 | 18/18 caught, 17/17 clean not flagged, exit 0 | ✓ |
| `check-docs.py` (venv on PATH) | consistent | consistent, version 2.76.0 in sync, exit 0 | ✓ |
| Round 9 defect 1 (`{ error: message }` flagged) | fixed | fixed: `{ error: message }`, `{ error: cond ? a : message }`, `{ error: m, abort: true }`, `{ error: x.message, … }`, multiline `error: message,`, `{ error: x, ...message }`, `{ error: x, message2 }` all not flagged; 17th look-alike present | ✓ |
| Round 9 defect 2 (destructured parameter, item 7) | listed and matching | listed, but the wording does not match behaviour (below) | ✗ |
| Regression probes (46 + 5 + 9: spread, shorthand, quoted, double-quoted, multiline, after line and block comment, `{[k]: 1, message}`, `{message:'x'}` without spaces, `{a:1,message:'x'}`, `.refine` with path, Effect/`S.`, notification, `z.object` field, `c.json`, a `{ message }` in a trailing comment) | no miss, no realistic FP | 0 misses, 0 false positives on 46 key-form and look-alike probes | ✓ |
| Plan item 7 vs behaviour | match | one mismatch (below); counts (18, 17, 97 + 32 = 129) and the key-position clause match | ✗ |

Method: `ZOD3` and `lint_text` exec'd from the script into a scratch harness; scratch deleted; nothing committed; only this section appended; `git status` clean apart from it.

Key-position rule: no real zod 3 `{ message }` form is hidden. Caught: `{ message: 'x' }`, `{ ...base, message: 'x' }`, `{ path, ...rest, message }`, shorthand, `'message'` and `"message"`, multiline, `message` after a `//` or `/* */` comment, after `{ abort: true, // c`, `{ [k]: 1, message }`, `{message:'x'}`, `{a:1,message:'x'}`, in `.refine`, `.min`, `.int`, `z.string`, `z.enum`, `z.array`. No false positive on property reads (`iss.message`, `iss?.message`, `x.message`, `${iss.message}`), variables as values, `message2`/`messages` keys, `z.object({ message })` fields, notifications, `c.json({ message })`, a comment, or `S.positive({ message })`.

Defect (item 7 mismatch; **new since the fix**: the 9c2222d lookbehind flagged this form, the f1d6d4b key-position change stopped flagging it, and the item 7 text was written for the old behaviour):
1. plan.md item 7 says the destructured parameter `{ error: ({ message }) => … }` "is flagged: that `{ message }` is in key position". Observed: it is NOT flagged, in any position (`.min(1, …)`, `.refine(fn, …)`, `z.string({…})`, `.int({…})`, `z.enum([…], {…})`; `({ path, message })` too). The pattern's `(?:[^{}]|\{[^{}]*\})*?` consumes the nested `{ … }` as a unit, so a key inside it is never reached. Direction is harmless (a miss of a form zod 4 does not produce, not a false positive), so this is a wording defect only. Fix in plan.md item 7 (and the matching line in tasks.md T5 if it repeats it): say "is not flagged: the nested `{ message }` is consumed whole, and zod 4's raw issue has no `message` anyway", or move the bullet next to "nested deeper than one brace level".

Required to turn PASS: correct that one item 7 bullet (docs only, no code change). Everything else passes. Environment faults: none. Blocked: none. owasp-reviewer: not needed. Tests added: none. Nothing committed.

## Round 10, closure (2026-12-01)

## QE verdict: PASS   (measured at 33acd42)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-skill-examples.py` | 0 failing | 97 checked, 32 fragments skipped, 0 failing, exit 0 | ✓ |
| `--plant` | 18/18 caught, 17/17 clean not flagged, exit 0 | 35 result lines (18 caught + 17 clean not flagged), exit 0 | ✓ |
| Plan item 7 destructured-parameter bullet vs behaviour | match | new bullet says a nested `{ message }` is not reached and `{ error: ({ message }) => … }` is not flagged; Round 10 probes (5 positions, with and without `path`) confirmed not flagged | ✓ |

The diff f1d6d4b..33acd42 touches only plan.md (that one bullet) and the Round 10 section of this file; tasks.md T5 does not repeat the bullet. The Round 10 defect is closed. Environment faults: none. Blocked: none. Nothing committed by QE.
