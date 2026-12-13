---
spec: 20261211
evaluated: 2026-12-13
rubric: default-v4
score: 78.2
verdict: FAIL
---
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
