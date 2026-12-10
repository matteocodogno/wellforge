# T2-E (greeting endpoint, native profile) against T2-D and T2-C, 2026-12-10

**Setup.** T2-E used the same starting tree as C and D (hono-react@ced58f3 generated). The goal
text, primary model (opus, default effort), operator simulation ("Approved. Continue.") and
held-out checks were also the same (8 vitest cases; residual vitest, tsc and biome).

**What changed for E.**
- The plugin at branch HEAD (acaf51f), run as `/wellforge:orchestrate --profile native`.
- The upfront operator authorization in the same form as C's (native profile, production rigor).
- Bench-local betterleaks 1.9.0 and semgrep 1.173.0 on PATH.
- registry.npmjs.org as the only allowed network domain.

**Run.** Sequential, 14:40:08–14:46:39Z, run 8 of 16.

**Risk policy per arm.** C and D ran under **risk-v1**; E ran under **risk-v2**. Re-assessed
under risk-v2:
- D's diff is **standard**: route surfaces only, no critical content.
- C's diff would be **critical** by content: a test identifier `secret200` and ADR prose that
  mentions "session" and "cookies". `critical_content` is deliberately broad; see the debt
  section.

**One-off environment setup, outside any run.** Pinned tool install: 2 s for betterleaks and
14 s for the semgrep venv. Its integrity was verified against the release checksums.

## The requested feature

This is turn 1: up to the gate-accepted close. The follow-up is separated below.

| | T2-E (native) | T2-D (native Claude Code) | T2-C (full, WF-024) |
|---|---|---|---|
| Outcome | **Accepted** by the native gate: 10/10 mandatory checks, review PASS, risk standard; feature closed `done` | Committed and reviewed. No gate exists, so it was never accepted | QE **BLOCKED**, left in progress: incomplete |
| Held-out acceptance / residual | PASS / none | PASS / none | PASS / none |
| First correct implementation | **1.7 min** (06907fa) | 1.7 min | 16.4 min |
| Reviewed delivery (review recorded) | 2.7 min | 1.7 min | not reached |
| Fully gate-accepted | **3.0 min** (verify exit 0); closed 3.5 min | n/a | not reached |
| Turn wall time | 3.8 min | 2.0 min | 20.5 min |
| Tokens (input-equivalent) | **0.50M** (opus 0.44M, sonnet 0.05M) | 0.16M | 2.75M |
| API-list-price equivalent (not billed) | **$1.74** | $0.65 | $5.82 |
| Operator interventions | 0 for the feature (the envelope covered spec approval) | 1 (plan approval) | 1 real, asked twice |
| Agents | 1: `reviewer` (sonnet, separate context) | 1: general-purpose reviewer (opus) | 9 |
| Review findings | 0 blocking; 5 OWASP risks named; notes only | notes only | owasp PASS, QE probes |
| Production / test code | +60 / +88 | +56 / +62 | +91 / +364 |
| Human-readable artefacts | spec 76 + decisions 14 = **90 lines** | 0 | ~950 lines |
| Machine artefacts | gate traces (~680 lines of JSON, 4 files) | 0 | traces 64 |
| Mandatory verification | **7.9 s** wall for the gate's 10 checks, plus ~1 s readiness at prepare and ~1.0 min for the reviewer agent | ~1.4 min (tests + reviewer) | 4.7 min |
| Discretionary verification | 0 | included above | 0 |
| Mutation | not run: advisory at native standard; no repository requirement (the base has no CI) | not run | blocked |

### Gate check durations

Verify, run 20261210T144306: commit-lint 0, coverage 0.9, cve-audit 0.4, linear-history 0,
lint 0.2, sast-high 2.0, secret-scan 0.2, tests 0.8, typecheck 1.3, sast 0 (the same run as
sast-high). All 10 are mandatory, and all passed.

## Identical external security checks

These are applied by the harness after each run, read-only (`harness.py security`), using the
gate's own commands verbatim. D's output was reused; its implementation was not re-run.

| Check | T2-D (6fd836a) | T2-E (71b0b58) |
|---|---|---|
| secret scan: betterleaks 1.9.0, full history, gate config | pass (0.4 s) | pass (0.1 s) |
| SAST: semgrep 1.173.0, pinned local WellForge rules, ERROR severity | pass (2.3 s, 21 files) | pass (1.4 s) |
| dependency audit: `pnpm audit --prod --audit-level high`, registry.npmjs.org | pass (0.5 s; 1 moderate, below the high threshold, from the base) | pass (0.5 s) |

Deviation recorded in both: CI's semgrep also runs the `p/typescript` registry pack. It is not
fetched locally.

## Comparable work against verification overhead

The comparable implementation work is the same. Both reach first-correct at 1.7 min, with
similar code: E has +4 prod lines and +26 test lines.

E's extra cost buys three things:
- a short machine-readable spec with ACs and a footprint;
- one independent review with AC→proof and OWASP coverage;
- the deterministic gate.

The gate itself costs seconds (7.9 s). The overhead is model time and tokens in the main loop:
reading the native pipeline prose, writing the spec, driving prepare, record-review and verify,
and closing.

Against D:
- time to gate acceptance is **1.8×** (3.0 against 1.7 min, D's unverified delivery);
- turn time is **1.9×**;
- tokens are **3.1×**;
- cost is **2.7×**.

The time target (≤1.5–2×) is met. The token target is **not** met.

Against C, E is:
- 5.4× faster to accepted delivery (C never reached it);
- 5.5× fewer tokens;
- 3.3× cheaper.

## Not comparable: the follow-up (3.8 to 6.5 min)

E ended turn 1 by offering an optional follow-up: pin a 400 for repeated `name` values, and
correct a decisions note. The harness's fixed "Approved. Continue." reply accepted it, so the
agent ran a second native feature (spec, prepare, a test-only change, review, verify, close).

| | |
|---|---|
| Added | +0.30M tokens, +$0.80, +2.7 min, +4 test lines |
| Run totals | 0.80M tokens, $2.54, 6.5 min |

This is operator-simulation behaviour, not part of the requested feature. It is reported, not
hidden.

It also surfaced a real defect: a closed native feature was re-judged against HEAD, so later
work read as out-of-scope and stale. This is fixed in forge-state (a closed feature is judged at
its close commit), with regression tests.

### Finalization: where the follow-up came from, and the corrections

Both causes contributed:
- **The responder.** It answered any question with "Approved. Continue.", including an offer of
  new work after the feature was closed.
- **The product.** The native pipeline had no terminal step. It allowed ending on an offer of
  new work and treated a bare "continue" as authorization to start it.

Corrections:
- **Product.** `orchestrate.md` native step 6: the outcome ends the run. Follow-ups are
  suggestions; a new objective needs a new authorized invocation. Pinned by `workflow-prose`
  K10.
- **Harness.** The harness does not answer once a feature spec in the run repo is
  `status: done` (`closed_feature`).
- **Record.** The record above is preserved unchanged, including the follow-up's tokens.

| Time point (T2-E) | min |
|---|---|
| Gate acceptance (verify exit 0) | 3.0 |
| Feature closed (`done`) | 3.5 |
| Requested-feature turn ended | 3.8 |
| Workflow actually terminated (after the unauthorized follow-up) | 6.5 |

**SAST ruleset, stated exactly.** T2-E's gate ran `gates/configs/semgrep/wellforge.yml` only. CI
also runs `p/typescript`, so that `sast-high`/`sast` pass is **not** equivalent to CI's gate.
Under the corrected policy (CI's exact rulesets, blocked when the pack cannot be fetched) and
E's network allowlist (registry.npmjs.org only), the check would have been blocked. T2-E's
outcome would then have been **incomplete**, not accepted. The time and token measurements
stand; the "accepted" label holds only under the verification-commands-v1 local ruleset.

## Not established by this run

- Held-out tests show functional equivalence on one low-risk feature, not equivalent guarantees.
- One run per arm, so there is no variance estimate.
- The token overhead is measured on a 60-line feature. It is mostly fixed per feature, so its
  ratio should fall on larger work, but that is not measured here.
