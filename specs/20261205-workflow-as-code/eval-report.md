---
spec: 20261205
evaluated: 2026-12-05
rubric: default-v4
revision: 7bdeb546c226377b806d4b3e7f3f1b592ccbdc1f
code_revision: e0cc1e1fd1f872509752349822409dad4ff54557
score: 88.2
verdict: PASS
---
# Eval report: Workflow as Code (WF-006). Official evaluation, attempt 3 (after remediation round 5)

**Rubric.** `gates/configs/eval-rubric.yml`, `version: default-v4` (the first path in the resolution order). The spec dir has no `eval.md` override. No `mutation.json` exists because this is Python, not Vitest. The test-quality mutation evidence below is my own.

**Revision.** HEAD is `7bdeb54`. `git diff e0cc1e1 7bdeb54` touches only `specs/` (decisions.md and qe-report.md). So the code judged is `e0cc1e1`, which is the revision both QE and the security review judged (`revisions.qe` and `revisions.security` in the trace).

**Precondition.** I ran `forge-state.py --json --feature 20261205-workflow-as-code`. It reports:
- `closing_status: single`, with closing task `T16`;
- engineering tasks 20/20;
- `official_eval_ready: true`.

So this is the official eval under K6 option A. The done gate currently fails on two items, both expected: "1 of 21 tasks unchecked" (T16) and the stale attempt-2 report.

**Conditional dimensions.**
- `design_fidelity` is N/A: there is no `design.md`.
- `ui_craft` applies: `site/index.html` is in `origin/main..HEAD`.
- The total is normalised over 110 weight points.

**Evidence I ran myself.** All of it was read-only, with `PYTHONDONTWRITEBYTECODE=1`. The scratch copy was `.tmp-eval-mut/` inside the worktree and has been deleted. `git status` was clean before this file was written. Nothing was written under `wellforge-codex-plugin/`.

| Check | Result |
|---|---|
| `forge-state.test.py` | 303 passed, 0 failed |
| `workflow-prose.test.py` | 92 passed |
| `workflow-compat.test.py` | 164 passed |
| `workflow.test.py` | 992 passed |
| `codex-plugin.test.py` | 25 passed |
| `workflow.py validate` | exit 0 ("3 definition(s) and the catalogue satisfy all 35 plan rules") |
| `workflow-sync.py check` | rc 0 |
| `check-docs.py` | consistent |
| `slop-check --diff-base origin/main site/index.html` | "no signs in 1 file(s)" |
| `compile --all` in the scratch copy | byte-identical to the committed `compiled/` |

- **Round-5 code scope.** `git diff --stat 244eaf3..e0cc1e1` over `workflow.py`, `config/`, hooks, `gates/`, `mise.toml` and `groma/` is empty. The only code change is in `forge-state.py:235-249`. I read it: it changes reason text only. The `if not paths or not all(...)` check was split into two branches (`not paths` → malformed, then a `bad` list) with the same truth table and the same `(None, "malformed", …)` returns.
- **forge-state over every spec in the repo.**
  - `single`: pilot-release-readiness T13, harness-capability-contract T10, and this feature's T16.
  - `malformed`: guard-degraded-mode T8 and guard-followups T6. The reason names the task, the offending path and the canonical form.
  - `none`: 4 older specs.
- **Mutation testing.** 23 hand mutants of my own on the producer-consumer contract and `forge-state.py`: 19 killed and 3 survived. One more (M7) hit the wrong block and is not counted. Details under Test quality.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 5 | 4 | 35.0 | All 27 ACs are backed by a passing suite plus behaviour I observed (table above; AC map in qe-report.md round 5). Round 5 left the AC-bearing code unchanged and made K6 (AC-5.1/5.2) end-to-end: the documented closing task is classified `single`, and this feature's own T16 is `single` with `official_eval_ready: true`. |
| Spec fidelity | 20 | 4 | 3 | 16.0 | The "Closing-task contract" decision is honoured: `commands/tasks.md:56-78` states the title phrase, `refs: all ACs` and the confined `touch:` with a literal example; the fail-closed rule is not weakened (forge-state diff is reason text only); guard-degraded-mode T8 is kept `malformed` and tested. plan.md (lines 193, 307, 481, 751, 812, 917, 1011) and both ADRs carry dated amendments beside the original text. Residuals: 16 uncurated Groma components (a recorded deferral); round-5 extras outside the governance wording (forge-state reason text, migration note); the plan.md test table is broken by an amendment; the floor-ADR amendment overstates "one trusted invariant". |
| Test quality | 20 | 4 | 3 | 16.0 | The contract test extracts the fenced example from each doc and runs it through forge-state in a temp repo (`forge-state.test.py:472-584`). 19 of the 22 counted mutants were killed. Survivors: the example's own spec dir is not checked (M20, M5) and a second contradictory example in a non-`markdown` fence is not detected (M21). The eval-2 `workflow.py` edge-case survivors are unchanged, a recorded deferral. |
| Code quality | 15 | 4 | 3 | 12.0 | The round-5 code is small and fails closed, and the reason is actionable (it names the task, the path or field, and the canonical form). Carried-over nits are recorded as deferred: private `S._type_name` (`workflow.py:473`), `tools: []` granting every capability, and a coordinated cap edit passing the shipped validator. New nit: the reason says "`touch:` path 'A', 'B' … is not confined" (singular "path" with a list). |
| UI craft | 10 | 5 | 2 | 10.0 | The `site/index.html` diff is copy only and is unchanged since eval 2. slop-check: no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | The trace shows a full and ordered sequence. Round 4 was ratified and round 5 authorized with scope. The reopen was a true revert (`2aa5e39` restores 066f280's frontmatter), and the eval 2 report was preserved first (`aa529c9`). owasp PASS and QE PASS are both at `e0cc1e1`, and the full check-all ran alone (rc 0). Gaps: the main loop widened T20's touch list itself (`a842725`), and two trace pointers are stale. |
| Design fidelity | 15 | N/A | 3 | — | No `design.md`. |
| **Total** | | | | **97.0 / 110 = 88.2/100** | |

**Verdict: PASS.** 88.2 is at or above `pass_score` 80, and every applicable dimension is above its floor.

## Findings

### Spec fidelity (4): the round-5 contract is met, with small residuals

What the round fixed, verified:
- **The producer states what the consumer enforces.**
  - `commands/tasks.md:56-78` gives the shape (title phrase, `refs:` exactly `all ACs`, `deps:`, `touch:` only `specs/<id>-<slug>/*`, forbidden paths named), a literal fenced example, and the fail-closed reason.
  - `skills/spec-driven/SKILL.md:204-214` shows the same task in the tasks.md format block.
  - All `/wellforge:tasks` callers delegate to that procedure (`promote.md:106,118`; `orchestrate.md:141,270`), so the one procedure covers every place that writes this task.
- **Fail-closed behaviour is not weakened.** The forge-state truth table is unchanged. guard-degraded-mode T8 stays `malformed` (pinned at `forge-state.test.py:563-584`).
- **plan.md and the floor ADR** carry dated "Amended 2026-12-05 (round 5)" notes beside every stale passage I could find: K6, the migration text, Groma 0.6.6, Option D / Consequences, ADR candidate 7, and the schema `except` field. History is preserved: plan.md has only additions, and both eval reports and the decisions history are intact.

Residuals that keep this at 4:
1. **Round-5 extras beyond the governance wording.** The maintainer authorized `commands/tasks.md`, a contract test, the T8 example, edge cases, and plan.md plus the floor ADR. "Any other change" was excluded. Commit `a842725` (the main loop, with no recorded maintainer approval) widened T20's touch list to cover:
   - the `forge-state.py` `closing_reason` text;
   - the PLUGIN-MIGRATIONS K6 how-to-fix note.

   T21 also covers the official-eval ADR, PLAN.md and AGENTS.md. All of these change no behaviour and serve the same defect, so they are harmless and recorded (decisions.md T20/T21). They were still self-scoped.
2. **The 16 uncurated Groma components** from the 0.8.0 rescan are still committed. They are honestly recorded under "Deferred follow-ups" in decisions.md (line 168).
3. **The plan.md test-strategy table is broken.** The round-5 blockquote at line 917 sits between the "K6 regression" row (915) and the "K7 pin" row (919). The K7 row is therefore orphaned outside the table when rendered.
4. **The floor ADR amendment is imprecise.** Line 80 says "the validator is now generic except for one trusted invariant", but `workflow.py:991` also hard-codes `HUMAN_GATE_FLOOR` (fix round 2). That is not a security check, but the sentence is broader than the code.

### Test quality (4): mutation evidence on the producer-consumer contract

The contract test is real: it reads the docs themselves and runs the extracted task through `parse_tasks` and `closing_task` in a temp repo. A bad `refs:`, an extra touch path, a lost arrow, a hyphen separator, or a fence turned into `md` in either doc each fail it. Every `forge-state.py` mutant I tried was killed:
- `->` dropped;
- prefix confinement off;
- refs check off;
- only the first path checked;
- duplicates exempt;
- the separator changed;
- the deps split broken;
- last-touch-line-wins;
- the reason without the path;
- the checked count;
- no-touch allowed;
- a case-sensitive phrase.

| Mutant | Result | Gap |
|---|---|---|
| M20 `commands/tasks.md` example `touch:` → `` `specs/010-other/*` `` | survived (303/0, prose 92/0) | `forge-state.test.py:516` derives the feature dir from the example's own touch line, so an example pointing at another or fixed directory still classifies `single`. The prose pin is satisfied by the bullet above the example. A model copying that example would write a malformed (fail-closed) closing task, the exact release-blocking class. |
| M5 skill example `touch:` → `` `specs/001-other/*` `` (block is for spec 002) | survived | Same cause. |
| M21 a second, contradictory closing example in a plain ```` ``` ```` fence in `commands/tasks.md` | survived | The extractor only reads ```` ```markdown ```` fences, so "exactly one documented example" is not checked across all fences. Additive mutant, a weaker gap. |
| M22 example touch narrowed to `` `specs/<id>-<slug>/spec.md` `` | killed | The test demands the `/*` glob, which is stricter than the parser. That is acceptable. |

Not counted: M7, my first fence mutant, hit the plan block instead of the tasks block; re-targeted as M7b (killed).

Unchanged since eval 2, and listed as deferred in decisions.md:167:
- multi-role self-review;
- duplicate verification id;
- revision-mismatch with sequential verdicts in the other declaration order;
- unknown artifact on a human gate.

`workflow.py` was untouched in round 5, so these still hold. Taken together, solid coverage with a few edge cases missing → 4.

*What raises it:*
- Bind the extracted example's directory to the doc: `<id>-<slug>` in `commands/tasks.md`, and the format block's own `spec:` id in the skill.
- Scan every fence for a closing-task line.

### Code quality (4)

- The round-5 change is small, readable and fails closed. The test `closing reason (touch) does not blame the confined path` pins that the reason lists only the offending paths.
- The deferred nits are carried over: `S._type_name`, `tools: []` granting all, and a coordinated `fix_round_cap_max` edit passing the shipped `validate`.
- Trivial new nit: the singular "`touch:` path" wording when several paths are listed. This is visible in the live guard-followups T6 reason.

### Trajectory (4)

What the evidence shows:
- **Agent sequence.** The trace `.forge/runs/2026-12-05T1200Z-implement-20261205.json` runs scout → architect → adr-writer → backend-dev ×4 → devops → owasp → QE → fix rounds 1–2 → eval 1 FAIL → round 3 → owasp REVIEW REQUIRED → e72cc19 → owasp/QE PASS → eval 2 PASS → backend-dev T20–T21 → owasp PASS → QE PASS at `e0cc1e1`.
- **`fix_rounds` is honest.** It records used 5 against a cap of 2, with extension 3 (granted), 4 (ratified retroactively, with the evaluator's earlier finding preserved) and 5 (authorized, with scope).
- **Lifecycle.**
  - The close commit `066f280` is followed by a true revert, `2aa5e39`.
  - The eval-2 report was kept first, in `aa529c9`.
  - T16 was unticked through tasks re-sync, in `eb4dba0`.
- **Verification.** The decisions log quotes the check-all result at `e0cc1e1` (rc 0, "all run checks passed, 2 skipped"), run alone, which closes eval 2's "no log quoted" gap.

Gaps:
- **Again self-scoped.** The main loop again widened the authorized scope (`a842725`) without a recorded maintainer approval. It was small, but this is the same pattern eval 2 flagged.
- **Stale trace pointers.**
  - `eval_history[1].report` points to `specs/…/eval-report.md`; that content now lives in `eval-report-2-PASS-84.5.md`, and this report replaces it.
  - The eval-1 agent note (and the decisions.md "Eval 1" heading) still say the report is in `audit-logs/WF-006/eval/`. decisions.md:152 corrects this.

### Deferred follow-ups: honestly recorded

decisions.md "Deferred follow-ups" (lines 166-171) lists all of these with their source:
- the eval-2 mutation gaps;
- Groma curation and the 0.6.6 setup guide;
- the three code nits;
- WF-010 cap enforcement;
- the WF-008 drift-test isolation.

The round-5 diff touches none of them. I confirmed this from `git diff --stat 244eaf3..e0cc1e1`, and QE's report agrees.

## Recommended next step

PASS. Tick T16 and run `/wellforge:done`. The gate should now pass: this report postdates the last code change, QE and security are PASS at `e0cc1e1`, and tasks will be 21/21. Record attempt 3 in the trace's `eval_history`, and correct attempt 2's report path to `eval-report-2-PASS-84.5.md`.

Non-blocking follow-ups to file:
1. Harden the contract test against M20/M5 and M21 (bind the directory to the doc, scan all fences).
2. Fix the plan.md table break at line 917 and the "one trusted invariant" wording in the floor ADR.
3. Keep the deferred list from decisions.md.
