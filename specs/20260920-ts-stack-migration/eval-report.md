---
spec: 20260920
evaluated: 2026-12-01
rubric: default-v4            # gates/configs/eval-rubric.yml (no eval.md overrides)
score: 83
verdict: PASS
---
# Eval report: TypeScript stack migration — bring the Node presets to current majors

**History:**
- Round 1: FAIL 53 at `d46f711`. AC-2.1 was unmet.
- Round 2: FAIL 72 at `9438454`, on the total. Every dimension met its floor.
- Round 3: FAIL 79 at `dca2618`, on the total, one point short. Every dimension met its
  floor. It asked for three things: close or record the AC-2.1 escapes in the zod 3 lint;
  plant the new patterns and fix the stale docstring; correct the `ZodTypeAny` line in
  qe-report.md.
- Round 4 (this report): PASS 83 at `fcd3026`. Every dimension meets its floor.

**Rubric:** `gates/configs/eval-rubric.yml`, `version: default-v4`. It resolved at step 1
because the repo vendors `gates/`. There is no `eval.md`.

**N/A dimensions:**
- `design_fidelity`: there is no design.md.
- `ui_craft`: the feature's diff touches no tsx/jsx/vue/svelte/astro/html/css/scss file.

The five applicable weights sum to 100.

**Scope:** HEAD `fcd3026`, which is on `origin/main`. The worktree's local branch is
`spec/ts-stack-migration`, and the local `main` ref is stale at `dca2618`. The tree was
clean before this report. There is no `decisions.md` and no `mutation.json` in the spec
directory. The feature's code changes since round 3 are `f41ce8d..f1d6d4b`, all in
`scripts/check-skill-examples.py`, plus plan.md, tasks.md and qe-report.md.
`f1d6d4b..fcd3026` changes only plan.md and qe-report.md. Not scored, because they belong
to other work: `c386855` (mise install retry in the gates) and `2e99bb5` (subdir-isolation
test).

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | **5** | 4 | 35.0 | Every AC is met, with both a passing test and observable behaviour. See note 1. |
| Spec fidelity / no drift | 20 | **4** | 3 | 16.0 | Round 3's three spec points are closed. (a) Plan item 7 lists the lint's patterns (plan.md:108-146) and its accepted limits (:147-174), and every limit I probed behaves as written. (b) qe-report.md:136 now says `z.ZodTypeAny` is deprecated, which matches zod 4.6.7 `compat.d.ts:38`. (c) "Fails on zod 3 idioms in every block" became "a listed set … a list, not a parser" (plan.md:95-97). TS 6 instead of 7 is the documented, allowed lag. **Why not 5:** see note 2. The guard grew from the plan's "grep for the zod 3 idioms" (test strategy) into a scanner plus 16 patterns. That growth is documented and in scope, but it is drift from the plan as written. I also found two small mismatches between claim and behaviour that the plan does not record. |
| Test quality | 20 | **4** | 3 | 16.0 | There is no `mutation.json`, so this score rests on reading the tests and on my own probes, not on mutation evidence. **Strong parts:** `--plant` plants 18 kinds and runs 17 clean look-alikes. It exits 1 on a miss or a false positive (check-skill-examples.py:411-448), and CI runs it (ci.yml:1108). Both forms AC-2.1 names have plants where the lint is the only hit: `.uuid()` (`zod3-chained`, `zod3-nested-chain`) and `.errors` (`zod3-catch-errors` on an `any`, so tsc cannot catch it). Deleting either pattern turns `--plant` red. All five of round 3's AC-named escapes are now caught or recorded (note 3). The drift test passes 12/12, and CI covers AC-0/AC-1 on fresh renders. **Why not 5:** 7 of the 16 lint patterns have no plant where they are the only hit (note 3). Each is a deprecated form that still compiles, so tsc does not see it either, and deleting the pattern would leave `--plant` green. None is a form an AC names. |
| Code quality & conventions | 15 | **4** | 3 | 12.0 | Round 3's nits are fixed. The docstring now says eighteen and seventeen (:32-41). The `.d.ts` vocabulary is read in full and in sorted order (:342). The `ZOD3` pattern is built from named, commented fragments (`ARGS`, `Z`, `ERRVAR`, `MSGOBJ`, `TARGS`, `NOT_EFFECT`, `FIRST`, :114-149). The scanner (:151-201) keeps offsets, so a failure quotes the original text (:254-256). I stress-tested it up to 18k-char inputs and found no catastrophic backtracking: time grows linearly, 31 ms at the largest. I found no hallucinated APIs; the zod 4 claims match the 4.6.7 typings. **Nits:** see note 4. |
| Trajectory | 10 | **2** | 2 | 4.0 | **Run trace:** still the single `.forge/runs/2026-11-30T23-27-51Z-implement-…json` (v3). Its `started == finished`, so it was written after the fact, and it records nothing of fix rounds 3-10. **Out of order:** releases came before QE and the security review (PLAN.md records this). **Better since round 3:** the fix loop is visible in git and qe-report.md. QE rounds 4-10 each recorded findings, and the next commit fixed them, one round at a time. The final code (`f1d6d4b`) was QE-measured, and `f1d6d4b..fcd3026` is docs-only. CI is green at `fcd3026` (run 46549689104) and at `f1d6d4b` (46549289537). I keep 2 because the only machine-recorded trajectory evidence has not changed, and the earlier out-of-order release still stands. |
| Design fidelity (UI) | — | N/A | — | — | no design.md |
| UI craft | — | N/A | — | — | no UI-file diff |
| **Total** | 100 | | | **83/100** | |

**Verdict: PASS.** The total is 83, at or above the pass_score of 80, and every applicable
dimension is at or above its floor.

**Sensitivity:** the verdict depends on test quality being 4. At 3 the total would be 79,
a FAIL. Note 3 gives the reasons for 4 and names the gap that stops it at 4. Trajectory at
3 would give 85.

## Notes to the table

1. **AC evidence, at `fcd3026` unless stated.**
   - **AC-0.1, AC-0.2, AC-1.1, AC-1.2, AC-1.3, AC-1.4:** `generated-gates (hono-react)` is
     green at `fcd3026` (run 46549689104) and at `f1d6d4b` (46549289537). This job covers
     install, lint, typecheck and coverage at the gate thresholds; "the built backend
     starts"; "the db=none backend tests, audits and starts" (ci.yml:697-721); and the
     dependency audit at the gate level (ci.yml:728-746). This feature has not changed the
     job since round 3.
   - **AC-0.3:** pilot run 46526682240 on v0.19.0 is green with the audit (carried from QE).
   - **AC-2.1:** I ran my own grep over both skills, separate from the checker:
     - no `.uuid(` other than `z.uuid(`;
     - no `.errors`;
     - no `message:` on a zod call (the one hit is a `z.object` field, routing-middleware.md:320);
     - none of `ZodTypeAny`, `ZodSchema`, `nativeEnum`, `passthrough`, `required_error`,
       `errorMap`, `ZodIssueCode`, `.flatten(`, or a zod `.format(`;
     - the only chained `.email(` is zod 4's top-level `z\n  .email({ error })`
       (validation-errors.md:51-52).

     The codex copies are identical (`diff -rq`, exit 0).
   - **AC-2.2:** `check-skill-examples.py` reports 97 checked, 32 fragments skipped,
     0 failing, exit 0. CI job "skill TypeScript examples compile against the preset pins"
     is green at `fcd3026`.
   - **AC-2.3, AC-3.1:** `check-docs.py` reports "docs consistent … version 2.76.0 in sync"
     (exit 0). The drift test passes 12/0, including "a skill pin that differs from the
     preset's fails" and "the 'a major behind' note coming back fails". I spot-checked the
     project-setup.md table against `backend/package.json.jinja`: zod ^4.6.7, biome ^2.6.9,
     vitest ^5.1.2, typescript ^6.0.3, vite ^8.4.0 and drizzle-kit ^0.31.11 all match.
   - **AC-3.2** is the closing step (`/wellforge:done`) and is not counted, as in earlier
     rounds.
2. **Spec fidelity, the gaps not recorded in plan item 7.** I ran 60 probes on the `ZOD3`
   pattern and `lint_text`, taken from the script into a scratch harness. Every limit item 7
   lists behaves as written. Two small gaps are not recorded:
   - Item 7 says `.errors`, `.format()` and `.flatten()` are linted "on `e` or a name ending
     in `err`/`error`". With optional chaining they are not: `res.error?.errors` and
     `parsed.error?.format()` pass the lint. tsc still catches `.errors` in a compiled
     block. It does not catch `?.format()`, which is deprecated but compiles, and it sees
     neither form in a fragment.
   - `.merge(PascalCase…)` on a receiver that is not zod is flagged:
     `_.merge(Defaults, overrides)` and `deepmerge.merge(BaseConfig, x)`. Item 7 records
     the opposite case (`.merge(lowerCase)` missed), but not this false positive.

   Neither gap is in the skills, so neither affects an AC.
3. **Test quality.**
   - **Round 3's AC-named escapes, re-run:**
     - Caught: `z.string({ message: 'Required' }).uuid()`, a comment inside a chain,
       `zod.string().uuid()` under an alias, and `catch (e: any) { return e.errors }`.
     - Recorded as a limit (plan item 7): `S.uuid()` on a variable.
     - Round 3's other escapes are now caught: `.date/.time/.duration/.jwt/.ipv4`,
       `ZodTypeAny`, an imported `ZodSchema`, `e.format()`, `err.flatten()`,
       `required_error`, `invalid_type_error`, `errorMap` and `z.nativeEnum`.
   - **Plant coverage per pattern.** I mapped each planted block to the `ZOD3` patterns it
     matches.
     - These patterns have a plant where they are the only hit: the string-format chain,
       `.errors`, `.passthrough()`, `{ message }` in `.refine`, as a check's second
       argument, as a no-value check's argument, and as a `z.<type>` second argument.
     - These have no plant where they are the only hit:
       - `.format/.flatten` on an error variable;
       - `nativeEnum`;
       - `.merge(Pascal)`;
       - `ZodIssueCode`, `ZodSchema`, `ZodTypeAny`;
       - `{ message }` as a `z.<type>` first argument, whose only plant (`zod3-nested-chain`)
         is also caught by the format chain.

       All of these compile under zod 4.6.7 (`compat.d.ts:10,39,41`;
       `schemas.d.ts:620`), so deleting any one of these patterns would leave `--plant`
       green.
     - `required_error`, `invalid_type_error` and `errorMap` also have no plant, but zod 4's
       typings no longer have them, so tsc fails a compiled block that uses them.
   - **The `want` set is a second list:** it is hand-kept separately from the planted items
     (:412-419). A plant added to `items` but not to `want` would never be required.
4. **Code quality nits.**
   - Pins are still hard-coded for three packages: `@hono/swagger-ui`,
     `rollup-plugin-visualizer` and the `@mantine/notifications` fallback (:90-92).
   - The `want` list is duplicated (see note 3).
   - The script is a module-level procedure that opens files for writing without closing
     them. That is harmless for a one-shot CLI.
   - **Not in the script:** project-setup.md:79, in both the plugin and the codex copy,
     reads "`check-docs.py` fails when a package both name differs". The sentence is
     garbled. It comes from this feature (`2c7ef1a`).

## Evidence I ran (HEAD fcd3026, 2026-12-01)

- `python3 scripts/check-skill-examples.py`: 97 checked, 32 fragments skipped, 0 failing,
  exit 0. 53 project names are typed `any`, and the run lists them.
- `python3 scripts/check-skill-examples.py --plant`: 115 checked, 18 failing, all 18 kinds
  caught, all 17 clean look-alikes not flagged, exit 0.
- `PATH=$PWD/.venv/bin:$PATH python3 wellforge-plugin/scripts/check-docs.py`: consistent,
  23 commands, 27 skills, version 2.76.0 in sync, exit 0. The worktree venv has a
  `python3` now.
- `wellforge-plugin/scripts/tests/check-docs-drift.test.py`: 12 passed, 0 failed.
- Lint probes: I took `ZOD3` and `lint_text` (:110-201) from the script into a scratch
  harness under /tmp, outside the repo. I ran:
  - 60 escape and false-positive probes;
  - the plant-to-pattern map;
  - 23 timing probes, up to 18k chars, all under 35 ms, growing linearly.
- **CI**, from `gh run list --workflow ci.yml --branch main`:
  - **Green:** `fcd3026` (46549689104), `f1d6d4b` (46549289537), `9c2222d`, `327947e`,
    `0ae28cb`, `0feafd6`, `f41ce8d`. `33acd42` (docs-only) was still in progress, with
    `skill-examples` and `generated-gates (hono-react)` already green.
  - **Two red runs, neither caused by this feature:**
    - `f4dd37c`: `mutation gate (go-service, gremlins)` failed on a mise lockfile checksum
      mismatch for the gremlins 0.6.0 download. It was green on the next commit. It is
      worth a look outside this feature, because a checksum mismatch is not always noise.
    - `c386855`: subdir isolation failed. `2e99bb5` addresses it.
- **Library checks** against zod 4.6.7's installed typings:
  - Deprecated but present, so they compile: `.passthrough()`; `ZodTypeAny`, `ZodSchema`
    and `ZodIssueCode` (`compat.d.ts`); `nativeEnum`; the string formats; `.finite()` and
    `.safe()`.
  - Not deprecated: `.strict()`. Not linting it is right.
  - Gone from the typings: `required_error`, `invalid_type_error`, `errorMap`.

## Findings

No must-fix item. Every applicable dimension meets its floor and the total is above
pass_score.

Recommended, non-blocking. The first one is what would move test quality to 5:
1. Plant the seven lint-only patterns that have no plant of their own: `.format/.flatten`
   on an error variable, `z.nativeEnum`, `.merge(Pascal)`, `ZodIssueCode`, `ZodSchema`,
   `ZodTypeAny`, and a bare `z.string({ message })`. Build `want` from the planted items
   instead of keeping a second list.
2. Add the two gaps from note 2 to plan item 7, or close them: optional chaining
   (`error?.errors`, `?.format()`), and `.merge(Pascal)` on lodash/deepmerge.
3. Fix the garbled sentence at project-setup.md:79, in both copies.
4. Record future fix rounds in a run trace written while they run.

## Recommended next step

PASS. The spec may move to `done` through `/wellforge:done`, which also satisfies AC-3.2.
Items 1-4 above can go in a follow-up and do not block it.
