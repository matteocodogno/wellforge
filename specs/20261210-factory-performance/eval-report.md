---
spec: 20261210
evaluated: 2026-12-10
rubric: default-v4
revision: "b1d17100efc29ad65516d51d04f6d19122eae785"
environment: "2.80.0/default-v4"
policy: evidence-v1
score: 78.2
verdict: FAIL
---
# Eval report: Factory performance and workflow optimization (WF-024)

Previous evaluation: FAIL 62.7 at `76506ef` (commit `89864c0`; trace `20261210T191742-eval-76506ef`). This report supersedes it. Git keeps it in history.

Rubric: `gates/configs/eval-rubric.yml`, the first hit in the resolution order, `version: default-v4`. It is byte-identical to `wellforge-plugin/config/eval-rubric.yml` (`cmp`). No `eval.md` override exists.
Candidate: code at `b1d1710`. HEAD `9e75fa0` differs only in `qe-report.md`. `git diff --stat b1d1710 HEAD` lists that one file, and `git diff --quiet b1d1710 HEAD -- . ':!specs/20261210-factory-performance/qe-report.md'` reports no other difference. The tree is clean.
Environment: plugin 2.80.0. Tier: production. Risk: critical (declared, derived and effective, per `forge-state.py --json`). Profile: full.

Verification evidence:
- QE PASS at b1d1710 (`qe-report.md`). The spec has 28 ACs (`grep -c '^- AC-'`), and QE's table has 28 rows, not 30.
- Security PASS at b1d1710 (trace `20261210T193551-security-b1d1710`).
- I confirmed CI run 48627843414 myself with `gh run view`: headSha b1d1710, conclusion success, 57 jobs success and 3 skipped (Homebrew advisory, paid prompt evals, release guard). Both real-Docker jobs and adapter smoke (codex) succeeded.
- Full suite log `/private/tmp/claude-501/wf024-full.log` ends with `exit 0`, and `wf024-full.rev` records b1d1710 before and after the run.
- I re-ran the focused suites at the code-identical HEAD:

  | Suite | Result |
  |---|---|
  | context-pack | 24/0 |
  | native-gate | 126/0 |
  | forge-state | 391/0 |
  | run-report | 71/0 |
  | evidence-replay | 205/0 (one more historical pair at HEAD than QE's 204) |
  | security-triggers | 73/0 |
  | workflow | 1011/0 |
  | post-spec-guard | 175/0 |

- `slop-check --diff-base ced58f3 site/index.html`: "no signs in 1 file(s)".
- The Codex mirrors of context-pack, forge-state, native-gate, run-report and catalogue.json are byte-identical to the plugin copies.

There is no `mutation.json`, so test_quality is judged by reading the tests and has no mutation evidence behind it.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 28 ACs met. The three that fell short at 76506ef are now met with tests and behavior:<br>- AC-4.1: the T4 pack carries plan `## 9. Security` (context-pack.py:232; context-pack.test.py:30-34, 120-128).<br>- AC-6.2: native-gate.py:83-95, 376-391, with tests at native-gate.test.py:604-616.<br>- AC-4.5: native-gate.py:489-490 and run-report.py:302-308, with tests at run-report.test.py:365-380 and native-gate.test.py:617-631.<br>Evidence is thin for two:<br>- AC-4.5: the main loop's own traces written after the fix omit `model`/`effort`, and one trace records `effort: "full"`.<br>- AC-5.1: A/B/C were compared only on T1, and all three of those runs are incomplete. |
| Spec fidelity | 20 | 3 | 3 | 12.0 | Fixed since 76506ef:<br>- the R-B2 contract is restored (forge-state.py:1094-1098);<br>- run-report.py is now changed, as plan §5/§7 require.<br>Minor drift remains, documented or harmless:<br>- plan §6 Stage 1 (T2 × A,B) was not run and plan §6 was not amended;<br>- the native ADR restates plan §11 without pointing at it (AC-4.3);<br>- an unmodelled `tests` check was added to the full definitions;<br>- prepare now refuses a spec with no title (not in the spec). |
| Test quality | 20 | 4 | 3 | 16.0 | The new tests would catch regressions:<br>- positive and negative numbered-heading cases;<br>- R-B2 before and after `enabled_since`;<br>- three supersede-direction cases against real git ancestry;<br>- model/effort recorded vs unknown, through the CLI.<br>Gaps:<br>- `rubric_version` has no test at all;<br>- the prepare refusal when a spec states no goal is untested;<br>- the `risk.effective` assertion cannot tell max(declared, footprint) from footprint alone.<br>No mutation evidence. |
| Code quality | 15 | 4 | 3 | 12.0 | The previous defects are fixed:<br>- `rubric_version` now reads `.wellforge-gates/gates/configs/` (forge-state.py:949, matching quality-eval.yml:82);<br>- the heading regex accepts numbered headings;<br>- the catalogue's security text matches risk-v2 (catalogue.json:170);<br>- the README states the mutation-workflow detection.<br>Nits:<br>- forge-state.py grew from 1,018 to 1,991 lines;<br>- the `.forge/**` "trace" class reason does not describe the policy files it also covers;<br>- `spec_goal` returns the next heading when `## Goal` is empty. |
| Design fidelity | 15 | N/A | 3 | — | No design.md; excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | The only UI file is `site/index.html` (1 line changed). `slop-check --diff-base ced58f3` reports no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | The traces show the right order after the remediation:<br>- eval FAIL at 76506ef (`result: escalated`);<br>- the operator-granted extension recorded in `fix_rounds.extensions`;<br>- the remediation commit b1d1710 at 20:24;<br>- owasp at b1d1710 (19:35Z), then QE at b1d1710 (19:55Z), with CI green at the same sha.<br>Gaps:<br>- no traces for T1–T15 (that part comes from git only);<br>- the 2-round fix cap was exceeded twice, both times authorized;<br>- agents' model/effort is not recorded by the main loop. |
| **Total** | | | | **86.0 / 110 → 78.2/100** | |

**Verdict: FAIL.** The score is 78.2, below the `pass_score` of 80. Every applicable dimension meets its floor (`ac_satisfaction` 4/4, `spec_fidelity` 3/3, `test_quality` 4/3, `code_quality` 4/3, `ui_craft` 5/2, `trajectory` 4/2). The fail is on the total alone.

## Findings

### Remediation mapping (decisions.md "eval remediation"), checked independently

| Finding | Met? | Evidence |
|---|---|---|
| AC-4.1 numbered Security heading | Yes | Running `context-pack.py 20261210-factory-performance T4` now prints `_(from plan.md)_ ## 9. Security` with its body. The fixture cases cover `## 9. Security` (included) and `## 9 Securityless notes` (excluded). |
| AC-4.5 model/effort | Yes, thin (see below) | `record-review --model/--effort` writes the values, or `"unknown"` when they are not given. run-report `agent_profiles` reports `"unknown"` for absent or empty values. Both are tested through the real CLI. |
| AC-6.2 goal and effective risk | Yes | The prepare JSON carries `goal` (`## Goal` first paragraph, else the title) and `risk.effective = max(declared, footprint)` (native-gate.py:364, 390). This matches AC-3.1's "effective = the higher". |
| R-B2 date rule | Yes | A record with no scope is full only if its trace `started` is before `enabled_since`. With no `since`, it fails closed. Tested in both directions (forge-state.test.py:1254-1259). |
| rubric path | Yes, untested | forge-state.py:949 now matches the CI checkout path. No test references `rubric_version`. QE's row "covered by workflow.test.py" is not accurate. |
| catalogue / README wording | Yes | catalogue.json:170 names the standard-surface exception (routes, handlers, middleware, controllers), which matches risk-policy.yml `standard_surface_rules`. README:223 names the mutation workflow. |
| supersede test | Yes | forge-state.test.py:1261-1276 covers three cases against real `merge-base --is-ancestor`: a later-revision report passes, a FAIL at the same revision blocks, and a FAIL at a later revision blocks. |

### AC satisfaction (4, floor 4): met

**AC-4.5, behavior half.** The plan's contract is an optional field, and the reader defaults it to `unknown`. That is now implemented and tested.
- The full profile's traces are written by the main loop from prose (implement.md:267). The two traces written after the fix, `20261210T193551-security-b1d1710` and `20261210T195527-qe-b1d1710`, carry neither field. run-report renders them as `unknown`.
- `20261210T191742-eval-76506ef` records `"effort": "full"`, which is the scope, not an effort. run-report reports that wrong value as the agent's effort.
- So "recorded when available" is enforced only on the native gate's path.

**AC-5.1.** The reporting half is met: 8 runs, including capped, failed and invalid ones, with time, tokens, interventions, acceptance and residuals.
- The A/B/C comparison rests on T1 alone.
- All three of those runs are incomplete, two from a harness credential fault.
- The operator stopped the benchmark (benchmark.md:3), and the report says so honestly.

### Spec fidelity (3, floor 3): the dimension that keeps the total under 80

The silently relaxed contract (R-B2) and the untouched run-report.py are fixed. What remains is minor and documented or harmless, but it is drift, not a trivial addition:
- **Benchmark vs plan §6.** Stage 1 is "tasks 1–2 × A,B,C". T2 ran C, D and E only. The stop is recorded in benchmark.md. Plan §6 and AC-5.1 were not amended, and decisions.md has no entry for the operator's stop, which is an AC-scope decision.
- **AC-4.3 self-application.** `docs/adr/20261210-native-profile-and-risk-v2.md` restates the lifecycle, trust boundary and guard rules of plan §11 and never cites it. The sibling evidence ADR does it correctly: "plan.md §3; this record does not repeat them".
- **Harmless additions.**
  - The full-profile definitions gained an `unmodelled` `tests` check.
  - prepare's new "spec.md states no goal" refusal goes beyond the AC's "resolves goal". It is fail-closed and recorded in decisions.md.

**What would raise it to 4, and the total to 81.8:**
1. Record the operator's benchmark stop as an amendment to plan §6 (and AC-5.1 if the operator agrees; that is a material decision).
2. Make the native ADR point at plan §11 instead of restating it.

### Test quality (4)

- `rubric_version` was the defect last time and still has no test. A regression to the old path would pass the suite.
- The no-goal refusal path is untested.
- The `effective` check uses declared low with a standard footprint. A mutant that emits `footprint_risk` alone survives it. A declared-standard, low-footprint case would kill that mutant.

### Code quality (4)

- forge-state.py doubled in size in one module.
- `.forge/**` is classed as "trace" ("run traces are records of verification") but also covers `.forge/risk-policy.yml`, `verification-policy.yml` and `manifest.json`.
- `spec_goal`'s regex (native-gate.py:91) captures the following heading line when `## Goal` has no body.

None of these is a correctness gap in the paths this feature relies on.

### Trajectory (4)

- The traces show verification was not skipped. After the eval FAIL, the operator granted an extension (recorded), then came the fix commit, security, QE and CI at the same sha.
- There are no implementation-phase traces, so the T1–T15 order comes from git only.
- Model/effort are absent or mislabelled in the main loop's traces.

## Recommended next step

FAIL, on the total (78.2 < 80) only; no floor is breached. The envelope's `fix_rounds` (2) has been extended twice, so another round is a budget extension: a material decision for the operator.

If the operator authorizes one, the smallest set that clears the bar is:
1. Spec fidelity:
   - amend plan §6 (and AC-5.1 if approved) to record the benchmark stop, with a decisions.md entry;
   - make the native ADR cite plan §11 instead of restating it.
2. Tests (not needed to pass, but these close the gaps above):
   - a `rubric_version` test with the `.wellforge-gates/gates/configs/` layout;
   - a prepare no-goal refusal test;
   - a declared-standard, low-footprint `risk.effective` case.
3. AC-4.5 hygiene: have the main loop write `model`/`effort` (or `"unknown"`) on every agent entry, and never a scope value as effort.

Whether the QE and security evidence at b1d1710 still applies after these edits is for `forge-state.py` (evidence-v1) to decide. An ADR or plan content edit may be an input to it. Then re-run `/wellforge:eval`.
