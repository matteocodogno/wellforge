---
spec: 20261207
evaluated: 2026-12-09
rubric: default-v4
score: 74.5
verdict: FAIL
---
# Eval report: Workspace and worker isolation (WF-008)

Rubric: `gates/configs/eval-rubric.yml` (first hit in resolution order), `version: default-v4`. No `eval.md` override exists.
Candidate: code at ed9eed2 (branch HEAD d92d864; `git log ed9eed2..HEAD` touches only `specs/.../qe-report.md` and
`security-report.md`). Tier: production.

Verification evidence used:
- QE `qe-report.md`: PASS at ed9eed2 (fix round 1), with the original FAIL at 28ee3b4 kept below it.
- Security `security-report.md`: PASS WITH NOTES (S-1 and S-2 closed; N-1 and N-2 are new lows).
- CI run 48300847398, verified with `gh run view`: headSha ed9eed29, conclusion success, 57 jobs green and 3 skipped by
  design. Rootless job 148292420559: Docker 29.10.1, `forgeworker-docker: 193 passed, 0 failed`. Rootful job
  148292420487: Docker 28.0.4, 193 passed, 0 failed. Both logs print provenance with `PYTHONDONTWRITEBYTECODE: <unset>`.
- I re-ran three suites myself at d92d864: `forgeworker-qe-invocation` 35/0, `forgeworker-policy` 189/0 and
  `forgeworker-credentials` 556/0.
- `slop-check.py --diff-base 303562b` reported "no signs in 1 file(s)".

Accepted by the maintainer as non-blocking, so not scored as unmet ACs: S-3 to S-7, N-1, N-2, QE N1, the plans/tasks
REPLACE residual, the test-only unfenced tombstone path, and refusal of pre-round-2 dev v2 databases. How honestly they
are documented is judged under spec fidelity.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | Every plan §12 AC is mapped in QE's per-AC table with an executed check. Real behaviour comes from CI 48300847398, sections A1–M1 (e.g. C1 cross-run attacker, F1/F2 reachability with positive controls, G1/G2 termination uncertainty and crash convergence, K1 0/1/20/21/100, H1–H3 handoff). D1/D2 are fixed and pinned by `forgeworker-qe-invocation.test.py` (35/0, re-run by me). Thin spots: AC-4.5's [D] half was never run (decisions T14: "the unrestricted preflight against a real bridge was not run"). AC-1.4 parity has two library-only operations (`inspect_attempt`, dev `node.provision`; QE N5). AC-3.9 uses only the stand-in harness. AC-16.1's success path is untested outside a protected install. AC-15.3 CLI reaches only `attested_loss`. |
| Spec fidelity / no drift | 20 | 3 | 3 | 12.0 | Plan amendments §19–§19.4 are approved and the code follows them (`node.gate` node.py:577-587, `provision` downgrade guard node.py:455-467). **Drift:** the `host` backend needs a registered Docker runtime. `run.open_session` opens `runtime_mod.Runtime.open` unconditionally (run.py:346). The plan says otherwise: §4 marks host "Runtime registration: n/a", and the spec says "Docker is not mandatory for interactive or trusted modes". This is documented (decisions T13a, ADR execution-backend-abstraction:132) but labelled "follow-up candidate", not raised as drift for approval, and missing from PLAN.md/README limitations. Lesser drift: docs/plans/PLAN.md Phase 56 still shows T15 ◐ and T16–T17 ☐ although T15/T16 are ticked. ADR paths are `20261209-*` instead of plan §18 `20261207-*`, plus an extra 8th ADR. `adapters/smoke-test.py` was edited outside T16's touch list. On the non-bootstrap path, image `Config.Env` names reach the worker (CI log "worker env seen: GPG_KEY, PYTHON_SHA256, …"), against plan AC-3.1 "nothing else". All of this is documented in decisions.md. |
| Test quality | 20 | 4 | 3 | 16.0 | **No `mutation.json`** (Python/stdlib, not Vitest), so this score has no measured mutation run behind it for the final candidate. Independent mutation exists only for checkpoint 1: QE 14/14 spot mutants plus the 232-mutant T2 harness (qe-report-checkpoint1-r0:20-21) and r2 N1–N5 mutants (r2:17-23). For T3 and T8–T16, mutant counts are author self-reports and are not credited. From reading the tests: adversarial and behavioural throughout (fake Engine API with withheld, late and reset responses; real crash points; released v1 client; direct SQL), the real-Docker suite verifies from inside the container with positive controls, and QE confirmed the D1/D2 test fails on unfixed code. Gaps: no real-bridge `unrestricted` preflight; no `check` success path through the real first stage; QE N1 hang in the fake daemon (no bounded `recv`); host-backend tests left child processes behind (qe-report "Environment faults"). |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Stdlib only, no hallucinated APIs, fail-closed handling with a closed error set (`errors.py`), descriptor-based fs, `may_execute` before the first byte. Broad `except BaseException` blocks are cleanup-and-reraise (e.g. fence.py:617-627, dockerapi.py:665-670). Nits: cross-module private access (`prepared._payload()` credentials.py:353,429 and host.py:127; `_before_send` policy.py:163; `obligations._INSPECTOR` inspector.py:172). `run.reconcile` calls `node_mod.load` only to make it raise when `gate` found no node (run.py:836-837), which is control flow by side effect. `close_stdin` swallows `OSError` (dockerapi.py:1242-1248; QE N1). Lines are very long and dense. |
| Design fidelity (UI) | — | N/A | — | — | no `design.md` |
| UI craft | 10 | 5 | 2 | 10.0 | UI diff = `site/index.html` (one text paragraph). `slop-check.py --diff-base 303562b`: no signs |
| Trajectory | 10 | 2 | 2 | 4.0 | No `.forge/runs/*.json` trace exists for this feature (checked the worktree, the main checkout and the git common dir), so the rubric note sets neutral 2. Git history would support more: 107 ordered commits, QE and security at checkpoint 1 (35dc1b5, 01f522d, a06eafb) and at T17 (9f055a9, ffc0372, d92d864). Process blemishes: T15/T16 work landed before their dep T14 was ticked (parallelism the maintainer authorised), and an agent used a bare `git stash` (decisions "Fix"). |
| **Total** | 110 applicable | | | **82.0 / 110 = 74.5/100** | |

**Verdict: FAIL.** 74.5 is below pass_score 80. No dimension is under its floor: AC satisfaction and spec fidelity are
exactly at floor.

## Findings

- **AC satisfaction (4, not 5).** Every AC is met. It is not 5 because a few have one leg only:
  - AC-4.5 (rev) names [U, D] verification. The `unrestricted` preflight (§11 probe list, `unrestricted_unsafe_host`) is
    only unit-tested; no real-daemon run exists (decisions T14).
  - AC-1.4 says the CLI and library expose the same operations, but `inspect_attempt` and trusted-development
    `node.provision` are library-only.
  - AC-3.9 is satisfied with the stand-in harness only. WF-008's part is legitimately that, so this is evidence, not a
    gap.

  Adding a real-bridge preflight case to `forgeworker-docker.test.py` and CLI entries for the two library-only
  operations would raise this to 5.
- **Spec fidelity (3, at floor).**
  - The host-backend Docker dependency contradicts plan §4 and the spec's deployment-profile text. It is documented,
    but nobody escalated it for approval. To move to 4+, either make host runs work without a registered runtime
    (obligations bound to a host pseudo-runtime), or have the maintainer approve an amendment and list it under PLAN.md
    "Known limitations" and README.
  - Update PLAN.md Phase 56 (T15 ☑, T16 ☑, T17 state), which is stale against tasks.md.
  - Note the image-env pass-through on the non-bootstrap path as an amendment to plan AC-3.1.
- **Test quality (4).** There is no mutation evidence for the final candidate. To support a 5, QE needs to run a
  mutation pass over `policy.py`, `authz.py`, `credentials.py`, `node.py`, `run.py`, `cancel.py`, `handoff.py`,
  `workspace.py` and `backends/*`, with survivors triaged, and close the two untested behaviours above.
- **Code quality (4).** Minor:
  - Replace the private-attribute crossings with small public accessors.
  - Make `run.reconcile` raise explicitly when no `node.json` exists, instead of calling `load` for its exception.
  - Record, rather than swallow, the `close_stdin` `OSError`. This is also QE's suggestion for N1.
- **Trajectory (2).** This score is structural: the rubric pins it at neutral 2 when no run trace exists. Git history
  shows a sound, verified trajectory, but a run trace is the only evidence the rubric accepts for 4–5. A trace written
  now would have to reflect real events; it must not be reconstructed to raise the score.
- **How honestly the accepted non-blocking items are documented: good, with one gap.**
  - QE N1 is in plan §19.1 and qe-report.
  - The plans/tasks REPLACE residual is in decisions r2 and in PLAN.md and plan §15 "Known limitations".
  - The test-only unfenced tombstone path is covered by decisions (checkpoint-1 approval) and QE verified it is not a
    production path (`reconcile.py:257`).
  - Pre-round-2 dev v2 refusal is in PLUGIN-MIGRATIONS (`dev_schema_outdated`).
  - S-3 to S-7, N-1 and N-2 are recorded with concrete follow-ups, but only in security-report.md and decisions.md.
    They are not filed in PLAN.md's deferred/follow-up list, so they could be lost once the spec is done.

## Recommended next step

- FAIL → do not move the spec to `done` yet; T17 stays open. Route back through `/wellforge:implement` with these targets.
  1. Spec drift: resolve the `host`-backend Docker dependency by code or by an approved amendment, and update PLAN.md
     Phase 56 status and limitations. Add the S-3..S-7 and N-1/N-2 follow-ups to the backlog.
  2. AC evidence: add a real-daemon `unrestricted` preflight case (AC-4.5 [D]) and CLI parity for `inspect_attempt`
     and dev node provisioning (AC-1.4).
  3. Test evidence: a QE mutation pass over the post-checkpoint-1 modules with survivors triaged.
  4. Code nits as listed under Findings (optional for the score).

  Each step is sized against the 80 threshold (88/110 weighted). Step 1 alone takes spec fidelity to 4, giving 86/110 = 78.2.
  Steps 1 and 2 give 93/110 = 84.5. Steps 1 and 3 give 90/110 = 81.8.
