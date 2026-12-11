---
spec: 20261210
evaluated: 2026-12-11
rubric: default-v4
revision: "ae1945427fae67e165eea61454a6c7d15a45b2e1"
environment: "2.80.0/default-v4"
policy: evidence-v1
score: 81.8
verdict: PASS
---
# Eval report: Factory performance and workflow optimization (WF-024)

Previous evaluations:
- FAIL 62.7 at `76506ef` (commit `89864c0`; trace `20261210T191742-eval-76506ef`);
- FAIL 78.2 at `b1d1710` (commit `ae63e05`; trace `20261210T200242-eval-b1d1710`).

This report supersedes both. Git keeps them in history.

Rubric: `gates/configs/eval-rubric.yml`, the first hit in the resolution order, `version: default-v4`. It is byte-identical to `wellforge-plugin/config/eval-rubric.yml` (`cmp`). No `eval.md` override exists, and there is no `mutation.json`.
Candidate: the code at `ae19454`. HEAD `e0e04d6` differs only in `qe-report.md`:
- `git diff --stat ae19454 HEAD` lists that one file;
- `git diff --quiet ae19454 HEAD -- . ':!specs/20261210-factory-performance/qe-report.md'` reports no other difference;
- the tree is clean.

`qe-report.md` is an own-output class under evidence-v1.
Environment: plugin 2.80.0. Tier: production. Risk: critical (declared, derived and effective, per `forge-state.py --json`, policy risk-v2). Profile: full.

Verification evidence:
- **CI run 48743483900**, which I confirmed myself with `gh run view`:
  - headSha ae19454, conclusion success, 60 jobs: 57 success and 3 skipped;
  - the skipped jobs are Homebrew formula (advisory), prompt evals (paid, optional) and release guard (tag-only);
  - these required jobs succeeded: both forgeworker real-Docker jobs, adapter smoke (codex), generated-gates (go-service) and the root-level render check.
- **Earlier CI failures**, which I also confirmed:
  - 888b7ad (run 48666978239) failed only `generated-gates (go-service)`. The log shows govulncheck "Vulnerability #1: GO-2026-7052 … Fixed in net/http/internal/http2@go1.27.5" and "#2: GO-2026-7038 … encoding/json@go1.27.5".
  - 14b2f70 (run 48741887539) failed only the root-level render check.
- **QE:** PASS 28/28 at ae19454 (`qe-report.md`, trace `20261211T082858-qe-ae19454`, scope full). The spec has 28 ACs (`grep -c '^- AC-'`).
- **Security:** PASS at ae19454 (trace `20261211T081745-security-ae19454`). `forge-state.py --json` reports both verdicts as applicable at ae19454.
- **Focused suites, re-run by me at the code-identical HEAD:**

  | Suite | Result |
  |---|---|
  | context-pack | 24/0 |
  | native-gate | 130/0 (+4) |
  | forge-state | 398/0 (+7) |
  | run-report | 71/0 |
  | evidence-replay | 224/0 |
  | security-triggers | 73/0 |
  | workflow | 1024/0 (+13) |
  | post-spec-guard | 175/0 |

- **slop-check:** `slop-check --diff-base ced58f3 site/index.html` reports "no signs in 1 file(s)".
- **Codex mirror:** the Codex copy of `native-gate.py` is byte-identical to the plugin copy.
- **Benchmark spot-checks:**
  - `t2-E.analysis.json` gives 6.5 min, 796,015 tokens and $2.54, which match benchmark.md;
  - in harness.py, `state["wall"]` sums only subprocess time (l.290), and the responder sends the constant `REPLY` (l.81, l.350) with no wait.

test_quality is judged by reading the tests; it has no mutation evidence behind it.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 28 ACs met. AC-5.1 (amended) is now fully evidenced:<br>- benchmark.md lists all 8 executed runs by classification;<br>- it has an explicit "Deliberately omitted" table, each cell with its operator decision;<br>- it defines Wall as zero-wait, which harness.py l.290/l.350 confirms;<br>- it states "not completed" for the A/B/C matrix and "missed" for the token target.<br>Evidence is still thin for two:<br>- AC-4.5: every trace records `model`/`effort` as `"unknown"`. The main-loop path is prose-enforced (implement.md:267), not code.<br>- AC-5.1: a documentation AC whose evidence is a record, not a test. |
| Spec fidelity | 20 | 4 | 3 | 16.0 | Both drifts that held this at 3 are resolved:<br>- plan §6.1 *Amendments* records the four operator decisions beside an unchanged §6, and AC-5.1 keeps its original wording. The stop was recorded at the time (benchmark.md:3 at b1d1710).<br>- the native ADR Decision now points at plan §11 and risk-policy.yml.<br>Residuals, trivial and documented:<br>- plan §11 *Gate* says mandatory checks come from "the compiled plan". forge-state.py:1269-1280 reads the definition, as decisions.md T11–T14 records.<br>- `tests: unmodelled` is catalogue-required and blocks nothing.<br>- the Go pin exception is outside the feature but operator-authorized and CI-forced. |
| Test quality | 20 | 4 | 3 | 16.0 | New tests would catch regressions:<br>- `rubric_version` resolution order, quote/comment stripping, first-found-without-version → None, none anywhere → None, and the eval environment (forge-state.test.py:1303-1330);<br>- empty `## Goal` → title, no title + Goal accepted, no goal → refused with no base (native-gate.test.py:618-640);<br>- full-profile `tests` policy-missing and non-blocking (workflow.test.py:472-491).<br>Still missing: the declared-standard, low-footprint `risk.effective` case. A `risk_now = footprint_risk` mutant (native-gate.py:375) survives test l.609-610. No mutation evidence. |
| Code quality | 15 | 4 | 3 | 12.0 | The `spec_goal` empty-section bug is fixed (native-gate.py:94-98, lookahead to the next heading).<br>Nits remain:<br>- forge-state.py is 1,991 lines;<br>- the `.forge/**` "trace" class (evidence-policy.yml:27-28) also covers `.forge/` policy files;<br>- the new goal regex ends at a `#` line inside a fenced block;<br>- the ADR Context cites `benchmark/t2-summary.md`; the file is at `benchmark/results/t2-summary.md`. |
| Design fidelity | 15 | N/A | 3 | — | No design.md; excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | The only UI file is `site/index.html`, not touched since b1d1710. `slop-check --diff-base ced58f3` reports no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | The traces show the right order after eval FAIL b1d1710 (`escalated`):<br>- the remediation a117268, then security a117268;<br>- QE FAIL a117268 (`escalated`), then the fix 888b7ad, then security 888b7ad;<br>- the CI failure, then the Go exception, then security 14b2f70;<br>- the CI root-render failure, then revert and re-apply (no force-push), then security ae19454, then QE PASS ae19454, with CI green at the same sha.<br>All 3 extensions are recorded in `fix_rounds.extensions`.<br>Gaps:<br>- no T1–T15 traces;<br>- the security runs since b1d1710 are deltas chained on a full review but recorded as `scope: full`, and three of them took 9–12 s;<br>- QE at ae19454 carried the AC→test mapping forward without re-reading it. |
| **Total** | | | | **90.0 / 110 → 81.8/100** | |

**Verdict: PASS.** The score is 81.8, at or above the `pass_score` of 80. Every applicable dimension meets its floor (`ac_satisfaction` 4/4, `spec_fidelity` 4/3, `test_quality` 4/3, `code_quality` 4/3, `ui_craft` 5/2, `trajectory` 4/2). The margin comes from spec fidelity moving from 3 to 4. At 3 the total would be 78.2.

## Findings

### Remediation mapping (decisions.md "eval remediation 2"), checked independently

| Item | Met? | Evidence |
|---|---|---|
| Benchmark scope | Yes | Plan §6.1 (plan.md:178-210) adds a decision table at 09:20, 11:16, 12:52 and 15:31Z and leaves §6 unchanged. AC-5.1 is amended and keeps its original wording verbatim (spec.md:101-116). benchmark.md adds the zero-wait definition, an omitted-cells table, the D/E additions and "not completed". The stop was recorded at the time, not invented afterwards: benchmark.md:3 at b1d1710 says "The operator stopped the benchmark after T2-E", and t2-summary.md shows C and D run in sequence from 11:22Z, after the 11:16 decision. T9 was re-synced (tasks.md:51-53). |
| Native ADR (AC-4.3) | Yes | The Decision section now names plan §11 (the anchor resolves to plan.md:246) and `risk-policy.yml` as normative, and says "Where it and the plan differ, the plan wins". The plan §4 amendment pointer is at plan.md:133-137. Residual: the Consequences section still lists the critical paths that risk-policy.yml defines. |
| `tests: unmodelled` | Yes | workflow.test.py:472-491 shows that dropping it fails `policy-missing`, that the compiled gate is `unmodelled` and blocks nothing, and that the native gate keeps it `blocking`. |
| Goal validation | Yes | There is no title requirement. An empty Goal no longer borrows `## User stories`. A spec with no goal is refused and gets no base. All of these are tested through the real CLI. |
| rubric_version tests | Yes | There are 7 assertions. The one that would have caught the b1d1710-era path defect is "CI's .wellforge-gates/ checkout before the bundled copy". |
| Trace corrections | Yes | The six traces since 16:15Z carry `timing_source` and a `corrections[]` entry with the previous values. The 76506ef eval's `effort: "full"` now reads `unknown`, with the old value kept. |
| `risk.effective` direction test | **No** | This gap was named last time and is not in the mapping. It is still open (see Test quality). |

### Separate item: external Go security maintenance exception

The exception is justified and contained.
- **Cause.** CI at 888b7ad failed only `generated-gates (go-service)` on GO-2026-7052 and GO-2026-7038, both "Fixed in … go1.27.5" (run 48666978239 log). The cause is external: the advisory database moved.
- **Diff.** `git diff 888b7ad ae19454 -- . ':!specs'` is exactly five `1.27.4 → 1.27.5` pins (three template files, two eval-fixture files) plus the TEMPLATE-MIGRATIONS v1.1.3 entry. No dependency, suppression or check line changed.
- **Commit history.** 723d998 carries `Root-Render: changed`. Its template tree is identical to b8a4cd3's (`git diff --stat b8a4cd3 723d998 -- templates wellforge-plugin/evals` is empty). b8a4cd3 was reverted (ff0c5ab), not force-pushed.
- **Necessity.** AC-5.2 (gates green) needs it.
- **Effect on scoring.** It is outside WF-024's scope and changes none of its behavior. I treat it as documented, authorized, non-feature scope, not as drift.
- **Unconfirmed.** I did not re-run the local go-service verification (`/private/tmp/claude-501/wf024-go/verify.log`). CI's generated-gates (go-service) success at ae19454 is the independent evidence.

### AC satisfaction (4, floor 4): met

**AC-5.1 (amended)** is now satisfied clause by clause:
- the executed scope: T1 × A/B/C/D, T2 × C/D/E and the T1-E smoke (`results/t1-E.smoke.json` exists);
- every run carries a classification;
- capped, failed and invalid runs are included;
- the omitted cells are listed as omitted;
- there is no claim of a completed matrix, of significance or of a met token target.

The amendment is an AC change, which is a material class under AC-1.2. The repository's record of the operator's consent to the amended text is the main loop's decisions.md entry and the spec's "amended … by operator decision" line. I accept it on three grounds:
- the underlying scope decisions are recorded at the time;
- the original wording is kept;
- it tightens what the report must disclose rather than loosening it.

I could not confirm an operator-authored approval of the wording itself.

**AC-4.5** remains thin.
- The field is now present on every trace.
- On the main-loop path it is always `unknown`, and that path is prose-enforced (implement.md:267).
- Only the native gate's `record-review --model/--effort` is code-enforced and tested.

**AC-5.1** has no test of its own beyond QE's check of the record.

So the score is 4, not 5.

### Spec fidelity (4, floor 3)

The implementation matches spec intent, and the contracts are as planned with their amendments recorded. What remains is trivial and changes no behavior:
- **Plan §11 *Gate*** says "mandatory checks from the compiled plan's blocking policy". forge-state.py:1269-1280 (`native_obligations`) reads the native definition and adds the project policy, which plan §11 does not mention.
  - decisions.md T11–T14 and Finalization record both choices.
  - Because the ADR now says "the plan wins", this stale line should be brought in line with the code.
- **ADR Consequences** still enumerates the gate's critical paths, a partial restatement of `risk-policy.yml`.
- **Additions:**
  - `tests: unmodelled` in the full definitions, catalogue-required and tested;
  - prepare refuses a spec with no goal, a fail-closed reading of "prepare resolves goal".

This is the swing dimension. At 3 the total would be 78.2 and the verdict FAIL. I scored 4 because both drifts that held it at 3 last time are fixed with evidence, and none of the residuals changes behavior.

### Test quality (4)

- Two of the three gaps named last time are closed (`rubric_version`, no-goal refusal), and the empty-Goal regression is pinned.
- Still open: prepare's `risk.effective` test uses declared `low` with a `standard` footprint (native-gate.test.py:609-610). A mutant that returns `footprint_risk` alone survives it.
- No mutation evidence.

### Code quality (4)

- The `spec_goal` defect is fixed and the refusal message names AC-6.2.
- Unchanged nits:
  - forge-state.py size (1,991 lines);
  - the `.forge/**` class wording also covers policy files;
  - the ADR Context cites a wrong path (`benchmark/t2-summary.md`; the file is under `benchmark/results/`).
- New nit: the goal regex's `^#{1,6}\s` lookahead ends the section at a `#` comment line inside a fenced code block, which falls back to the title. This fails safe.

### Trajectory (4)

- No verification was skipped. Every candidate change was followed by security, then QE and CI at the same sha. Both FAILs (eval at b1d1710, QE at a117268) are kept as `escalated` traces and commits.
- Gaps that keep it below 5:
  - the implementation-phase order (T1–T15) comes from git only;
  - the four security runs after b1d1710 are delta reviews chained on the b1d1710 review, but each records `evidence.security.scope: full`. Three of them took 9–12 s (888b7ad, 14b2f70, ae19454). That is plausible for markdown-only and pin-only deltas, but the label overstates what each run did on its own;
  - QE at ae19454 states that it carried the AC→test mapping forward from earlier passes without re-reading it.
- Fix rounds stand at 5 against a cap of 2, with all 3 extensions recorded as operator-granted.

## Recommended next step

PASS. All applicable floors are met. The spec may move to `done` via T10 (`/wellforge:done`), subject to the done gate's own deterministic checks.

Follow-ups, none blocking:
1. Bring plan §11 *Gate* in line with `native_obligations`: the definition, not the compiled plan, plus the project policy. The ADR now defers to the plan.
2. Add the declared-standard, low-footprint `risk.effective` test.
3. Fix the ADR Context evidence path (`benchmark/results/t2-summary.md`).
4. Record delta security reviews with a distinct label, or with an explicit `chained_from`, rather than `scope: full`.
5. The Go 1.27.5 pin commit 723d998 should be cherry-picked to main as decisions.md states. The v1.1.3 template release needs its own operator approval.
