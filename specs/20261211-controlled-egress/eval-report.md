---
spec: 20261211
evaluated: 2026-12-27
rubric: default-v4
rubric_path: gates/configs/eval-rubric.yml
revision: 82eb908 (product-identical to 429cf50 and e24d28c; base 93e4945)
score: 76.4
verdict: FAIL
---
# Eval report: WF-008C Controlled Egress

Rubric: `gates/configs/eval-rubric.yml` (first hit in the resolution order), `version: default-v4`, `pass_score: 80`.
No `specs/20261211-controlled-egress/eval.md` override exists. `design_fidelity` is N/A because there is no `design.md`.
`ui_craft` applies because the diff touches `site/index.html` (one line). The total is normalised over 110 weight points
(35+20+20+15+10+10).

Verified before scoring:
- `git diff --stat 98a3075 82eb908` lists only `specs/` files (integration.md, qe-report.md, security-report.md, tasks.md).
- `git diff --stat 429cf50..HEAD -- wellforge-plugin adapters` is empty, and so is `git diff e24d28c..HEAD` outside `specs/`.
- The local full check-all on e24d28c (`check-e24d28c.log`) ends with "all run checks passed, 4 skipped". The skips are
  real-Docker, live Claude Code, prompt evals and generated-gates. `forgeworker-egress`, `forgenode-egress` and
  `forgenode-egressguard` all show ok.
- CI run 51396241879 on 429cf50 (read-only `gh run view`): success, 68 jobs (65 success, 3 skipped). The jobs include
  both real-Docker jobs (rootful and rootless), the WF-008C arm64 integration job, the real Linux install job and the
  installed-artifact acceptance job.
- The final protected-PR CI run has not happened yet. It is **pending, not passed** (QE marks its rows BLOCKED).

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 24 ACs met (qe-report.md AC map, 24/24). AC-3.x: `forgeworker-egress.test.py` E5-E10 corpus plus 24 relay mutants, all killed. AC-4.x/5.2: `forgeworker-docker.test.py` X1-X7 on the real daemon (CI 51396241879; G1 window B `evidence-wfg1-ac1bf38d.txt`: x-egress 108/0, g-crash 23/0). AC-5.1: X8/X9. AC-6.1: `evidence-wfg1-9ceff098.txt` (PASS=114 FAIL=0; relay allowed only `api.anthropic.com:443`; model `claude-haiku-5-5` only; D7-6 nothing left). AC-6.2: K1-K8 in window A `evidence-wfg1-96e8106e.txt` (K3/K6a lines). Thin: AC-5.3 (see Findings). |
| Spec fidelity | 20 | 3 | 3 | 12.0 | The intent holds: the relay contract is as planned (`egress_relay.py` matches plan §3/§4). But the drift is not minor, and spec.md describes it only in part: the Goal still says "uses no privileged component" (spec.md:35) while a root nftables guard (`forgenode/egressguard.py`, 1292 lines) is now a hard node dependency; the non-goal "Any change to WF-008B's installer" (spec.md:209) is unamended while `forgenode/install.py` grew by 260 lines; AC-1.2 still says the catalogue is in the "node state directory" (spec.md:73) while the code reads root-owned `/etc/wellforge` (`egress.py` `CATALOGUE_DIR`, I1); an unrelated Spring template bump (f5b9ef0) is on the branch. Each change is operator-authorized and recorded in decisions.md D1 and integration.md §7.56-§7.64. |
| Test quality | 20 | 4 | 3 | 16.0 | The relay tests are strong: an adversarial corpus (obs-fold, 33 headers, `0443`, userinfo, punycode, SSLv3, ECH, duplicate extensions, rebinding counter, mixed answers) and 24 single-line mutants, each required killed (`forgeworker-egress.test.py:663-701`). Real-daemon X1-X9 and the installed-node G1 judges carry their own negative controls and mutants. There is no mutation.json: the suites are bespoke harnesses, not Vitest, and QE marked the mutation row "ADVISORY, not run". This score has no measured mutation evidence behind it and rests on reading the tests. Gaps listed in Findings. |
| Code quality | 15 | 4 | 3 | 12.0 | Stdlib only, no invented APIs. Strict, bounded parsing and fail-closed defaults (`egress.py` strict catalogue, `O_NOFOLLOW`, nlink, owner and mode checks; `container.py` `judge_ready` checks uid, caps, nnp, seccomp, read-only root, limits and ttl). Lifecycle errors discard partial resources. Nits: the relay header regex is looser than plan §3 (`_HEADER` allows tabs and trailing spaces in values); late-found defects show some "looks-right" code (the shadowed `_marked` helper raised TypeError and failed the guard closed, §7.60; the epoch sequence collided at the 16-entry history cap, §7.60/§7.61). All were fixed with regression tests. |
| Design fidelity (UI) | 15 | N/A | 3 | — | No design.md: excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | `slop-check.py --diff-base 93e4945 --json`: scanned 1 file, 0 findings. The only UI change is one line of product copy in `site/index.html`. |
| Trajectory | 10 | 3 | 2 | 6.0 | Good discipline: QE and security ran at 4da6046 and again at 98a3075; the QE FAIL on K3 stopped closure (§7.43); every extension was operator-authorized and recorded; failed attempts are kept (§7.30, §7.32, §7.38, §7.41, §7.64.4, §7.64.7, §7.64.8). But the run traces (`.forge/runs/*controlled-egress*`) cover only the four closure-gate runs, with `started == finished`, `fix_rounds.used: 0, cap: 2, extensions: []` and `drift_events: []`. That contradicts the record of 20+ authorized remediation and product rounds, the D1 scope amendment and extended CI budgets. The spec envelope (`fix_rounds: 3`, `usd: 0`, CI at most 3 iterations) was exceeded many times over. There were procedural failures: public GHCR packages (§7.5), the N5 leak search skipped in §7.41, `d7revoke` run before `register` (§7.64.8), and an unchecked mount-id assumption (§7.64.1). |
| **Total** | | | | **84.0 / 110 = 76.4/100** | |

**Verdict: FAIL.** The weighted total is 76.4, below `pass_score` 80. No applicable dimension is below its floor:
AC satisfaction and spec fidelity are exactly at their floors.

## Findings

- **AC satisfaction (4).** Every AC is met, so this does not fail the floor. Two ACs have thin evidence:
  - **AC-5.3, cross-run isolation under `controlled-egress`.** No real-daemon or installed-node case shows a pod of run A
    failing to reach run B's relay bridge or socket volume. The X-section header in `forgeworker-docker.test.py:1832`
    claims E14, but no X case contains a two-run check. The evidence is by construction (per-run sandbox, bridge and
    tmpfs volume; X2 "the worker sees no /egress"; the pod has only `lo`) plus the shared-pod mechanism tested under
    `run-local` (F2, `forgeworker-docker.test.py:1444-1459`). K6a in window A covers credentials, not network reach.
  - **AC-6.1, the "refusal ... from the same image" element.** It is inferred from the pre-launch egress verification
    ("4 allowed of 9 logged" in `evidence-wfg1-9ceff098.txt`) and the G1 N1 phases, not from a dedicated D7 line.
    Revocation of the D7 key is console-only (qe-report debt 4). That is outside AC-6.1 but weakens the closure record.
  - **CI on HEAD is pending.** The verdict relies on product identity with 429cf50, which I verified. The `ci.yml`
    delta (six driver test steps) has not run yet.
- **Spec fidelity (3, at the floor).** The approved spec no longer describes the product:
  - **Goal and threat model.** The Goal says "uses no privileged component", and the threat model does not mention the
    guard. Security flagged the threat-model gap in §7.64.3. The only spec.md change since 1b72c2d is the non-goal line.
  - **Non-goals.** "Any change to WF-008B's installer" contradicts the guard installation and the user-manager and
    runtime-dir drop-ins (§7.64).
  - **AC-1.2 text.** It still names the node state directory. The code uses the root-owned configuration directory (I1).
  - **Scope beyond the spec.** It includes WF-008A runtime changes (epoch rotation and allocation, §7.59-§7.61) and an
    unrelated template advisory fix (f5b9ef0).

  To raise it: amend spec.md (Goal, threat model, non-goals, AC-1.2) to match decisions D1 (amended) and I1, have it
  re-approved, and move or justify the unrelated template fix.
- **Test quality (4).** There is no mutation.json, so this score has no mutation evidence behind it. Gaps:
  - AC-5.3, as above, has no cross-run controlled-egress case.
  - E9 "memory constant under a flood" is checked only as constants (`R.BUF`, `R.MAX_CONN`), not under load.
  - The guard's systemd ordering semantics are proven only by the CI driver, not by unit tests (§7.64).
  - The record shows vacuous checks that went unnoticed for a long time: `RAW.exists` had queried a route that does not
    exist since T14 (§7.2 row 8), and the `pgrep -x containerd-shim-runc-v2` checks could never match (§7.64.2). Both
    were fixed, which shows that some assertions in the driver layer were not designed to fail.
- **Code quality (4).**
  - The relay header grammar is looser than plan §3 (harmless: the values are never logged or forwarded).
  - About 50.7k added lines across 227 files, much of it G1 driver code under `scripts/tests/`, is a real maintenance
    load.
  - The late defects (helper shadowing, the epoch cap, and a stale-runtime-dir hang whose cause is still unexplained,
    qe-report debt 5) were all caught by acceptance, not by review.
- **Trajectory (3).**
  - The run traces under-report the history: zero fix rounds, no extensions, no drift events. Only the closure gates
    are traced.
  - Record inconsistency: integration.md §7.64.4 and qe-report.md cite "1858 PASS lines" for window A, but
  `evidence-wfg1-96e8106e.txt` ends with `G1 SUMMARY PASS=964 FAIL=6 BLOCKED=1 ... NOT-RUN=3`. It has 968 lines
    containing PASS. The difference is unexplained.
  - The record itself is honest and complete (failures kept, a stop on the QE FAIL), so this is not the 1 anchor.
- **Host evidence hygiene.** The four host evidence files I read (`evidence-wfg1-9ceff098.txt`,
  `evidence-wfg1-96e8106e.txt`, `evidence-wfg1-ac1bf38d.txt`, `evidence-wfg1-fd08203b.txt`) have zero matches for
  provider-key, GitHub-token or PEM shapes. I counted matches only and printed none.

## Recommended next step

FAIL. Do not set the spec to `done` and do not open the final PR on this eval. Route back through `/wellforge:implement`
(spec and records only; no product change is needed):
1. Amend `spec.md` so it describes the product: the Goal sentence on privileged components, the threat model (the guard
   and its residuals S1/AF_VSOCK), the WF-008B-installer non-goal, and the AC-1.2 catalogue location. Then get
   maintainer re-approval. The §7.39 condition, a human read of the spec.md diff, still applies.
2. Close the AC-5.3 evidence gap with a real-daemon case: two concurrent controlled-egress attempts, where pod A cannot
   reach B's relay bridge, socket volume or services. Alternatively, record an explicit operator acceptance of the
   by-construction evidence.
3. Reconcile the trajectory record: the run traces' fix-round and extension and drift fields, and the window A PASS
   count. Then re-run QE on the final commit, get the protected-PR CI run green, and re-evaluate.

With items 1-3 done, spec fidelity and trajectory would reasonably score 4. That gives a total of 81.8 under this
rubric, but only a fresh evaluation decides.
