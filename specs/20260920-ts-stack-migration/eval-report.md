---
spec: 20260920
evaluated: 2026-12-01
rubric: default-v4            # gates/configs/eval-rubric.yml (no eval.md overrides)
score: 53
verdict: FAIL
---
# Eval report: TypeScript stack migration — bring the Node presets to current majors

Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4`, resolved at step 1 (the repo
vendors `gates/`). No `specs/20260920-ts-stack-migration/eval.md`. Conditional dimensions:
`design_fidelity` N/A (no design.md); `ui_craft` N/A (the feature's diff touches no
tsx/jsx/vue/svelte/astro/html/css/scss file; the only frontend changes are `.ts`/`.js`/`.json`
configs). The weights of the five applicable dimensions sum to 100.

Evaluated at HEAD `d46f711`. That commit was made by another session during this eval, and
it adds only docs and QE reports on top of `4a0eb7e`. QE measured at `70382c3`, so I
re-measured the code that changed after QE (`4a0eb7e`) myself (see "Evidence I ran").

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | **2** | 4 | 14.0 | **AC-2.1 unmet**: `wellforge-plugin/skills/hono-ts-backend/references/validation-errors.md:660` `z.string().uuid({ message: 'Invalid UUID format' })` is the exact idiom AC-2.1 forbids. `:51-53` `z.string().email('Invalid email format')` is the zod 3 string method that plan.md and the v0.19.0 migration note name. Both are mirrored in `wellforge-codex-plugin/skills/hono-ts-backend/references/validation-errors.md:660`. QE's grep reported "no string-method .uuid()/.email()", which is wrong. Everything else is met: AC-0.1 (my HEAD render: backend `pnpm audit --prod --audit-level high` 1 moderate only, frontend "No known vulnerabilities"); AC-0.2 (CI run 46530969201, `generated-gates (hono-react)` step "dependency audit at the gate level" success, ci.yml:697-705); AC-0.3 (pilots run 46526682240, Backend/Frontend Lint, Type check, Tests+coverage, Dependency audit, Semgrep all success); AC-1.1/1.2/1.4 (my HEAD render: `biome check` "No fixes applied", tsc 0, 10/10 tests 100% lines / 90% branches, frontend 2/2 at 100%); AC-1.3 (ci.yml:680, my run: /health 503, /openapi.json 3.1.0); AC-2.2 (my run: 97 checked, 32 fragments, 0 failing); AC-2.3/3.1 (check-docs.py:640-651; drift test 12/12). AC-3.2 is pending `/wellforge:done` (closing step, not counted) |
| Spec fidelity / no drift | 20 | **3** | 3 | 12.0 | TS 6 instead of 7 is **not drift**: spec.md:122 allows lagging one major, and plan.md:25,36-39 records the measured reason (typescript-eslint < 6.1). The check-skill-examples resolution **is drift, documented, but not in the plan**: plan.md:81-86 says blocks that reference names defined elsewhere are fenced `fragment` and skipped. The script instead types project names `any` and injects library imports (scripts/check-skill-examples.py:15-24, 147-192; commit 3537afb). This changes what "compiles" means for AC-2.2, and plan.md was never updated. The planned AC-2.1 test, "a grep for the zod 3 idioms" at unit/CI level (plan.md:112), was dropped without a note. The v0.19.0 migration note (docs/TEMPLATE-MIGRATIONS.md:67) says "`pnpm run typecheck` lists every place". That is false for `z.string().email()` and `.uuid()`, which compile under zod 4 (measured), so the Constraint "say … how to find it" is partly wrong. 4a0eb7e's logger change (logs `path`, not `url`, logger.ts:5-17) is a small, documented security change: acceptable. ESLint 10 (70382c3) was out of scope per plan.md:126 and landed as a separate, unlabelled follow-up, so I do not count it against this feature |
| Test quality | 20 | **3** | 3 | 12.0 | No `mutation.json` in the spec dir, so this score has no mutation evidence behind it. QE's advisory scaffold run (39.8%, no baseline) is not attributable to this feature. Strong parts: the CI steps are real regression catchers for AC-0.x/1.x (ci.yml:680-695 start-up with a 200/503 + `openapi` 3.x assertion; :697-710 audit); check-docs-drift tests both directions (check-docs-drift.test.py:124-130); `--plant` runs in CI (ci.yml:1073). Weak parts, per the rubric note (a regression on AC-named behaviour that the tests would not catch scores 3 or below): (1) AC-2.1 has no persistent check, and the live defect at validation-errors.md:660 proves it. (2) My probe showed the AC-2.2 checker lets real breakage through: a misspelled library call (`useEfect`, TS2552 "did you mean") and an unimported, unlisted library class (`HTTPExeption`) are both rewritten to `declare const X: any` and pass (check-skill-examples.py:173, 187-188). Zod 3 string methods also pass. (3) `--plant` only exercises one breakage shape (member access, `e.errors`). (4) CI renders only `db=postgres`, so `db=none` for AC-0.1/1.3 rests on QE's one-off run |
| Code quality & conventions | 15 | **3** | 3 | 9.0 | Template changes are clean and idiomatic: pins, no `baseUrl`, Biome 2 migrated config, `vite` dev dependency for Vitest 5, `import.meta.dirname`, and path-only logging, which I confirmed in the server log on a `?token=` request. T5 fixed real skill defects (commit 3537afb). The check script has a correctness gap that looks right: resolving TS2552/TS2304 to `any` (check-skill-examples.py:173-188) swallows typos in the tool meant to make the rule "enforceable instead of aspirational" (plan.md:86-87). The docstring says "strict" (:25), but the config sets `noImplicitAny: False` (:87). Some pins are hard-coded rather than taken from the preset (:76-78). There is no lockfile, so each run resolves the newest versions in range. The migration note's typecheck claim is factually wrong (above) |
| Trajectory | 10 | **3** | 2 | 6.0 | The run trace `.forge/runs/2026-11-30T23-27-51Z-implement-20260920-ts-stack-migration.json` (wellforge-run/v3) records QE PASS and owasp-reviewer PASS, with no drift events. Gaps: started == finished (23:27:51Z), so it was written after the fact, and it lists no implementing agents. Template v0.19.0 (23:18 +0100), plugin 2.76.0 and template v1.0.0 (00:02) were all **released before** QE and security ran. On a security-sensitive production feature that is out of order. QE measured at 70382c3, then 4a0eb7e changed template code, a skill and the check script 9 s before the trace, and only the author verified it (I re-verified it: green). T1–T5 share one committer timestamp (21:54:26), so per-task ordering cannot be observed. The v0.19.0 tag CI run 46526461947 failed its release guard (rust-axum mutation and go-service scaffold, not hono-react) |
| Design fidelity (UI) | — | N/A | — | — | no design.md |
| UI craft | — | N/A | — | — | no UI-file diff |
| **Total** | 100 | | | **53/100** | |

**Verdict: FAIL.** The total is 53, below the pass_score of 80, and `ac_satisfaction` (2) is
under its floor of 4 because AC-2.1 is unmet.

## Evidence I ran (HEAD, 2026-12-01)

- `python3 scripts/check-skill-examples.py`: 97 checked, 32 fragments skipped, 0 failing.
- Probe (a scratch copy of the script plus three planted blocks, deleted afterwards): `useEfect(...)` with `useEffect` imported, `new HTTPExeption(...)` with nothing imported, and `z.string().uuid({ message })` / `z.string().email('bad')`. Result: **3 checked, 0 failing**. The injected lines were `declare const useEfect: any; type useEfect = any` and `declare const HTTPExeption: any; …`.
- `check-docs-drift.test.py`: 12 passed. `check-docs.py`: consistent.
- `copier copy --vcs-ref HEAD … preset=hono-react` (db=postgres), backend: biome clean, tsc 0, vitest 10/10 at 100/90/100/100, audit 1 moderate (exit 0), build 0, `node dist/index.js` with an unreachable DB answered /health 503 and /openapi.json 3.1.0, and the log shows `path: "/openapi.json"` with no query string. Frontend: tsc 0, vitest 2/2 at 100%, eslint `--max-warnings 0` exit 0, audit clean. Scratch render removed.
- `gh run list -R matteocodogno/wellforge-pilots --workflow quality-storefront.yml`: run 46526682240 ("upgrade to template v0.19.0") success, with every gate step `success`.

## Findings

- **AC-2.1 (blocking).** Two examples still teach zod 3 string methods:
  `references/validation-errors.md:51-53` (`.string().email(...)`) and `:660`
  (`.string().uuid({ message })`), in both the Claude Code plugin and the Codex package. They
  survived because zod 4 keeps these methods as deprecated rather than removed, so the
  compile check cannot see them. The plan's grep (plan.md:112) was never built, and QE's
  one-off grep missed the multi-line `.email()` and the `.uuid(` with an argument. Agents
  copy these examples, which is the harm AC-2.1 exists to prevent. To clear the floor: rewrite
  both as `z.email(...)` / `z.uuid({ error: ... })`, regenerate the Codex package, and add a
  persistent, multi-line-aware zod 3 idiom check (in check-docs.py or check-skill-examples.py)
  with a planted failing case.
- **AC-2.2 checker hole (test/code quality).** Stop resolving TS2552 ("Cannot find name 'X'.
  Did you mean 'Y'?") to `any`: it is a typo, report it as a failure. Also consider failing
  closed, or at least printing the count, for injected `any` names that are not imports of
  project modules, the same way the fragment count is printed. Extend `--plant` with a typo
  case.
- **Undocumented drift.** Record the any-typing / library-import resolution in plan.md (it
  replaces plan.md:81-86). Correct docs/TEMPLATE-MIGRATIONS.md:67: typecheck finds
  `error.errors` and the zod-openapi changes, but not the deprecated `z.string().email()/.uuid()`
  style. Say to grep for them.
- **Verification order.** Re-run QE on the current HEAD (4a0eb7e changed the template, a skill
  and the check script after QE's measurement), and record the run in a trace that covers the
  implementation, not only the verdicts. For the next security-sensitive release, run QE and
  owasp-reviewer before tagging.
- Minor: the check script's docstring says "strict" while `noImplicitAny` is off; the
  hard-coded extra pins (check-skill-examples.py:76-78); `db=none` is not in CI for the audit
  and start-up checks.

## Recommended next step

FAIL. Route back through `/wellforge:implement` to rework **T4** (AC-2.1: fix
validation-errors.md:51-53 and :660 in both packages, and add the persistent idiom check) and
**T5** (AC-2.2: stop resolving TS2552 to `any`, extend `--plant`, record the resolution
approach in plan.md). Correct the T6 migration note line. Then run QE on the new HEAD and
re-evaluate before `/wellforge:done`.
