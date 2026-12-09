---
spec: 20261207
evaluated: 2026-12-09
rubric: default-v4
score: 88.2
verdict: PASS
---
# Eval report: Workspace and worker isolation (WF-008)

Rubric: `gates/configs/eval-rubric.yml` (first hit in resolution order), `version: default-v4`. No `eval.md` override exists.
Candidate: code at 0376deb. Branch HEAD is c08d8ef; `git diff --stat 0376deb..HEAD` touches only `specs/.../qe-report.md`.
Tier: production. This is the re-evaluation after T17 fix round 2 (659d1c0, a1ffa36, d237866, 9e6ea54, d26a259, 0376deb).

## Verification evidence used

- **QE** (`qe-report.md`): PASS at 660ca0c (code 0376deb). This follows a QE FAIL at 6ed9321 (D3: the real-Docker suite
  still sent host requests carrying `runtime_id`/`image`). The test-only commit 0376deb closed D3.
- **Security** (`security-report.md`): PASS WITH NOTES after the round-2 re-check at 6ed9321. There are 0 critical,
  high or medium findings. The new lows L-1 and L-2 are recorded, and S-3..S-7, N-1 and N-2 stay deferred. 0376deb is
  test-only and docs, so the re-check still applies.
- **CI run 48324160305**, verified with `gh run view`:
  - Head and result: headSha `0376debe…`, conclusion success. 57 jobs passed and 3 were skipped by design.
  - Rootless job 148374573380: `forgeworker-docker: 197 passed, 0 failed`.
  - Rootful job 148374574001: `197 passed, 0 failed`.
  - Both jobs print `PYTHONDONTWRITEBYTECODE: <unset>`.
  - **CI runs only U1's autonomous branch.** The CI node profile is `autonomous_isolated` (`forgeworker-docker.test.py:449`,
    `:1743`), and the log shows only `autonomous node, authorized unrestricted -> ('capability_unavailable', None)`.
  - **The real-bridge preflight positive path ran only on Docker Desktop 28.5.1 (development-only).** QE ran it
    independently: U1 passes at 6ed9321, and the full suite is 202/0 from `git archive 0376deb`.
- **Suites I re-ran** from `git archive HEAD` with the repo `.venv` and `WF_REQUIRE_STORE=1`:

  | Suite | Result |
  |---|---|
  | `forgeworker-run` | 281/0 |
  | `-cli` | 111/0 |
  | `-preflight` | 24/0 |
  | `-backends` | 571/0 |
  | `-reconcile` | 299/0 |
  | `-qe-invocation` | 35/0 |
  | `forgeworker-adr` | 506/0 |

  The Codex mirror of `forgeworker/` and `forge-worker.py` is byte-identical (`diff -rq` is clean).
- **My spot mutants on the round-2 code** ran in a throwaway archive and were all **killed**:

  | Mutant | Result |
  |---|---|
  | `preflight_hits` counts `refused` as a hit | backends 491/3, C13 |
  | The unclassified-probe `unverifiable` branch is disabled | backends 569/2 |
  | A host `RunRequest` may carry `runtime_id`/`image` | run 279/2 |
  | `run.inspect_attempt` is ungated | cli 105/1, F15 |
  | The host-attempt `wrong_node` check in `reconcile._pre_checks` is dropped | reconcile 296/3 |
- **UI diff:** `site/index.html`, unchanged since the previous eval. `slop-check.py --diff-base 303562b` reports
  "no signs in 1 file(s)".
- **Run trace:** `.forge/runs/2026-12-09T07-00-00Z-implement-20261207-workspace-isolation.json`, schema
  `wellforge-run/v3`, gitignored. Every commit it cites (27 checked) exists on the branch.

## Accepted items

The maintainer accepted these, so they are not scored as unmet ACs: S-3..S-7, N-1, N-2, L-1, L-2, QE N1–N4, the
plans/tasks REPLACE residual, the test-only unfenced tombstone path, and refusal of pre-round-2 dev v2 databases. How
honestly they are documented is judged under spec fidelity.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 5 | 4 | 35.0 | All previous thin spots are closed. **AC-4.5 [U, D]:** C13/C14 (`forgeworker-backends` 571/0) plus U1 on a real bridge (Docker Desktop, run independently by QE: authorized → run-owned bridge, positive control 1.1.1.1:443 connected, empty PortBindings, refused without a record) and the U1 autonomous refusal in CI (both jobs 197/0). **AC-1.4:** CLI `inspect` and `node provision` exist (`forge-worker.py` `inspect` parser, `_admin`); F15 shows the CLI output equals the library output and is gated (cli 111/0; mutant M4 killed). **AC-1.3/AC-4.6 and spec "Docker is not mandatory for trusted modes":** K7–K10 (`forgeworker-run.test.py`) run, cancel, clean up and reconcile a host attempt on a node with no registered runtime and no daemon (run 281/0). **AC-3.9** meets plan 3.9 (rev): stand-in harness, with the real harness gated to 8B. **AC-16.1** requires refusal of planted components, which is tested; the `check` success path is an accepted follow-up. **AC-3.1:** the main loop's position holds on its merits (see Findings). |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | The material drift is fixed in code: host runs open no runtime (`run.py:357-366`), `RunRequest.from_data` refuses runtime/image on host (`run.py:130-136`), and README/FEATURES state "needs no Docker runtime, socket or image". The preflight contract change went to the maintainer and was approved as plan §19.5 (`plan.md:1090`) before code landed; ADR row corrected (d26a259). PLAN.md Phase 56 and a follow-up list were added (7ef59bc). **Remaining minor drift, all documented and harmless:** (1) the `HOST_IDENTITY` marker in NOT NULL runtime columns is a node-local convention, not in the plan (`backends/host.py:40-51`, decisions r2). (2) §19.5 names the autonomous refusal as (`capability_unavailable`, `unrestricted_on_autonomous`), but negotiation refuses at `policy.MATRIX` with no reason (`policy.py:61`); only `authz`/backend carry it. The U1 assertion was loosened to match (0376deb; decisions "round 2 integration"). (3) PLAN.md T17 still says "fix round 2 of 2 in progress". (4) The image-ENV position is recorded only as a decisions line, not in plan or ADR. (5) Older items as before: ADR `20261209-*` paths and the 8th ADR, `smoke-test.py` outside T16's list. |
| Test quality | 20 | 4 | 3 | 16.0 | **No `mutation.json`** (Python/stdlib, not Vitest), and QE did not run the recommended mutation pass over the post-checkpoint-1 modules, so no measured mutation score backs the final candidate. My 5 round-2 spot mutants were all killed (above). From reading: K7–K10 check behaviour (store binding rows, no `runtimes/` dir, cancel through the verified group kill, crash at two points then reconcile); C13 tests connected vs refused/timeout per target and C14 tests `error:N` → `unverifiable`; U1 has negative controls first, a positive egress control and inspection of the real daemon. **Gaps:** the U1 positive branch never runs in CI (CI nodes are autonomous); QE N1 (fake-daemon hang) and N3 (a `forgeworker-handoff` flake under load) are open; there is still no `check` success path through the real first stage. |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Round-2 code fails closed and stays idiomatic. The host fence has no continuity/epoch hook, so a Docker mutation raises `no_continuity_hook`. `Quiescer._continuity` raises `unverifiable/no_runtime` (`quiesce.py:570-572`), and `Inspector` marks daemon rows on a host attempt inconclusive (`inspector.py:107-124`). Cleanup is guarded (`if runtime is not None: runtime.close()`). There are no new dependencies and no hallucinated APIs. **Nits:** (1) The `preflight_hits` docstring still says "a connection or a refusal is an answer" (`backends/container.py:260-261`), contradicting the §19.5 code below it. (2) "No runtime" has two representations in one session: `c.runtime = HOST_IDENTITY` (duck-typed dataclass) versus `Context(runtime=None)` (`run.py:360, 381`). (3) `_gated` keeps `node_mod.load` as raise-by-side-effect (`run.py:845-850`). (4) The earlier private-attribute crossings remain. |
| Design fidelity (UI) | — | N/A | — | — | no `design.md` |
| UI craft | 10 | 5 | 2 | 10.0 | UI diff = `site/index.html` (one text paragraph, unchanged in round 2); `slop-check.py --diff-base 303562b`: no signs |
| Trajectory | 10 | 4 | 2 | 8.0 | A `wellforge-run/v3` trace now exists. It shows devops/backend-dev per task, QE and owasp-reviewer at 28ee3b4, ed9eed2, 6ed9321 and 660ca0c, the evaluator at d92d864, four drift events (two resolved by maintainer-approved amendments §19.2 and §19.5), env faults and fix rounds 2/2. All 27 cited commits exist on the branch and match the QE/security reports. **It is not a 5:** (1) The trace was reconstructed after the fact. Its note says so honestly, but it is corroborated reconstruction, not live emission, and covers only T14–T17. (2) Round 2 reached QE without the real-Docker suite run on the integrated tree, so QE FAILED at 6ed9321 (D3). The decisions claim "full real-Docker suite 202/0" (decisions §T17 round 2 preflight) did not describe that tree. (3) 0376deb is a fix after that QE FAIL while `fix_rounds.extensions` is `[]`. It is test-only and recorded as "round 2 integration", so it is not scored as unauthorized work. |
| **Total** | 110 applicable | | | **97.0 / 110 = 88.2/100** | |

**Verdict: PASS.** 88.2 is at or above pass_score 80, and every applicable dimension is at or above its floor. The
verdict holds under a stricter reading: with AC satisfaction at 4 the total is 90/110 = 81.8, which still passes.

## Findings

### AC satisfaction (5)

**The AC-3.1 position is sound.** The main loop says AC-3.1 restricts the host environment, and the image's own ENV is
not host-derived.
- Spec AC-3.1 reads "nothing else *from the host environment*".
- I1's image clause covers credentials. It is enforced by `images._check_config`, which refuses credential-like
  `Config.Env` names (`images.py:129-146`), on a digest-pinned, provenance-verified image built by the administrator
  (TCB).
- B1 checks this on a real daemon. The only non-allowlisted names a no-grant worker sees are the image's own
  (`PYTHON_SHA256`, `PYTHON_VERSION`), and they are asserted to be the image's, not the host's
  (`forgeworker-docker.test.py:956-958`).
- The grant path builds env from the allowlist plus grants in the bootstrap, so image ENV is dropped there.

The plan's shorthand "nothing else [D inside]" is the weaker text: it sits under an approved plan that also says
"`Config.Env` checked" (plan 5.3), which presumes the image carries ENV. The only shortfall is documentary, covered
under spec fidelity: no ADR or doc says that the image's non-credential ENV reaches a no-grant worker.

### Spec fidelity (4, not 5)

Five small items:
1. Update PLAN.md's T17 line, which still says round 2 is in progress.
2. Add one ADR or plan note that records the image-ENV position.
3. Either give the matrix refusal of autonomous `unrestricted` the `unrestricted_on_autonomous` reason that §19.5
   states, or note in §19.5 that only the backend and `authz` carry it.
4. Mention the `HOST_IDENTITY` marker convention in the execution-backend ADR.
5. Make the follow-up list complete (next section).

**How honestly the accepted items are documented: good, with a small gap.**
- PLAN.md's "WF-008 follow-ups" list (7ef59bc) closes last eval's gap. It now carries S-3..S-7, N-1, N-2, L-1, L-2,
  QE N1, retire observers and the `check` success path, each with a concrete fix.
- L-1 was corrected honestly: decisions §"round 2 integration" retracts the overclaim "the autonomous refusal lives in
  the CLI".
- The REPLACE residual, the tombstone path and the dev v2 refusal stay documented as before.
- **Gap:** QE N3 (the `forgeworker-handoff` flake under load) and N4 (`check-all` hides failing lines) appear only in
  `qe-report.md`, not in the PLAN.md list. That list says it was taken from `qe-report.md`, so it should include them.

### Test quality (4)

To reach 5:
- QE runs a measured mutation pass over `policy`, `authz`, `credentials`, `node`, `run`, `cancel`, `handoff`,
  `workspace` and `backends/*`, with survivors triaged.
- A CI job runs a `trusted_development` node so that U1's real-bridge branch runs in CI, not only on Docker Desktop.
- N1 and N3 are made deterministic or bounded.

### Code quality (4)

- Fix the stale `preflight_hits` docstring.
- Pick one representation of "no runtime".
- Make `_gated` raise explicitly.
- Replace the private-attribute crossings with accessors.

### Trajectory (4)

For future features, emit the trace live during the run instead of reconstructing it. Before handing a round to QE,
run the real-Docker suite on the integrated tree: D3 cost one QE cycle and a post-cap integration commit.

## Recommended next step

- PASS → the spec may move to `done` once T17 is ticked.
- The items under Findings are optional polish for this feature and are already partly tracked as PLAN.md follow-ups.
- Non-optional: before the next change to this area, add QE N3/N4 to the PLAN.md list and fix the stale T17 line, so
  the record matches the state.

---

## Previous evaluation (2026-12-09, at d92d864, code ed9eed2): FAIL, 74.5/100

| Dimension | Weight | Score (/5) | Floor | Weighted | Main reason |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | AC-4.5 [D] unrun; AC-1.4 `inspect_attempt` / dev `node.provision` library-only |
| Spec fidelity / no drift | 20 | 3 | 3 | 12.0 | host backend required a registered Docker runtime (plan §4, spec deployment profiles); stale PLAN.md Phase 56 |
| Test quality | 20 | 4 | 3 | 16.0 | no mutation evidence for the final candidate; no real-bridge preflight |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | private-attribute crossings; raise-by-side-effect in `run.reconcile`; `close_stdin` swallows `OSError` |
| Design fidelity (UI) | — | N/A | — | — | no `design.md` |
| UI craft | 10 | 5 | 2 | 10.0 | slop-check clean |
| Trajectory | 10 | 2 | 2 | 4.0 | no run trace (neutral) |
| **Total** | 110 applicable | | | **82.0 / 110 = 74.5/100** | below pass_score 80 |
