---
spec: 20261205
evaluated: 2026-12-05
rubric: default-v4
score: 72.7
verdict: FAIL
---
# Eval report: Workflow as Code (WF-006)

Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4` (no `eval.md` override in the spec dir).
Change set: `git diff origin/main..HEAD` at `9ffd559` (branch `wf006-workflow-as-code`).
Conditional dimensions: `design_fidelity` is N/A because there is no `design.md`. `ui_craft` applies
because `site/index.html` is in the diff. The total is normalised over 110 applicable weight points.

**Status of this eval.** T16 is still unchecked in tasks.md. Under the K6 rule this feature adds
(`commands/eval.md` Step 2: the official eval needs every task checked), this run is therefore not
an "official" eval. That is not a lapse by the caller. The rule cannot be met here, because the
closing task needs the eval to pass first (see Findings, spec fidelity).

Evidence I ran (read-only; the scratch copy under the worktree has been deleted):

- `workflow.test.py`: 801 passed.
- `workflow-compat.test.py`: 161 passed.
- `workflow-prose.test.py`: 66 passed.
- `forge-state.test.py`: 143 passed.
- `workflow.py validate`: exit 0.
- `workflow-sync.py check`: all 10 artifacts ok.
- `slop-check --diff-base origin/main`: no signs.
- 30 hand-written mutants of `workflow.py` (no `mutation.json` exists): 15 killed, 3 equivalent, 12 survived both the unit suite and the compat suite.
- 20 adversarial definition edits run through `validate`.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 27 ACs hold in behaviour. AC-1.1–1.6: three definitions plus the catalogue validate, `policy` is separate from `outcomes`, and every verdict carries `evidence.revision` and `invalidated_by`. AC-2.x: 35 rules, each with an exact-message fixture. AC-3.x: goldens, `mode-evidence.json`, gaps G1–G7 in PLAN.md. AC-4.2: compat against post-spec-guard, `done_gate()` and the frontmatter enums. AC-6.x: byte-identical recompile, refusal on exit 1/3, compiles with `commands/` and `skills/` removed. Thin: three AC-2.3 sub-behaviours and the AC-2.4 `unmodelled` branch are shown only by my probes, not by a test (see test quality). |
| Spec fidelity | 20 | 3 | 3 | 12.0 | K1-revised, K4 (+ re-verify), K6 (no `--diagnostic`), K7-A (`security: ignored`), AC-3.4, US-6, harness independence and the generated validator are all honoured. Drift: (1) K6 conflicts with `commands/tasks.md:56`'s mandatory closing task, which is unflagged and unhandled. (2) The K6 rationale in ADR `20261205-official-eval-precondition.md` and PLUGIN-MIGRATIONS 2.79.0 is factually wrong. (3) T14 is `[x]` in tasks.md, but plan.md:494 says "reported as blocked … not done" and PLAN.md shows it ☐, so the Groma constraint is unmet. (4) Planned tests were dropped: `capability_derivation` per agent, and agent-passes-human-gate "+ a catalogue goal-type gate" (plan.md:850). |
| Test quality | 20 | 3 | 3 | 12.0 | Strong structure: one exact-message fixture per rule, enforced by the suite; mode evidence checked against real CI steps and templates; `done_gate()` agreement. No `mutation.json`. My mutants that survived W and C, on behaviour an AC names: stage `sets: approved` branch (AC-2.3), self-review of an `evaluate` stage (AC-2.3), goal-type gate recorder (AC-2.3), `unmodelled` branch of `mode-below-rule` (AC-2.4/3.4), restated minutes / trigger globs / GATE_CONDITIONS why-text (AC-1.3), harness-token word boundary (AC-1.6), `rounds_per_grant` (AC-2.4), and `disallowedTools` subtraction (equivalent on the real agents). |
| Code quality | 15 | 4 | 3 | 12.0 | `workflow.py`: stdlib only, clear exit-code contract (0/1/2/3, never a false 0), exact AC-2.5 messages, `LoadError` for oversized or deeply nested JSON, plan schema self-check, canonical hashing. Nits: uses the private `S._type_name` (decisions T3 follow-up). Overlapping trigger globs are reported twice (`**/auth/**` and `auth/**`). The security floor and the CVE-audit tier rule are held only by `catalogue.json`, yet `HUMAN_GATE_FLOOR` was added for exactly this bypass class in human gates (workflow.py:991). |
| UI craft | 10 | 5 | 2 | 10.0 | `site/index.html` diff is copy only (a "Not run" cell for gap G1, one floor sentence). `slop-check --diff-base origin/main`: "no signs in 1 file(s)". |
| Trajectory | 10 | 3 | 2 | 6.0 | Trace `.forge/runs/2026-12-05T1200Z-implement-20261205.json`: scout → architect → adr-writer → backend-dev ×4 → devops → owasp → QE → fix → owasp re-review → QE → fix 2 → QE. QE ran three times. Gaps: (a) the final revision `c8bebf9` changed promote.md's K4 security-ordering prose and the validator but got no security re-review, though the feature's own rule says "always at production" (implement.md, orchestrate.md, promote.md "Re-verify after a fix round"). (b) `"revisions": {}` although `verdicts.qe` and `verdicts.security` are recorded. (c) `"fix_rounds": 2` is an integer, but the observability skill's shape is `{used, cap, extensions}`. |
| Design fidelity | 15 | N/A | 3 | — | No `design.md`. |
| **Total** | | | | **80.0 / 110 = 72.7/100** | |

**Verdict: FAIL.** 72.7 is below `pass_score` 80. No dimension is under its floor; the shortfall
is spread across spec fidelity, test quality and trajectory.

## Findings

### Spec fidelity (3): the K6 precondition makes the standard production flow impossible to finish
- `commands/tasks.md:56` requires every tasks.md to "Include the closing task: 'all gates green, spec
  status → done'". That task can only be checked after the eval passes.
- The new `commands/eval.md` Step 2 refuses the official eval unless every task is checked.
- `production.json` `evaluate.preconditions` encode the same rule (`every task checked`, `for: official`).
- So `/wellforge:eval`, and `/wellforge:promote` step 4 which runs it, refuse on every feature built
  by the standard tasks derivation. This very feature shows it: T16 is open while it waits for this eval.
- `/wellforge:orchestrate` step 10 spawns the evaluator directly and does not state the precondition.
  The prose and the definition therefore disagree there too.
- Neither decisions.md, the plan's Risks table nor the ADR names this conflict.
- The stated reason for K6 is wrong. The migration says "an earlier report could never close the
  feature", and the ADR says such a report is one "the done gate could never accept". Two things
  contradict this:
  - `forge-state.py` `last_code_change()` treats only changes outside `specs/` and `.forge/` as code.
    Ticking the last box does not make an eval stale.
  - The feature's own K6 test (`forge-state.test.py`, "…names the unchecked task, not the eval")
    shows the gate refuses on the task, not on the report.
- The maintainer approved K6 itself. The gap is that its consequence was never surfaced for a decision.
- To raise this: get a maintainer decision (spec amendment) on how the closing task relates to the
  official-eval precondition (for example, exclude the closing task, or redefine it). Then fix the
  ADR and migration rationale and add a regression case.

### Spec fidelity (3): T14 is ticked against the plan
- The plan says that if Groma cannot run, T14 "is then reported as blocked on the environment, not
  done" (plan.md:492-495).
- PLAN.md Phase 54 shows `☐ T14 — blocked`.
- tasks.md shows `- [x] T14` (commit 288be4a, "closed on its recorded fallback").
- The maintainer constraint "The Groma architecture map is updated … through the Groma tooling" is
  not met. The reason is honestly recorded, and the owner decision on the 0.6.6 → 0.8.0 pin is pending.
- Ticking the box only moves the done gate's "every task checked" forward. Keep T14 open, or record
  the owner's waiver.

### Test quality (3): AC-named branches survive mutation
Each mutant below was applied to `workflow.py` alone, and both `workflow.test.py` and
`workflow-compat.test.py` stayed green:

| Mutant | Behaviour no test pins |
|---|---|
| `if s.get("sets",{}).get("status") == "approved"` → `if False` (workflow.py:921) | AC-2.3 "any stage that lets an agent pass a human approval gate" (a product-owner stage that sets spec.md to approved) |
| `("review","evaluate")` → `("review",)` (workflow.py:928) | AC-2.3 "evaluation stage assigned to the role whose work it reviews" |
| goal-type `recorded_by` check off (workflow.py:1039) | AC-2.3; plan.md:850 promised this case |
| `mode in ("advisory","unmodelled")` → `("advisory",)` (workflow.py:958) | AC-2.4 / AC-3.4: a blocking check relaxed to `unmodelled` (e.g. mvp `sast-high`) |
| wallclock, trigger-glob and why-text restatement off (workflow.py:578-593) | AC-1.3: only the currency branch has a fixture |
| `_word_re` boundaries removed (workflow.py:567) | AC-1.6: no negative case (a word containing a token) |
| `rounds_per_grant` check off (workflow.py:971) | AC-2.4 "fix-round cap above the rule", extension half |
| `revision-mismatch` reach exemption off (workflow.py:874) | no case accepts sequential verdicts on different revisions |

- I confirmed with probes that the behaviour itself is correct in every case (each edit is rejected
  with the right rule). The tests are what is missing.
- To raise this: add `invalid-more/` cases for each branch above, plus a synthetic agent whose
  `disallowedTools` removes a capability. Each new case should fail on its mutant.

### Code quality (4): the security floor lives only in the catalogue
- Setting `catalogue.json` `secret-scan.floor=false, blocking_from=production`, with `secret-scan:
  advisory` at spike and mvp, passes `workflow.py validate` (exit 0). So does removing `secret-scan`
  everywhere, or setting `cve-audit.blocking_from=production` with `cve-audit: advisory` at mvp.
- In the repository these edits are still caught: the `floor-missing` fixture and compat's mode
  evidence fail. The shipped validator does not catch them.
- Fix round 2 hard-coded `HUMAN_GATE_FLOOR` for exactly this bypass class in human gates. Doing the
  same for the floor, and for K1's CVE audit (`blocking_from: spike`), would make "no security
  enforcement is weakened" hold in `validate` itself.

### Trajectory (3): the final revision was not security-reviewed
- Fix round 2 (`c8bebf9`) touched promote.md's security-review ordering and `workflow.py`.
- QE re-verified, but the report says "owasp-reviewer: not needed for this round".
- The rule this feature writes says the security review re-runs after a fix round "always at
  production". `verdicts.security: PASS` therefore describes an older revision.
- The trace does not record which revision each verdict judged: `revisions` is empty.
- `fix_rounds` does not follow the skill's object shape.
- Note: both fix rounds are spent (cap 2, `"fix_rounds": 2`).

### Strengths worth keeping
- Exact-message, one-fixture-per-rule enforcement.
- Mode evidence checked against real CI steps, with `unmodelled` backed by gap ids G1–G7.
- K1 wording keeps every blocking CVE audit, and `mode-below-rule` rejects mvp `cve-audit: advisory`.
- K7-A is pinned in forge-state.
- Compiled plans are hash-stable, refuse exit 1/3 input and contain no harness tokens.
- The Codex package is regenerated, and the generated validator copy is drift-checked.

## Recommended next step
FAIL. Route back through `/wellforge:implement`. Both fix rounds are spent (cap 2), so the user has
to grant an extension first. Then:
1. Get a maintainer decision on the K6 / closing-task conflict, amend the spec and plan, and correct
   the ADR and PLUGIN-MIGRATIONS rationale (spec owner).
2. Add tests for the surviving branches listed above (backend-dev, T4 scope).
3. Optionally, give the catalogue a floor constant for `secret-scan` and `cve-audit`, like
   `HUMAN_GATE_FLOOR` (backend-dev).
4. Re-open T14, or record the owner's waiver for the Groma pin.
5. Re-run QE and the security review on one final `REV`, record `revisions` and the `fix_rounds`
   object, then re-evaluate.
