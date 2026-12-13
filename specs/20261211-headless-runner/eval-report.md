---
spec: "20261211"
evaluated: "2026-12-13"
evaluated_at: "2026-12-13T09:32:30Z"
verdict: "PASS"
score: "81.8"
pass_score: "80"
rubric: "default-v4"
revision: "38e7f9a5d4cf121902d6af867c17ff081fcb3597"
environment: "2.80.0/default-v4"
policy: "evidence-v1"
---
# Eval report: WF-009 headless runner and minimal scheduler (final evaluation, after the remediation round)

Evaluated at `38e7f9a` (branch `wf009-headless-runner`). Product code last changed at `161a856`; `38e7f9a` adds only the QE report. Base `c71351d`. The previous evaluation (FAIL 78.2 at `6bb3046`) is kept unchanged below.

**Provenance.**
- **Evaluator definition.** This evaluator agent definition was loaded from the session's installed wellforge plugin, version 2.66.0. The repository's plugin is version 2.80.0 (`wellforge-plugin/.claude-plugin/plugin.json`).
- **Rubric.** `gates/configs/eval-rubric.yml` in the repository, version `default-v4`. This was the first hit in the resolution order. It was used as written: weights, floors and `pass_score` 80 were not changed.
- **Overrides.** None. There is no `specs/20261211-headless-runner/eval.md`.
- **Conditional dimensions.**
  - `design_fidelity` is **N/A** because there is no `design.md`.
  - `ui_craft` **applies** because the diff from `c71351d` touches `site/index.html`.
- **Weight pool.** The applicable weights sum to 110. The total is normalised over that pool.

| Dimension | Weight | Score (/5) | Floor | Weighted (/weight) | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 35 ACs met: QE PASS at 161a856 (qe-report.md:3, :9, :27). CI 49090185766: head `161a85659d52…`, 59 success and 3 skipped by design. The `forgesched scenarios (Linux)` job reports "verified: 22 pass, 0 FAIL; not applicable (not counted): 14" and "196 passed, 0 failed" (job log read here). The previously thin ACs now have end-to-end evidence: AC-3.4 through s17 (forgesched-scenarios.test.py:1393; CI shows the same 15-claim sequence in both worlds) and AC-4.6 through s18 (:1431). Still thin: AC-12.1 deadline "not exercised live" and effort "unknown" (linux-acceptance.md:337, :340); AC-12.2 container native subjects are n/a (spec.md:188); s17 and s18 are host-only |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | The previous eval's three conditions for 4 are all met. (1) B-1 is fixed: one bounded, validated snapshot (store.py:100-117; request.py:591-603), the same bytes persisted (request.py:648-655), and plan.md:366 marked done. (2) api-key is reconciled as reserved and refused at readiness (adapter.py:62, :200). Plan, docstring, declaration and docs agree (plan.md:252, docs/INSTALLATION.md, the declaration). (3) Formal re-approval is in the frontmatter (spec.md:7-8, plan.md:6-7). Remaining drift is minor and documented: the unreachable `--bare` launch shape is kept as a reserved extension point (decisions.md:441, L4); there are modules/commands outside plan §1 (`privstate.py`, `ping`); the workflow-compat guard was narrowed (decisions.md:446) |
| Test quality | 20 | 4 | 3 | 16.0 | No `mutation.json` (Python). Measured: B-1 regressions fail on the old code. I re-ran this: with 6bb3046's request.py and store.py, 14 B-1 checks FAIL, including "a same-steps valid replacement cannot be bound silently", and then the L2 case crashes. 552/0 on HEAD. Hand mutants: 131, of which 130 killed and 1 documented equivalent (qe-report.md:16). Ad hoc B-1 mutants: 6/6 killed (qe-report.md:15). Local re-runs here: request 552/0, claude-code-adapter 35/0, workflow-compat 180/0, scheduler 120/0. Gaps: no mutant for dispatch-order determinism (qe-report.md:38, N4); s17 compares only two worlds; no container deadline-kill scenario; X2b is coupled to private method names |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Clean, stdlib, fail-closed. The bound is on the read itself, not a size check followed by a read (store.py:100-107). The broken-install case is a structured `validator_unavailable` refusal (request.py:601-603). A defence-in-depth digest check is present (request.py:651). No hallucinated APIs: the CLI flags are checked in the CI settings-boundary job, which is green. Nits remain: `MIN_ATTEMPT` cost of $0.01 (supervisor.py:98) is unchanged, and no adapter declares `min_attempt_cost_usd` (the previous recommendation 3 was not acted on); supervisor.py is 1397 lines; the catch of `RuntimeError` is broad; security lows F1-F5 and L3/L4 are open (decisions.md:366, :441) |
| Design fidelity (UI) | 15 | N/A | 3 | (excluded) | no `design.md` |
| UI craft | 10 | 5 | 2 | 10.0 | The UI diff is one prose line in `site/index.html`. `slop-check.py --diff-base c71351d` (re-run here) reports "ui-slop: no signs in 1 file(s)" |
| Trajectory | 10 | 4 | 2 | 8.0 | The order is right in git: 06bdaaa (eval FAIL recorded), then the fixes 5d0f209, 6bd1a1a and 728e370, then the records in 161a856, CI 49090185766 green on 161a856, and QE PASS measured at 161a856 and recorded in 38e7f9a; this eval follows. The D5 owasp review ran before commit (decisions.md:441). Run traces (wellforge-run/v3): `20261212T1830Z-wf009-final-verify` (QE FAIL, security REVIEW REQUIRED, escalated) and `20261213T0300Z-wf009-final-eval` (QE PASS fc2c473, eval FAIL 78.2, escalated). **No trace covers this remediation round or the QE PASS at 161a856.** Earlier process slips are still in the history (privacy exposure in 5f0421a, e5e6772, 61b6c5e; the `pkill` incident) |
| **Total** | 110 (applicable) | | | **90.0 / 110 → 81.8/100** | |

**Verdict: PASS.** The weighted total is 81.8, at or above `pass_score` 80. Every applicable dimension is at or above its floor. AC satisfaction (4) sits exactly at its floor of 4.

**Sensitivity.** The verdict depends on spec fidelity. At 3, the total would be 78.2 and the feature would fail. I scored it 4 because the drift the previous eval scored at 3 has been removed or turned into an approved baseline, and I checked each part in code, tests and frontmatter:
- B-1 is fixed.
- api-key is reconciled.
- The amended ACs are the formally re-approved baseline.

What remains is a reserved, unreachable launch shape and small helper additions. These are trivial and documented, not behavioural changes against the approved plan. One limit: the re-approval is a frontmatter record written during the remediation round. I could not observe the operator's act independently.

## Findings

- **AC satisfaction (4, at floor).** This round closed the evidence gap for AC-3.4 and AC-4.6.
  - **s17 (AC-3.4).** It builds two independent worlds, stops serve with nothing live, and records identical approvals in a non-submit order. A new serve then runs with node bound 1, and the test compares the `task.claimed` sequences. It also asserts that every run was dispatched and accepted (≥ 9 claims), so a vacuous pass is impossible. The CI log shows the same sequence in both worlds: R1→R2→R3, each running spec-approval, execute, review, verify and close.
  - **s18 (AC-4.6).** The checks run in this order:
    - A resolve to open, and a task resolve to ready, are each refused `invalid_transition` (×3).
    - Socket reconciles do not reopen either run.
    - After the plan is restored, B is reopened exactly once, with reason `reconciled`. The reopen is journal row 165, after the last obligation observation at row 58.
    - A, whose task is unreconciled, is never reopened.
  - **To reach 5:** AC-12.1 deadline enforcement would need live evidence (a paid run was not authorized). The AC permits "reported unverified", so this is thin evidence, not an unmet AC. AC-12.2 container native subjects stay n/a by the approved amendment.
  - **Recorded liveness gap.** It is not an AC failure: a run that enters `recovery_required` with a task in flight cannot be reopened automatically even after repair (decisions.md:438). It is assigned to WF-010. AC-4.6 is a safety property, and it holds.
- **Spec fidelity (4).**
  - **Residual.** Two items remain:
    - The api-key `launch()` keeps its `--bare` shape and is not gated itself (L4). Only readiness refuses it.
    - The workflow-compat guard (`_PLAN_WRITER_REF`, workflow-compat.test.py:1199) was narrowed in this round. Narrowing it is justified, and it comes with a positive check and a negative check. But that guard's 2026-12-11 operator approval did not cover this narrowing. The round's own record names it (decisions.md:446).
  - **To reach 5:** remove the reserved api-key launch path, or gate it in `launch()`. Also list the extra modules (`privstate.py`) and commands (`ping`) in plan §1.
- **Test quality (4).** The score rests on hand-listed and ad hoc mutants plus reading the tests. There is no `mutation.json`, because Python is not covered by Stryker.
  - **Strong.** The B-1 fail-before was reproduced independently here. The regression catches the exact silent-binding failure.
  - **Missing or weak:**
    - No mutant breaks dispatch-order determinism. s17 would catch a hash-ordered iteration only probabilistically, since it uses two worlds.
    - No container deadline-kill scenario.
    - s18's reopen wait falls back to a socket reconcile. The CI run reopened through the start-up pass, and the assertions do not depend on which path reopened B.
- **Code quality (4).** The new code is small, bounded and fail-closed. Open items:
  - AC-11.3's per-attempt minimum is still nominal for Claude Code ($0.01 against ~$0.25 observed). Recommendation 3 of the previous eval was not addressed, and the "D6" named in decisions.md:417 is not described in that section.
  - Lows F1-F5 and L3/L4 are open. Same-uid trust is still a documented limit.
- **Trajectory (4).** This round can be followed in git and CI, but no v3 run trace was written for it, so recommendation 4 of the previous eval was only partly met.
- **Not credited.** The author's self-critique and TDD claims, and the narrative in decisions.md, were not taken as evidence. Every claim used above was checked against code, tests re-run here, the CI job log, or the QE report's recorded measurements. The mutation logs live in a local scratch directory outside the repository; I took their figures from qe-report.md and decisions.md and did not re-read them.

## Limitations of this evaluation

- No model call, live run, VM or CI dispatch. Live AC-12.1 evidence is linux-acceptance.md §11, and its validity after the change is §12 (linux-acceptance.md:357). I checked that the changed production lines are limited to submit steps 5 and 9, `store.read_plan_snapshot`/`create_run(plan_source=)`, and api-key readiness (`git diff 6bb3046..HEAD`). The live login-mode path is untouched.
- The full mutation suite and the full scenario suite were not re-run locally. The CI job log and the QE figures were used.

## Recommended next step

- PASS. The spec may move to `done` once the done gate runs (T12 closes only on CI, QE, eval and the done gate, per tasks.md). Merge per the operator's authorization.
- Non-blocking follow-ups:
  - Write a v3 run trace for this round.
  - Have the Claude Code adapter declare a realistic `min_attempt_cost_usd`.
  - Add an order-randomising mutant for AC-3.4.
  - Gate or remove the reserved api-key `launch()` path.
  - Track the WF-010 liveness gap (decisions.md:438).

---

## Previous evaluation (kept)

The previous report's frontmatter, verbatim:

```yaml
spec: 20261211
evaluated: 2026-12-13
rubric: default-v4
score: 78.2
verdict: FAIL
```

# Eval report: WF-009 headless runner and minimal scheduler

Evaluated at `6bb3046` (branch `wf009-headless-runner`; product code identical to the live-tested `7cafce1`; base `c71351d`).

- **Rubric.** `gates/configs/eval-rubric.yml`, version `default-v4`. This is the project copy; it was the first hit in the resolution order.
- **Overrides.** None: there is no `specs/20261211-headless-runner/eval.md`.
- **Conditional dimensions.**
  - `design_fidelity` is **N/A**, because there is no `design.md`.
  - `ui_craft` **applies**, because the diff touches `site/index.html`. Its line was scored with `slop-check.py --diff-base c71351d`.
- **Weight pool.** The applicable weights sum to 110. The total is normalised over that pool.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 35 ACs met (QE PASS at fc2c473; 34 per-AC rows of the 7cafce1 QE report stand, product unchanged). CI 49047470108 at fc2c473: `forgesched scenarios (Linux)` 171 passed, "verified: 20 pass, 0 FAIL; n/a (not counted): 12". Live window 3 (linux-acceptance.md §11) closed `accepted` through the real scheduler, review PASS, 10 real gate checks. Thin: AC-3.4 and AC-4.6 unit-only; AC-12.1 deadline enforcement not exercised live and effort `unknown`; AC-12.2 on macOS mostly `n/a`; AC-9.1 on macOS met by a refusal (D-AUTH-1) |
| Spec fidelity / no drift | 20 | 3 | 3 | 12.0 | After implementation, five ACs were amended (2.2, 5.1, 9.1, 12.1, 12.2; spec.md:61,96,138,168-170,186) and a non-goal was added (spec.md:196). Behaviour changed: new refusals, macOS login refused, container native scenarios now n/a. Plan §10 argv contract changed (`project` to `user`, plan.md:240). Documented and operator-authorized (decisions.md:347-381), so not silent. Plan contracts not realised: the B-1 plan double read stays open (plan.md:364); `api-key` mode is described but its grants are not wired (decisions.md:342). Modules/commands not in plan §1: `privstate.py`, `ping` (request.py:93) |
| Test quality | 20 | 4 | 3 | 16.0 | No `mutation.json` (Python; not Stryker). Measured evidence is the hand-listed `forgesched-mutants.py`: 131 mutants, 130 killed, 1 documented equivalent (`hist:complete-stays-depth-1`, reason checked against qe-report.md:17). Re-run here, all green: request 521/0, gateway 161/0, scheduler 120/0, ownership 29/0, delivery 396/0, policy 529/0, privstate 55/0, supervisor 157/0, accounting 28/0, history 13/0, claude-code-adapter 35/0, harness-execution 35/0, forgerun-v3 435/0, forgeworker-runner-session 189/0. Real components drive the tests: s15 runs the real native gate; there are hostile-workspace delivery fixtures; the settings-boundary job uses the pinned real CLI. Gaps: no container deadline-kill scenario; 3.4 and 4.6 have no scenario; X2b is coupled to private method names; the mutation harness gave vacuous delivery kills until D-SHALLOW-1 (decisions.md:320) |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Stdlib-only, in the forgerun/forgeworker style. Fail-closed paths throughout (request.py:495-502, 521-534, 549-555; adapter platform/controls/method checks, adapter.py:168-226). No hallucinated APIs: CLI flags verified against pinned 2.1.334 in CI. Nits: `MIN_ATTEMPT` cost default $0.01 (supervisor.py:98), and no adapter declares `min_attempt_cost_usd`, so the "minimum for one attempt" (AC-11.3) is nominal for Claude Code (~$0.25/attempt observed). Open TOCTOU B-1. `supervisor.py` is 1397 lines. Security lows F1-F5 open (decisions.md:366) |
| Design fidelity (UI) | 15 | N/A | 3 | (excluded) | no `design.md` |
| UI craft | 10 | 5 | 2 | 10.0 | One prose line changed in `site/index.html`; `slop-check.py --diff-base c71351d`: "no signs in 1 file(s)" |
| Trajectory | 10 | 4 | 2 | 8.0 | Git history c71351d..HEAD: spec/plan, then a design review (2fa785c) before T1. Tasks ran in dependency order (T2/T3 → T9; T1/T2 → T7; T1/T3 → T4 → T5/T6; T8 → T10 → T11 → T12). An owasp review and its fix round ran after T11. QE ran repeatedly: FAIL at 81c15f2, FAIL at f54b0e5, PASS at fc2c473; FAILs were remediated, not waived. Run trace `.forge/runs/20261212T1830Z-wf009-final-verify.json` (v3) shows QE FAIL plus security REVIEW REQUIRED at a10d5fb/ec91858, result `escalated`. No trace covers the later rounds. Process slips: T8 was ticked while its done-when did not hold; privacy exposure in pushed commits 5f0421a, e5e6772, 61b6c5e; pattern `pkill` in window 3 (decisions.md:410-413) |
| **Total** | 110 (applicable) | | | **86.0 / 110 → 78.2/100** | |

**Verdict: FAIL.** The weighted total is 78.2, under `pass_score` 80. No dimension is under its floor. AC satisfaction (4) sits exactly at its floor of 4, and spec fidelity (3) sits exactly at its floor of 3.

The verdict is sensitive to one anchor. With spec fidelity at 4, the total would be 81.8 and the feature would pass. I scored 3 because the literal 4 anchor requires "trivial additions that don't change behavior", and these amendments and additions do change behaviour. Following the rubric, I took the lower anchor when the evidence was ambiguous.

## Findings

- **AC satisfaction (4, at floor).** Every AC is met, but several rest on one kind of evidence only:
  - **AC-12.1 deadline.** Enforcement was configured and respected but never exercised live (linux-acceptance.md:340). The kill path is proven only by fake-harness s05 on the Linux host.
  - **AC-12.1 effort.** Recorded `unknown`; the CLI does not report it (linux-acceptance.md:337). The AC allows "reported unverified".
  - **AC-12.1 platform.** The live evidence is Linux-only. macOS headless subscription login is out of scope (D-AUTH-1); macOS refuses it before dispatch. No macOS authentication success is claimed or observed.
  - **AC-12.2 container.** On the container backend, every native-subject scenario is `n/a`: CI shows 12 n/a, and the local macOS run had 11 n/a with 7 verified (the f54b0e5 QE report). On macOS, the container backend verifies only s02, s05b, s13, s16 and s12. Container native is refused by design (D-NATCONT-1).
  - **AC-3.4 and AC-4.6.** Proven by unit tests only (scheduler 120/0, forgerun-v3 435/0). No end-to-end scenario covers them.
  - **To reach 5:** observed behaviour for these items, at minimum a scenario for deterministic dispatch order and for `recovery_required → open` through the real runner. Live deadline evidence would need an authorized paid run.
- **Spec fidelity (3).** All the drift is documented and was authorized. Still, it is behavioural, not trivial:
  - The spec was amended after implementation to match what was built: the native-on-container refusal, the macOS login refusal, and the shrunken macOS container evidence.
  - Plan contracts are left unrealised:
    - B-1: the tasks and `plan_sha256` can come from different plan bytes, tolerated under the same-UID trust assumption.
    - The `api-key` credential mode is described in plan §10 and adapter.py:31-34 but its grants are not wired, so it fails closed.
  - **To reach 4:** fix B-1 (one validated snapshot passed as `plan_bytes`), and either wire `api-key` or remove it from the plan and the adapter's documented contract. Also have the operator formally re-approve the amended spec in its frontmatter, so the amended ACs are the approved baseline instead of in-body amendments.
- **Test quality (4).** There is no `mutation.json`. The score rests on the hand-listed mutant suite, which QE ran (I did not re-run it), and on reading the tests.
  - The mutant list is chosen by the authors, so it is not exhaustive.
  - The mutation harness was broken until D-SHALLOW-1: every delivery mutant was "killed" by a FileNotFoundError. That shows how fragile the mutation evidence was before it was fixed.
  - Coverage is missing for a container real-worker deadline kill and for AC-3.4/AC-4.6 scenarios.
- **Code quality (4).**
  - The AC-11.3 minimum-per-attempt default ($0.01) means little for a real harness. An adapter-declared minimum is supported but unused.
  - Open security lows F1-F5 (decisions.md:366):
    - F1: a poisoned dedicated config dir applies to later attempts.
    - F2: only three repository config files were tested.
    - F3: the controls probe checks flag names, not the CLI version.
    - F4: the CI install has no integrity pin.
    - F5: Read can reach the config dir.
  - The same-uid trust limit is documented, not removed.
- **Trajectory (4).** The only run trace stops at the escalated FAIL at a10d5fb. The remediation rounds, window 3 and the final QE PASS are evidenced only in git and the spec records. There are also the process slips listed in the table.
- **Not scored: the author's own claims.** Self-critique lines, the narrative in decisions.md and the TDD claims were not credited as evidence. Each claim used above was checked against code, test runs, the CI run or the QE's recorded raw-evidence review.

## Limitations of this evaluation

- No model call was made and no live run was repeated. AC-12.1 live evidence was taken from linux-acceptance.md §11 and QE's raw-evidence cross-check. Those raw files are outside the repository and were not re-read here.
- The full mutation suite and the scenario suite were not re-run locally. QE's runs at fc2c473 and 7cafce1, and the CI log of 49047470108 (read with `gh`), were used instead.

## Recommended next step

FAIL. Route back through `/wellforge:implement`. T12 and `done` stay closed. The smallest changes that would move the score:

1. **Spec fidelity.** Fix B-1 (one bounded plan snapshot, validated once, passed as `plan_bytes`). Wire or remove the `api-key` mode, and make the plan, adapter docstring and declaration agree. Have the operator re-approve the amended spec formally.
2. **AC and test evidence.** Add end-to-end scenarios for AC-3.4 (same store state gives the same dispatch sequence across serve restarts) and AC-4.6 (`recovery_required → open` only after reconcile, through the real runner). Optionally add a container-backend deadline-kill scenario on the full profile.
3. **AC-11.3.** Have the Claude Code adapter declare a realistic `min_attempt_cost_usd`, or document why the nominal minimum is intended.
4. **Trajectory.** Write a v3 run trace for the remediation rounds and the final QE PASS.

After that, re-run QE (row-only) and this eval.
