---
spec: 20260920
evaluated: 2026-12-01
rubric: default-v4            # gates/configs/eval-rubric.yml (no eval.md overrides)
score: 72
verdict: FAIL
---
# Eval report: TypeScript stack migration — bring the Node presets to current majors

Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4`, resolved at step 1 (the repo
vendors `gates/`). There is no `specs/20260920-ts-stack-migration/eval.md`. Two conditional
dimensions are N/A: `design_fidelity` (no design.md) and `ui_craft` (the diff touches no
tsx/jsx/vue/svelte/astro/html/css/scss file). The five applicable weights sum to 100.

Evaluated at HEAD `9438454` (branch `spec/ts-stack-migration`, working tree clean). This is a
re-score after the fix round.

## Previous verdict and what changed

**Previous verdict: FAIL 53** at `d46f711`. AC-2.1 was unmet, which put `ac_satisfaction` at
2, under its floor. Spec fidelity, test quality and code quality were each 3, and trajectory
was 3.

What changed since then:
- `0f8310c` fixed `validation-errors.md:51-53` and `:660`, which are now `z.email({ error })`
  and `z.uuid({ error })`. It also added the zod 3 lint (`ZOD3`, check-skill-examples.py:108-116)
  over every block, fragments included, matching across lines. A near-miss of a library or
  imported name now fails (:221-227), and TS2552 is no longer resolved to `any` (:208).
  `--plant` now plants 3 blocks, plan.md gained an amendment (item 7), and the migration
  note was corrected (TEMPLATE-MIGRATIONS.md:72-76).
- `65a4aaa` changed `.refine(fn, { message })` ×3 to `{ error }` and `z.ZodIssueCode.custom` to
  `'custom'`, covered both in the lint, and added a 4th plant.
- `9438454` re-synced tasks.md.

I verified each of these myself (below). Every finding from the previous report is resolved
at least in part, and AC-2.1 is now met. The feature still fails, this time on the **total**
(72 < 80). No dimension is under its floor.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | **4** | 4 | 28.0 | **AC-2.1 met**, see note 1. **AC-2.2**: 97 checked, 32 fragments, 0 failing (my run at HEAD); `--plant` catches all 4 (my run); CI job "skill TypeScript examples compile against the preset pins" passed at 3865e60 (run 46540120688). **AC-0.x/1.x**: `generated-gates (hono-react)` green at 3865e60 (same run). QE re-rendered db=postgres and db=none at 3865e60 (qe-report.md:58-75). My own render at d46f711 still applies, because no hono-react backend or frontend source has changed since (`git diff 4a0eb7e 9438454 --stat`: only workflow templates and copier.yml). **AC-0.3**: carried from pilot run 46526682240. **AC-2.3/3.1**: `check-docs.py` consistent, `check-docs-drift.test.py` 12/12 (my run). AC-3.2 is the closing step and is not counted. **Why not 5**, see note 2 |
| Spec fidelity / no drift | 20 | **4** | 3 | 16.0 | The checker's context resolution is now documented. plan.md:81-94 ("Amended in implementation") matches the script's behaviour, which closes last round's undocumented drift. The planned "grep for the zod 3 idioms" (plan.md test-strategy row AC-2.1) now exists as the `ZOD3` lint, wired into CI (ci.yml:1072-1073) and check-all.sh:220. The migration note's overclaim is gone (TEMPLATE-MIGRATIONS.md:73-76). TS 6 instead of 7 is still the documented, allowed lag (spec.md Constraints; plan.md:25,36-39). 65a4aaa goes beyond AC-2.1's wording, but it is US-2's intent and matches what the migration note tells users to search for, so it is not scope creep. **Why not 5**, see note 3 |
| Test quality | 20 | **3** | 3 | 12.0 | No `mutation.json` in the spec dir, so this score has no mutation evidence behind it. Gains over last round: 4 plants covering three kinds (removed API via tsc, deprecated idiom ×2 via the lint, typo), every plant required (check-skill-examples.py:121-132, 256-263); the lint also covers fragments. CI regression catchers for AC-0.x/1.x are unchanged and real. **My own plants**, see note 4: 20 planted blocks, 11 caught and 9 not, including an AC-2.1-named form. The rubric note puts a regression the tests would not catch on AC-named behaviour at 3 or below |
| Code quality & conventions | 15 | **4** | 3 | 12.0 | The skill fixes are idiomatic zod 4 (`z.email({ error })`, `z.uuid({ error })`, `code: 'custom'`, `{ error }` on refine/regex/custom; validation-errors.md:51-53, 659-664, 682). The docstring no longer claims a plain "strict" (:25-26), and the TS2552 hole is closed (:208). Template code is unchanged since last round's clean read. **Minor nits** that keep it from 5: (a) the case-only exclusion (:224-225) also exempts a case-variant of an **imported** name. `usestate(0)` with `useState` imported becomes `declare const usestate: any` and passes, which contradicts the docstring's "a typo of one in scope … is a failure" (:27-28). (b) "Library" means the hard-coded `LIBRARY` list (:187-203). A library name off the list that a snippet forgot to import is typed `any` with nothing printed: `HTTPExeption`, `serv`, and in the real blocks `defineConfig` and `react`. (c) Pins are still hard-coded (:84-86) and there is no lockfile |
| Trajectory | 10 | **2** | 2 | 4.0 | Only one run trace exists: `.forge/runs/2026-11-30T23-27-51Z-implement-20260920-ts-stack-migration.json` (v3). `started == finished`, so it was written after the fact, and it lists only quality-engineer PASS and owasp-reviewer PASS, with no implementing agents. The fix round has no trace. Git shows template v0.19.0, plugin 2.76.0 and template v1.0.0 **released before** QE and the security review ran, on a production-rigor, security-sensitive feature. QE re-ran after the fix round at 3865e60 (qe-report.md:50-104, PASS). `65a4aaa` came **after** that QE run, and neither it nor 9438454 is pushed (no remote branch contains them), so they have no CI run. Only the author verified them, and I re-verified them (green). **Why 2, not 1 or 3**, see note 5 |
| Design fidelity (UI) | — | N/A | — | — | no design.md |
| UI craft | — | N/A | — | — | no UI-file diff |
| **Total** | 100 | | | **72/100** | |

**Verdict: FAIL.** The total is 72, below the pass_score of 80. Every applicable dimension is at
or above its floor. The result does not depend on the borderline calls: scoring test quality
4 and trajectory 3 still gives 78.

**Notes to the table**

1. **AC-2.1 evidence.** I scanned both skill trees (`wellforge-plugin/skills`,
   `wellforge-codex-plugin/skills`) with a multi-line scan for any `.email/.uuid/.url/.datetime/
   .ip/.ipv4/.cuid/.ulid/.nanoid/.base64/.jwt/.cidr(` not called directly on `z`/`z.iso`. The
   only hit was `z\n  .email(` at validation-errors.md:52, which is `z.email`. A grep for
   `error.errors`/`err.errors`, `required_error`, `invalid_type_error`, `errorMap`,
   `nativeEnum`, `ZodIssueCode`, `.merge(`, `.superRefine`, `.flatten()` and `.format()` found
   0 hits outside react-hook-form's `formState.errors`. The two trees are identical (`diff -r`).
2. **AC satisfaction, why not 5.** Two ACs have thin evidence. (a) For AC-2.1 the content is
   clean, but the lint that protects it misses `z.string().trim().uuid({ message })`, which is
   `.uuid()` as a string method, the form the AC names (note 4). (b) For AC-0.1 and AC-1.3
   with `db=none`, the only evidence is QE's one-off render. CI renders `db=postgres` only.
3. **Spec fidelity, why not 5.** (a) The plan amendment says a near-miss of a library or
   imported name "fails". It does not mention the case-only exception (check-skill-examples.py:225),
   and it does not say that "library" means a fixed list. Both change what the check proves.
   (b) 65a4aaa says it removed "the last deprecated zod params", but `z.ZodSchema<T>`
   (validation-errors.md:523, both trees, a fragment) is deprecated in zod 4.6.7 (`compat.d.ts:40`,
   "Use `z.ZodType`"). This is outside AC-2.1's wording but inside US-2's intent.
4. **My own plants.** A scratch copy of the script (symlinked to the real skills and templates,
   then deleted) with 20 planted blocks.
   - Caught (11): `z.string().url()`, `z.string().datetime({ offset })`, a fragment-fenced
     `z.string().uuid()`, `result.error.errors`, `parsed.error?.errors` (tsc), `z.ZodIssueCode`
     in superRefine, `useMemmo` (not imported), `Efect` (not imported), `HTTPExeption` with
     `HTTPException` imported, a project-name typo (`userServce`), and `zValidaor`.
   - **Not caught (9):**
     - **`z.string().min(1).email()` and `z.string().trim().uuid({ message })`.** `ZOD3`
       requires the format method to follow `.string()` directly (:109). This chain is the
       most common zod 3 shape in real code, and `.uuid()` is the form AC-2.1 names.
     - **`HTTPExeption` with nothing imported.** This is the exact case the previous report
       named. It is not in `LIBRARY`, so it becomes `any` and passes.
     - **`usestate` with or without `useState` imported.** The case-only exclusion applies.
     - `serv` (not imported).
     - `S.uuid()` on a schema variable.
     - `.min(2, { message })` and `e.flatten()`: deprecated, outside AC-2.1. The migration
       note itself tells users to search for `message:` params.
5. **Trajectory, why 2.** I gave 3 last round on the same facts. That was generous: an
   after-the-fact trace is not evidence of order, and releasing before verification is a
   wrong order. It is not 1 because the release-before-QE order is what the approved
   tasks.md prescribes (T7 depends on T1–T6, and AC-0.3 needs a release), and no verification
   was skipped: QE ran twice and security once. The eval → fix → QE → re-eval loop of the fix
   round is the right shape.

## Evidence I ran (HEAD 9438454, 2026-12-01)

- `python3 scripts/check-skill-examples.py`: 97 checked, 32 fragments skipped, 0 failing.
- `python3 scripts/check-skill-examples.py --plant`: 101 checked, 4 failing, all caught:
  - typo: TS2552 `useEfect`;
  - zod3-deprecated: lint, split across lines;
  - zod3-error: TS2339 `errors`;
  - zod3-refine-message: lint.
- Probe with my own plants: see note 4.
- Real blocks run with `--keep`: 44 blocks get `declare const X: any` stubs. Nearly all are
  project names (`users` ×14, `db` ×10, `User` ×8, `DatabaseError` ×8, `app` ×7). Two are
  unlisted library names (`defineConfig`, `react`) whose API is therefore unchecked. Scratch
  dirs removed.
- zod 4.6.7 `compat.d.ts:40-41`: `ZodSchema` is `@deprecated Use z.ZodType`.
- `.venv/bin/python wellforge-plugin/scripts/check-docs.py`: consistent. Drift test: 12 passed.
- `gh run view 46540120688` (3865e60): `generated-gates (hono-react)`, `scaffold hono-react`
  and "skill TypeScript examples compile…" all succeeded. No CI run exists for 65a4aaa or
  9438454 (not pushed).

## Findings

- **The ZOD3 lint misses chained calls (test quality, AC-2.1 evidence).** Allow any number
  of intermediate calls between `z.string()` and the format method, for example
  `z\s*\.\s*string\s*\(\s*\)(?:\s*\.\s*\w+\s*\([^()]*(?:\([^()]*\)[^()]*)*\))*\s*\.\s*(email|uuid|…)\s*\(`.
  Add a planted `z.string().min(1).email()` so the gap cannot come back.
- **The typo check has two holes (test and code quality).**
  - Limit the case-only exemption to names that are neither imported in the block nor in
    `LIBRARY`. That keeps `queryClient` for `QueryClient` and fails `usestate`.
  - For missing names that are neither a project import nor in `LIBRARY`, either fail or
    print them with a count, the way the fragment count is printed. Then `HTTPExeption`,
    `serv`, `defineConfig` and `react` are visible.
  - Plant one of each.
- **The plan amendment is imprecise (spec fidelity).** State the case-only exception and that
  "library" means the `LIBRARY` list. Also change `z.ZodSchema<T>` to `z.ZodType<T>` at
  validation-errors.md:523 and add `ZodSchema`/`ZodTypeAny` to the lint.
- **`db=none` has no persistent test (AC evidence).** Add `db=none` to the CI audit and
  start-up steps, as a matrix entry or a second render.
- **Trajectory.**
  - Push the branch so CI runs on 65a4aaa and later.
  - Record the fix round in a run trace written while it runs, not reconstructed.
  - For the next security-sensitive release, run QE and owasp-reviewer before tagging.

## Recommended next step

FAIL, on the total only. Every dimension meets its floor.

1. Route back through `/wellforge:implement` for **T5**: the chained-form lint, the narrower
   case-only exemption, and failing or reporting unlisted `any` names, each with a plant.
2. Rework **T4** for the `z.ZodSchema` alias, and **T3** for the `db=none` CI coverage.
3. Amend plan.md item 7 to match.

These raise test quality to 4 and AC satisfaction to 5 (35 + 16 + 16 + 12 + 4 = 83), which
clears 80. Then push, let CI run on the new HEAD, re-run QE, and re-evaluate before
`/wellforge:done`.
