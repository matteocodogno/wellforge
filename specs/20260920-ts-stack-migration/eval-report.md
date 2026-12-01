---
spec: 20260920
evaluated: 2026-12-01
rubric: default-v4            # gates/configs/eval-rubric.yml (no eval.md overrides)
score: 79
verdict: FAIL
---
# Eval report: TypeScript stack migration — bring the Node presets to current majors

**History:**
- Round 1: FAIL 53 at `d46f711`. AC-2.1 was unmet.
- Round 2: FAIL 72 at `9438454`, on the total. Every dimension met its floor.
- Round 3 (this report): FAIL 79 at `dca2618`, on the total, one point short. Every
  dimension meets its floor.

**Rubric:** `gates/configs/eval-rubric.yml`, `version: default-v4`. It resolved at step 1
because the repo vendors `gates/`. There is no `eval.md`.

**N/A dimensions:**
- `design_fidelity`: there is no design.md.
- `ui_craft`: the diff touches no tsx/jsx/vue/svelte/astro/html/css/scss file.

The five applicable weights sum to 100.

**Scope:** HEAD `dca2618`, which is on `origin/main`. The local branch is
`spec/ts-stack-migration`. The tree was clean before this report. There is no
`decisions.md` and no `mutation.json` in the spec directory.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | **5** | 4 | 35.0 | Every AC is met, with both a passing test and observable behaviour. See note 1. |
| Spec fidelity / no drift | 20 | **4** | 3 | 16.0 | plan.md item 7 (:87-115) now describes the checker as built, its fix rounds included, and records accepted limits. TS 6 instead of 7 is the documented, allowed lag (spec Constraints, plan.md:25,36-39). The db=none CI step is in scope (AC-0.1, AC-1.3). **Why not 5:** see note 2. The accepted-limits list is incomplete, and two claims overstate the guard. |
| Test quality | 20 | **3** | 3 | 12.0 | There is no `mutation.json`, so this score rests on reading the tests and on my own plants, not on mutation evidence. **Strong parts:** CI renders both db variants and runs lint, typecheck, coverage at the thresholds, audit and a real start-up (ci.yml:680-746). The drift test has negative cases (12/12). `--plant` covers 7 kinds. **The weakness:** the AC-2.1 guard still lets through `.uuid()` used as a string method, the form AC-2.1 names, in four shapes. None of them is recorded as an accepted limit (note 3). The rubric's rule is "an escape on behaviour an AC names, not in the accepted list, scores 3 or below". Round 2 applied the same rule. It also counted `S.uuid()`, which is still neither caught nor recorded. Separately, none of dca2618's three new lint patterns has a plant. |
| Code quality & conventions | 15 | **4** | 3 | 12.0 | **Content:** the skill examples use zod 4 idioms (`z.email/uuid/url({ error })`, `z.iso.datetime()`, `z.ZodType<T>` at validation-errors.md:523, `code: 'custom'`). The Biome config uses `rules.preset`, which is current. I checked this against Biome 2.6.9's `configuration_schema.json`: `recommended` is marked deprecated there. I found no hallucinated APIs. **Nits:** see note 4. |
| Trajectory | 10 | **2** | 2 | 4.0 | **Run trace:** there is one, `.forge/runs/2026-11-30T23-27-51Z-implement-…json` (v3). Its `started == finished`, so it was written after the fact. It records only quality-engineer PASS and owasp-reviewer PASS. **Release order:** releases came before QE and the security review on a security-sensitive feature. PLAN.md:999-1003 records this honestly. **Fix rounds:** they follow eval → fix → QE → re-eval in git and qe-report.md, with QE at 3865e60 and 089ae7a. They have no trace. `dca2618` changed the checker after the last QE. CI verified that change (run 46543692096: `generated-gates (hono-react)` and `skill-examples` both green); QE did not. Same reasoning as round 2. |
| Design fidelity (UI) | — | N/A | — | — | no design.md |
| UI craft | — | N/A | — | — | no UI-file diff |
| **Total** | 100 | | | **79/100** | |

**Verdict: FAIL.** The total is 79, below the pass_score of 80. Every applicable dimension is at
or above its floor.

**Sensitivity:** test quality 4 would give 83, and trajectory 3 would give 80. Both are one
anchor away. The fix in the Findings section is small. It raises test quality on evidence,
not by argument.

## Notes to the table

1. **AC evidence, all gathered at `dca2618`.**
   - **AC-0.1, AC-1.1, AC-1.3, AC-1.4:** CI run 46543692096 is green on these steps of
     `generated-gates (hono-react)`:
     - install/lint/test/build;
     - typecheck;
     - coverage at the gate thresholds;
     - "the built backend starts";
     - the new "db=none backend tests, audits and starts" step (ci.yml:696-721);
     - the dependency audit (ci.yml:727-746).

     The frontend does not depend on the `db` answer. No file under `frontend/` references
     it, so the db=postgres frontend audit covers db=none as well. QE also rendered both
     variants by hand at 089ae7a.
   - **AC-0.2:** the audit step exists for hono-react, and the old gap comment is gone.
   - **AC-0.3:** pilot run 46526682240 on v0.19.0 is green with the audit. This is carried
     from QE.
   - **AC-1.2:** CI runs `biome check` and it exits 0. The migrated config has no deprecated
     key (checked against the schema).
   - **AC-2.1:** I ran my own scan over both skills, separate from the checker. Every
     string-format call is `z.*` or `z.iso.*`. I found no `error.errors`, no `.date/.time/
     .duration/.jwt` format calls, no `ZodTypeAny`, no `z.string(<args>)`, and no comment
     inside a chain. The codex copy is identical (`diff -rq`).
   - **AC-2.2:** see "Evidence I ran". I also compiled the 29 parseable fragments to see
     what they hide. They fail only on the reasons the plan documents: Effect over `any`
     services, placeholder bodies, several files in one block. I found no zod 3 or
     zod-openapi 0.x API among them.
   - **AC-2.3, AC-3.1:** `check-docs.py` reports consistent, and the drift test passes 12/12,
     including "a skill pin that differs from the preset's fails" and "the 'a major behind'
     note coming back fails".
   - **AC-3.2** is the closing step (`/wellforge:done`) and is not counted, as in the earlier
     rounds.
2. **Spec fidelity, why not 5.**
   - (a) Plan item 7 lists its accepted limits as "recorded rather than chased"
     (plan.md:109-115). The list leaves out several measured gaps:
     - the lint only matches `z.string()` with empty parentheses and no comment in the
       chain;
     - a string format on any other receiver (a variable, an aliased `z`) is not linted;
     - the format list (check-skill-examples.py:111) omits zod 3's `.date()`, `.time()`,
       `.duration()`, `.jwt()` and `.base64url()`, which zod 4.6.7 deprecates but still
       compiles;
     - `ZodTypeAny` and an imported `ZodSchema` are not linted, and neither is `.format()`.
   - (b) qe-report.md:135-136 calls `z.ZodTypeAny` "still current in zod 4". That is wrong:
     zod 4.6.7 `v4/classic/compat.d.ts:38` reads `@deprecated Use z.ZodType (without
     generics) instead`. The plan does not repeat the claim.
   - (c) The plan says the lint "fails on zod 3 idioms in every block" (plan.md:95). Given
     (a), it fails on a listed subset.
3. **My plants.** I ran 35 planted blocks in a scratch copy of the script (ROOT pointed at
   this worktree, deleted afterwards).
   - **Caught, 18:**
     - dca2618's three additions: `.regex(/a(b)/).email()`, `zerr.errors` on an `any`,
       `.passthrough()`;
     - a multi-line chain with nested parentheses;
     - a chain inside a fragment;
     - `.merge(AddrSchema)` and `z.nativeEnum`;
     - removed APIs: `.ip()`, `.deepPartial()`, single-argument `z.record`,
       `res.error?.errors`, `z.coerce.string().email()`;
     - `useQeury`;
     - correctly not flagged: `formState.errors` (no false positive) and `ctx.addIssue({
       code, message })` (valid zod 4).
   - **Escapes on AC-2.1's named forms, none recorded:**
     - `z.string({ message: 'Required' }).uuid()`, because the pattern requires empty
       `string()` parentheses;
     - `z\n  .string()\n  // RFC 4122\n  .uuid()`, because a comment breaks the chain;
     - `import { z as zod }` … `zod.string().uuid()`;
     - `const S = z.string(); S.uuid()`, already listed in round 2;
     - `catch (e: any) { return e.errors }`, because a single-letter `e` does not match
       `\w*[eE]rr\w*`.
   - **Other escapes, outside the AC wording but inside US-2's intent, none recorded:**
     - `.date()`, `.time()`, `.duration()`, `.jwt()`, `.ipv4()` on `z.string()`;
     - `z.ZodTypeAny`;
     - an imported `ZodSchema`;
     - `e.format()`.
   - **Escapes that are recorded limits:** a two-level nested regex, `.min(1, { message })`,
     and the typos `Hnoo`, `eqq`, `zz`.
4. **Code quality nits.**
   - The docstring says `--plant` "adds four deliberately broken blocks"
     (check-skill-examples.py:32-35). It adds seven (:124-140).
   - The `.d.ts` vocabulary stops silently at 400 files per dependency (:231). The scan uses
     `glob` order, which depends on the filesystem. `@mantine/core` has 652 files and
     `drizzle-orm` 448, so typo detection for their PascalCase names can differ between
     macOS and CI.
   - Several pins are still hard-coded (:84-86).
   - The `ZOD3` alternation (:108-118) is getting hard to review without per-pattern
     plants.

## Evidence I ran (HEAD dca2618, 2026-12-01)

- `PATH=$PWD/.venv/bin:$PATH python3 scripts/check-skill-examples.py`: 97 checked,
  32 fragments skipped, 0 failing. 53 project names are typed `any`, and the run lists them.
- The same command with `--plant`: 104 checked, 7 failing, and all 7 kinds caught
  (typo-case, typo-unimported, typo, zod3-chained, zod3-deprecated, zod3-error,
  zod3-refine-message).
- **Environment note:** this worktree's `.venv/bin` has no `python`/`python3`, only `pip`
  shims, so the commands above ran on the system `python3`. That is enough here because the
  checker uses only the standard library. For `check-docs.py`, which needs `yaml`, I used
  the main checkout's venv, read-only: "docs consistent … version 2.76.0 in sync", and the
  drift test passed 12/0.
- **CI:**
  - At dca2618, run 46543692096: `generated-gates (hono-react)` passed every step, db=none
    included. `skill TypeScript examples compile against the preset pins` passed. The run
    as a whole was still in progress, on `rust-axum` jobs.
  - At 089ae7a, run 46542913176: the same jobs passed.
- **Library checks:**
  - zod 4.6.7 `.d.ts`: the deprecations listed in note 2 are present.
  - Biome 2.6.9 schema: `rules.preset` is current and `rules.recommended` is deprecated.
  - `project-setup.md`'s table matches the preset's `package.json.jinja` pins. I spot-checked
    zod, `@hono/zod-openapi`, drizzle, biome, typescript, vite and vitest, and the drift
    rule enforces the full match.

## Findings (must-fix to pass)

1. **Close or record the AC-2.1 escapes (test quality; also spec fidelity).** Either is
   enough.
   - **Widen the lint:**
     - match `z.string(` with arguments: `z\s*\.\s*string\s*\([^()]*(?:\([^()]*\)[^()]*)*\)`;
     - allow `//…` and `/*…*/` comments between chain links;
     - add `date|time|duration|jwt|base64url` to the format list;
     - add `\bZodTypeAny\b` and a bare `\bZodSchema\b`;
     - extend the `.errors` branch to a catch parameter, for example
       `catch\s*\(\s*(\w+)[^)]*\)[^}]*\b\1\.errors\b`.
   - **Or record the class:** state as accepted limits in plan item 7 that a format method
     on any receiver other than a literal `z.string()` chain is not linted (variables,
     aliases, `string(params)`, comments in a chain). Also record `.format()`. The skills
     contain none of these forms (my scan), so recording them is honest.
2. **Plant what dca2618 added (test quality).** Add `--plant` blocks for:
   - the nested-paren chain;
   - `*err*.errors` through the lint path, on an `any`, not through tsc;
   - `.passthrough()`.

   Ideally plant one block per `ZOD3` alternative, so a regex edit that breaks one fails the
   self-test. Then correct the docstring's "four" to seven, or to however many there are.
3. **Correct qe-report.md's "`z.ZodTypeAny` (still current in zod 4)"** (:135-136). It is
   deprecated in 4.6.7.
4. **Nice to have, not required to pass:**
   - Make the `.d.ts` scan deterministic: sort the glob, and drop the cap or print when it
     is hit.
   - Record the fix rounds in a run trace written while they run.

With 1 and 2 done and verified, test quality reaches 4: 35 + 16 + 16 + 12 + 4 = 83.

## Recommended next step

FAIL, on the total only, by one point.
1. Route back through `/wellforge:implement` for **T5**: findings 1 and 2. This is a small,
   script-only change plus a plan amendment.
2. Push, and let CI run `skill-examples` on the new HEAD.
3. QE re-checks the plants. Then re-evaluate before `/wellforge:done`.
