---
spec: 20261210
evaluated: 2026-12-10
rubric: default-v4
revision: "76506ef7cf18cbd7eef2f68281707796f6e59d42"
environment: "2.80.0/default-v4"
policy: evidence-v1
score: 62.7
verdict: FAIL
---
# Eval report: Factory performance and workflow optimization (WF-024)

Rubric: `gates/configs/eval-rubric.yml`, the first hit in the resolution order, `version: default-v4`. It is byte-identical to `wellforge-plugin/config/eval-rubric.yml`. No `eval.md` override exists.
Candidate: code at `76506ef`. HEAD `765192c` differs only in `qe-report.md` and `security-report.md`. `git diff --stat 76506ef HEAD` shows 2 files, and `git diff --quiet 76506ef HEAD` excluding those two reports reports no difference.
Environment: plugin 2.80.0 (`wellforge-plugin/.claude-plugin/plugin.json`, unchanged at 76506ef). Tier: production. Risk: critical (declared and derived). Profile: full.
Verification evidence:
- QE PASS at 76506ef (`qe-report.md`), with CI run 48622504294 green at that sha.
- Security PASS WITH NOTES at 76506ef (`security-report.md`).
- Full suite log `/private/tmp/claude-501/wf024-full.log`, which ends `exit 0`.
- I re-ran the focused suites at the code-identical HEAD. Results: native-gate 121/0, forge-state 386/0, evidence-replay 203/0, security-triggers 73/0, context-pack 20/0, workflow-compat 166/0, workflow-prose 95/0, post-spec-guard 175/0.
- `slop-check --diff-base ced58f3` on the UI diff (`site/index.html`) found no signs.
No `mutation.json`: test_quality is judged by reading the tests and has no mutation evidence behind it.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 2 | 4 | 14.0 | 26 of 29 ACs met with tests and behavior. AC-4.1 is defective on this repo: the pack for this feature reports no security section although plan §9 exists (context-pack.py:232). AC-4.5 is only superficially met: prose only, no test, and both run traces of this feature omit `model`/`effort`. AC-6.2 is thin: prepare emits no goal and no effective risk (native-gate.py:372-402). |
| Spec fidelity | 20 | 3 | 3 | 12.0 | Contracts are mostly as planned. Drift: the R-B2 missing-scope rule is relaxed silently (forge-state.py:1094). run-report.py is untouched despite plan §5/§7. The native ADR restates the plan instead of pointing at §11 (AC-4.3). The benchmark stopped after Stage 1 (disclosed). |
| Test quality | 20 | 4 | 3 | 16.0 | Strong end-to-end temp-repo tests: native-gate forgery, invalidation, discovered-critical and round-3 tests against the real matcher; the evidence replay; guard tests for 6b/6c/6d. Missing: a numbered Security heading, `effort`, the CI rubric path, a scope-less record after enabled_since, and the N1 "report descends from the FAIL" pass path. No mutation evidence. |
| Code quality | 15 | 3 | 3 | 9.0 | Fail-closed and carefully commented. Subtle defects: `rubric_version` reads `.wellforge-gates/configs/` but the real path is `.wellforge-gates/gates/configs/` (forge-state.py:949 vs quality-eval.yml:82, evaluator.md:43); the security-heading regex is anchored (context-pack.py:232). The catalogue's security-substitution rationale contradicts risk-v2 (catalogue.json:170). forge-state.py grows by about 1,000 lines. |
| Design fidelity | 15 | N/A | 3 | — | No design.md; excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | The only UI file is `site/index.html` (one prose paragraph). `slop-check --diff-base ced58f3` reports "no signs in 1 file(s)". |
| Trajectory | 10 | 4 | 2 | 8.0 | Commits run T1→T8, then T9/T11–T15, then finalization, in dependency order. Traces: `20261210T164401-finalize-76506ef` (owasp PASS WITH NOTES, QE BLOCKED, `fix_rounds` 3/2 with an operator extension) and `20261210T190833-qe-76506ef` (QE PASS, CI 48622504294). There are no traces for T1–T15, and the traces lack `model`/`effort`. |
| **Total** | | | | **69.0 / 110 → 62.7/100** | |

**Verdict: FAIL.** The score is 62.7, below the `pass_score` of 80, and `ac_satisfaction` (2) is below its floor of 4. Either one alone fails the eval.

## Findings

### AC satisfaction (2, floor 4)

Most ACs are well evidenced:
- AC-1.1 to 1.4 and 3.1 to 3.3: schedule, risk and guard fixtures in forge-state.test.py and post-spec-guard.test.sh.
- AC-2.1 to 2.5: evidence fixtures, the replay (203/0, laxer only on the declared `roadmap` class) and the live `forge-state` output. It shows QE and security evidence applying at HEAD because the only changes are own-outputs.
- AC-6.1, 6.3 to 6.8: native-gate.test.py 121/0, workflow.test.py, profile-weakens, and the T1-E/T2-E records.
- AC-5.2: CI run 48622504294 with both real-Docker jobs and adapter-smoke (codex) green.

Three ACs fall short.

**AC-4.1, security invariants (defect).** `context-pack.py` matches plan Security sections with `r"^security\b"` against the heading title (line 232), so a numbered heading such as `## 9. Security` never matches.
- Running `context-pack.py 20261210-factory-performance T4` prints "_(no Security / Invariants section in spec.md or plan.md)_", although plan.md §9 Security exists.
- WF-008's plan (`## 17. Security`) is missed the same way. Its test passes only because WF-008's spec.md has an unnumbered `## Security and lifecycle invariants` (context-pack.test.py:38).
- The pack therefore drops required content and states, falsely, that it does not exist.

**AC-4.5, model and effort in run traces (superficial).** The AC says traces record each agent's model and effort, or `unknown`.
- The only implementation is prose: observability SKILL.md and implement.md:267.
- `run-report.py` is unchanged (`git diff --stat ced58f3 76506ef -- wellforge-plugin/scripts/run-report.py` is empty).
- The plan §7 row "run-report tests accept `effort`" has no test (no test file mentions `effort` in this sense).
- Both of this feature's own traces (`.forge/runs/20261210T164401-finalize-76506ef.json`, `20261210T190833-qe-76506ef.json`) record agents with neither `model` nor `effort`, not even `"unknown"`.
- The QE report's AC-4.5 row cites run-report.py and stop-verify/trace-subagent tests that do not exercise the field.

**AC-6.2, prepare output (thin).** The AC says prepare resolves "goal, ACs, footprint, rigor, effective risk, envelope, budget, mandatory checks and their readiness, machine-readably".
- The prepare JSON (native-gate.py:372-402) has no goal field.
- It reports `risk.declared` and `risk.footprint` but not the effective value. `risk_now` is computed at line 355 and never emitted.

**AC-5.1, benchmark (nominal).** Only T1 compares A, B and C, and all three runs are incomplete, two of them from a harness credential fault. T2 has C, D and E only, and Stages 2 and 3 were not run. The report is honest about this (benchmark.md "Not established"), and the operator stopped the benchmark. The reporting half is met; the comparison half is weak.

**What would raise it to the floor:** fix AC-4.1 and AC-4.5 with tests, emit `goal` and `effective` from prepare, then re-run QE (targeted, then full) and this eval.

### Spec fidelity (3)

- **R-B2 is relaxed silently.** Plan §3 says "a missing scope counts as full only in a trace started before the policy's `enabled_since`". `evidence_state` treats any evidence record without `scope` as full, whatever its date (forge-state.py:1094). Only a verdict with no record at all is dated. This is narrow, but laxer than the approved contract and not recorded in decisions.md.
- **Plan §5/§7 named run-report.py**, and tasks.md T4/T7 list it in `touch:`. It was never changed.
- **AC-4.3 self-application.** `docs/adr/20261210-native-profile-and-risk-v2.md` restates design detail (lifecycle, trust boundary, fix-round outcomes, accepted debt) and never points at plan §11. The evidence ADR does it correctly ("plan.md §3; this record does not repeat them").
- **Harmless additions.** The full-profile definitions gained a `tests` check as `unmodelled` (production.json, spike.json), which changes the compiled full plans beyond "source hashes" (T11 done-when). There are two ADRs where the plan names one, which the amendment justifies.

### Test quality (4)

The tests exercise behavior through real git repositories and the production matcher. They would catch most regressions in risk escalation, forgery, invalidation, scope and authorization.

Gaps:
- no fixture with a numbered Security heading;
- no `effort` test;
- no test of `rubric_version` with the CI checkout layout;
- no test of a scope-less evidence record after `enabled_since`;
- no test that a report whose revision descends from a trace FAIL passes the gate. The PERF-11 tests check only the blocking direction (forge-state.test.py:1255-1262).

### Code quality (3)

- **`rubric_version`** (forge-state.py:945-954) claims to follow the evaluator's order, but its second path omits `gates/`. In the CI layout it silently falls through to the bundled copy. That is harmless while the bundled copy and the pinned gates agree, and wrong when the pin moves.
- **Docs claim more than the code does.**
  - The catalogue's `security` substitution says "Native runs only work whose footprint and diff match no security trigger". risk-v2 admits route, handler, middleware and controller triggers at standard (risk-policy.yml `standard_surface_rules`; forge-state.py:1226-1227). The text is compiled into the native plans and the Codex mirror.
  - The README says native "mandatory checks include CI's". The code only detects a CI `quality-mutation.yml` (forge-state.py:1281-1286).
- **Smaller points.** `.forge/**` is the `trace` non-input class for every kind (evidence-policy.yml), so `.forge/risk-policy.yml`, `.forge/verification-policy.yml` and `.forge/manifest.json` edits never stale QE or security evidence. That matches plan §3 literally, but the class name and reason ("run traces") do not describe what it covers. forge-state.py grew from about 980 to 1,986 lines in one module.

### Trajectory (4)

- The traces show QE was not skipped: BLOCKED on the CI-only rows, then PASS once CI was green at the same sha.
- Security ran three rounds. The third went past the fix-round budget, and that extension was authorized by the operator and recorded as material (decisions.md "round 3"; trace `fix_rounds.extensions`).
- Implementation-phase traces are absent, so the ordering before finalization comes from git.

## Recommended next step

FAIL. Route back through `/wellforge:implement`. The envelope's `fix_rounds` budget (2, already extended once) is exhausted, so a further round is a budget extension: a material decision for the operator.

1. **AC-4.1:** `context-pack.py` should match numbered Security headings in plan.md and spec.md, with a fixture `## 9. Security` and a WF-024 pack test.
2. **AC-4.5:** record `model` and `effort` (or `"unknown"`) on every agent entry of the traces the main loop writes. Add the plan §7 run-report test that accepts `effort`.
3. **AC-6.2:** emit `goal` (from the spec) and `risk.effective` in the prepare JSON, with a native-gate test.
4. **Spec and code fixes:**
   - treat an evidence record without `scope` from on or after `enabled_since` as targeted, or amend plan §3 R-B2 and record the decision, with a test;
   - fix the `rubric_version` CI path, with a test;
   - correct the catalogue's `security` substitution text and the README "CI's" phrasing;
   - add the N1 pass-path test.
5. Re-run QE (full) and security if the touched files require it, then `/wellforge:eval`.
