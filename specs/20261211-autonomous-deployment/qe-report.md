# QE report: WF-008B autonomous deployment (final pre-eval revision)

- **Definition:** repo `wellforge-plugin/agents/quality-engineer.md` @ c5b90fb, plugin 2.80.0, run via general-purpose
  agent (file last changed in `f21cf4c`). The environment's `wellforge:*` 2.66.0 agents and skills were not used.
- **Measured revision:** `c5b90fb83e56aadb87ade1ae2478221667c94eb9` (detached worktree; tree clean apart from the
  untracked `.venv` symlink, this report, and a `security-report.md` written into the same worktree by another gate
  during this pass, which this pass neither wrote nor read as evidence).
- **Scope:** full. **Mode:** full (rigor production, risk critical, profile full; every row blocks).
- **Checks that could not run here (stated first):** real Linux install, systemd, real Docker and the cross-uid gateway
  cannot run on this macOS host without sudo. The product and test tree is byte-identical to 8f7c683 and differs from
  64f0cbd only by the remediation round already verified at 8f7c683; real-Linux evidence is CI run 49097659434 (head
  64f0cbd), re-read directly. No CI exists on c5b90fb by design (see the CI row). No secret scanner or semgrep is
  installed locally and this repository's CI runs neither over its own tree, so the definition's CI-only scan rows have
  no run to read on any commit; a grep privacy scan of the diff replaces them, as in the previous passes.

## QE verdict: PASS (scope: full, measured at c5b90fb)

## Why a new run

`git diff 8f7c683 c5b90fb` touches only `specs/20261211-autonomous-deployment/tasks.md` (T11 and T12 ticked; T13 given
the canonical closing phrase "all gates green, spec status → done") and `evidence.md` (the local-suite counts refreshed,
closing O5). Under `wellforge-plugin/config/evidence-policy.yml` (evidence-v1) task text is an input to the `qe` kind, so
the 8f7c683 verdict no longer applies (`forge-state.py` confirms: "qe evidence no longer applies: ... evidence.md,
tasks.md"). This pass is the full-scope verdict bound to c5b90fb.

## History

- **QE at 64f0cbd (full): FAIL.** D1 (high: `forgesched-autonomous` "replaced socket" test unlinked the bound socket
  before binding the replacement; Linux reused the inode number and the required context `plugin hooks (...)` was red in
  CI run 49097659434), D2 (low: evidence B-1 V4 overstated the refusal order), O2 (mutants M9/M10 hung or exited
  abnormally instead of failing a named check). Everything else, including every real-Linux AC-8/AC-11 assertion of e2e
  step 13b, passed.
- **QE at 8f7c683 (full): PASS.** D1, D2 and O2 closed (each a fix of an earlier finding); S-1/S-4 security fixes
  verified with 9 killed manual mutants; check-all 137 ok, 8 standard skips, E1 (shellcheck via untrusted mise) verified
  directly. Observations O3 (AC-8 mid-attempt SIGKILL only via WF-009 s04), O4 (S4b mutant noticed without a named
  check), O5 (evidence.md local counts stale).
- **This pass (c5b90fb):** no product or test change since 8f7c683; O5 closed by the records edit.

## Checks

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Product and test tree unchanged since the last PASS | `git diff --stat 8f7c683 c5b90fb -- . ':!specs'` empty | empty; the whole diff is `tasks.md` (3 lines) and `evidence.md` (1 line) | ✓ |
| `bash scripts/check-all.sh` (local, macOS, venv Python 3.13.18, at c5b90fb) | all pass, only standard skips | 137 ok, 8 skipped (subdir-changes, real Docker, live Claude Code, subdir-release, subdir-isolation, root-render group, prompt evals, generated-gates: the 8 standard ones), 1 FAILED `shellcheck (via mise)` = environment fault E1; wall 19 min | ✓ after E1 re-run |
| shellcheck, same file set and flags as `check-all.sh:577-587` | rc 0 | shellcheck 0.11.0 (mise install, invoked directly, no `mise trust`), 55 files, `-s bash --severity=warning -f gcc`: rc=0, no findings | ✓ |
| Focused suites (local, at c5b90fb) | 0 failed | `forgesched-autonomous` 57/0; `forgenode-service` 169/0; `forgenode-secrets` 190/0; `forgeworker-runner-session` 193/0; `forgenode-layout` 121/0 (all rc 0) | ✓ |
| Task records vs evidence: T12 | done-when met by executed evidence | met: real socket across uids (CI 13b, quoted under AC-11); single-snapshot invariant B-1 V1-V4 (WF-009 regressions `forgesched-request` 552/0 in check-all, fail-before/pass-after recorded); submit through the gateway under the scheduler session exercised locally (`forgesched-autonomous`). Precision note O7 | ✓ |
| Task records vs evidence: T11 (descoped by A19) | the tick misrepresents no outcome | the title keeps "[descoped 2026-12-12, A19 ... real-host boundary acceptance FAILED and stays recorded as FAIL]"; evidence.md keeps the FAIL row unaltered; spec "Scope amendment" and plan §11 state outcomes 1, 3, 4, 6 are not pursued; no AC row claims a macOS pass. Literal done-when not met (O6) | ✓ (O6) |
| Closing task shape (`forge-state.py`) | closing task identified | `closing_status: single` (T13), engineering tasks 13/13 checked, `official_eval_ready: true`, drift none | ✓ |
| Mutation pass (definition step 1b) | per tool | ADVISORY - not run: no Vitest/Maven/Cargo/uv+pytest/go package (plain Python script suites, no `pyproject.toml`/`uv.lock`). Code byte-identical to 8f7c683, whose 9 manual mutants (M9, M10, G1, S1a-c, S4a-b) were all noticed; not re-run | ADVISORY |
| CI run 49097659434 (head 64f0cbd), paths unchanged since | evidence for real-Linux ACs | re-read with `gh run view`: 65 jobs, 61 success, 3 skipped by design, 1 failure (`plugin hooks`, D1, fixed and verified at 8f7c683); `forge-node real Linux install (systemd, systemd-creds, rootless dockerd)` success | ✓ for unchanged paths |
| CI on the final candidate (27 required contexts, strict) | all green on the PR head | merge precondition enforced by branch protection, verified by the orchestrator at merge (no run on c5b90fb or 8f7c683 by design; none triggered here) | not judged here |
| Privacy/secret scan of the `8f7c683..c5b90fb` diff (home paths, usernames, emails, tailnet ids, key shapes) | 0 hits | 0 hits | ✓ |
| Tree clean after the pass | only the report added by this pass | `git status`: untracked `.venv` (pre-existing), `security-report.md` (another gate's output), this report | ✓ |

## AC coverage

The code is byte-identical to 8f7c683; the rows below cite the executed evidence of the 8f7c683 run (mutants, local
suites) and CI run 49097659434 (64f0cbd) for real Linux, plus this pass's re-runs (check-all and the five focused
suites, all green at c5b90fb).

| AC | Evidence (executed) | Env | Result |
|---|---|---|---|
| AC-1 | check-all forgenode-bundle/-install/-cli ok (this pass); CI e2e B1 inventory, verify 0 findings, uninstall/purge; bundle digest jobs success | local + CI | ✓ |
| AC-2 | forgenode-identity ok (this pass); CI e2e identity, ops probe refused | local + CI | ✓ |
| AC-3 | forgenode-install ok (this pass); CI e2e tamper refusals | local + CI | ✓ |
| AC-4 | forgenode-service 169/0, forgenode-services ok (this pass); CI e2e retry on 75, no restart on refusal/243 | local + CI | ✓ |
| AC-5 | CI e2e survival (stated limit: the runner cannot end a real SSH login) | CI | ✓ (limit stated) |
| AC-6 | forgenode-secrets 190/0 (this pass) incl. S-4 permission-denied mapping; S4a/S4b killed at 8f7c683; doctor 243 mapping (CI) | local + CI | ✓ |
| AC-7.1 | forgenode-secrets 190/0 (this pass); CI systemd-creds round trip, leak scan 0 matches with positive control | local + CI | ✓ |
| AC-7.2 | not exercised (no published worker image), recorded as such in evidence.md, not claimed | stated | not exercised (as recorded) |
| AC-7.3 | not exercised, as the spec allows | stated | ✓ (as specified) |
| AC-7.4 | WF-008C | - | n/a |
| AC-8 | forgesched-autonomous 57/0 incl. "recovery ran first" (this pass); CI 13b: SIGKILL of the node service, `NRestarts 0 -> 1`, new socket inode, operator served again; mid-attempt SIGKILL = WF-009 s04 (CI `forgesched scenarios (Linux)` 196/0) | local + CI | ✓ with limit O3 |
| AC-9 | check-all green apart from E1 (this pass) | local | ✓ |
| AC-10 | forgenode-policy ok (this pass) | local | ✓ |
| AC-11 | forgesched-autonomous 57/0 and forgenode-service 169/0 (this pass); G1/S1a-c mutants killed at 8f7c683; CI 13b on 64f0cbd: socket `300 301 660 socket 1`, IPC dir `300 301 2750`, `ready ... target_scheduler`, listed operator ping (approver+operator)/list/reconcile served, unlisted ops member `caller_unknown`, outsider EACCES, worker-plane container: socket ABSENT | local + CI | ✓ (real-Linux re-run: required contexts on the merge PR) |
| AC-12 | forgenode-docs ok (this pass); evidence.md names the environment per AC; the macOS FAIL is retained, not re-marked; O5 counts now current | local | ✓ |
| AC-13 | forgenode-cli/-bootstrap/-limalaunch/-doctor, forgeworker-runner-session 193/0 incl. A1.4 macOS refusal (this pass); CI Linux admission | local + CI | ✓ |
| AC-14 | forgenode-runtimeid ok (this pass); CI 9b PASS (run 49009839102) | local + CI | ✓ |
| B-1 V1-V4 (T12 verifies) | forgesched-request ok in check-all (this pass); V4 wording matches `request.py` | local | ✓ |

## Verdict reasoning

Every executable row passed at c5b90fb; the only red row is the environment fault E1, re-run directly and green. The
records edit is honest (see the two task rows and O6/O7). The CI row is a merge precondition, as in the 8f7c683 pass:
**this PASS does not stand in for the merge PR's CI**; if any of the 27 required contexts is red on the PR head, the
candidate is not mergeable and this verdict does not cover it.

## Defects

None open. D1 and D2 (from 64f0cbd) stay closed; nothing new since the fix.

## Environment faults (not defects)

- **E1.** `check-all.sh` row `shellcheck (via mise)` FAILED: `mise ERROR Config files in <worktree>/mise.toml are not
  trusted`, so `mise x` refused before shellcheck ran (fresh worktree). Checked: the identical file set (55 files) and
  flags with the mise-installed shellcheck 0.11.0 invoked directly gave rc=0. `mise trust` was not run (user state).
- **E2.** In this gate worktree `.venv` is a symlink, which the `.gitignore` pattern `.venv/` (directory-only) does not
  ignore, so `forge-state.py` lists `.venv` among the paths changed since the last verdict. It is not in any commit and
  will not exist in the PR tree; it does not affect the verdict.

## Observations

- **O3 (carried):** AC-8 mid-attempt SIGKILL is exercised only by WF-009 s04 on the host backend; the node has no
  execution adapter (A21, AC-7.4). Outstanding for WF-008C.
- **O4 (carried, low, test quality):** mutant S4b is noticed only as an uncaught `PermissionError` (rc=1, no named check).
- **O5: closed.** evidence.md's local row now quotes 57/169/190 with the 64f0cbd counts alongside.
- **O6 (records, T11):** ticking a descoped task does not misrepresent an outcome here: the title carries the descope and
  the FAIL label, the FAIL evidence is unchanged, and no AC claims macOS. tasks.md has no "descoped" state and the done
  gate counts every checkbox, so the tick is the only way to record "closed by A19". The task's literal done-when ("the
  plan §5.3 and §11 outcomes are recorded") is not met for outcomes 1, 3, 4 and 6 (not pursued, per plan §11). Suggest
  annotating that done-when in the records-only commit ("closed by A19: outcome 2 FAIL and 5 recorded; 1, 3, 4, 6 not
  pursued") so it cannot be read on its own as met.
- **O7 (records precision, T12):** the done-when says "the operator-uid submit reaches the service-uid scheduler ... on
  the real socket". The real-socket cross-uid evidence (CI 13b) is ping, list and a reconcile that reaches the running
  scheduler, not a submit. This is equivalent in mechanism: `gateway.py` refuses an unlisted uid before reading the
  frame (`handle`, line 412) and authorizes before any method dispatch; a submit through the gateway under the scheduler
  session is exercised locally, and on the node every submit is refused by design (no adapter, AC-7.4/WF-008C). Not a
  defect; worth one sentence in evidence.md if the records commit is touched anyway.
- **O8 (done gate, for the orchestrator):** `forge-state.py` at c5b90fb also reports "security evidence no longer
  applies" (the same `tasks.md`/`evidence.md` text edits are inputs to the `security` kind), "no eval-report.md", and
  `problems: plan.md: missing required status` (pre-existing: plan.md has no `status` in its frontmatter at 8f7c683
  either). The security evidence must be re-bound to this revision before the done gate can pass.

## Blocked

None. The final-candidate CI row is a merge precondition enforced by branch protection, verified by the orchestrator at
merge.

## Security

The owasp-reviewer pass ran at 64f0cbd (PASS WITH NOTES, 4 low; S-1/S-4 fixed and verified at 8f7c683). No code changed
since; no further owasp-reviewer review of code is recommended, but its evidence record must be re-bound to c5b90fb (O8).

## Tests added

None (no edits to test or product code were authorized for this gate).
