# QE report: WF-008B autonomous deployment (QE-D3 fix, ADR amended)

- **Definition:** repo `wellforge-plugin/agents/quality-engineer.md` @ 8fda649, plugin 2.80.0, run via general-purpose
  agent (file last changed in `f21cf4c`). The environment's `wellforge:*` 2.66.0 agents and skills were not used.
- **Measured revision:** `8fda6498cab8c937892e78abe93fd46b6666f9fc` (detached worktree; tree clean apart from the
  untracked `.venv` symlink (E2), this report, and any `security-report.md` written into the same worktree by the
  concurrent security gate, which this pass neither wrote nor read as evidence).
- **Scope:** full. **Mode:** full (rigor production, risk critical, profile full; every row blocks).
- **Checks that could not run here (stated first):** real Linux install, systemd, real Docker and the cross-uid gateway
  cannot run on this macOS host without sudo; real-Linux evidence stays CI run 49097659434 (head 64f0cbd), as in the
  2615798 pass. No CI exists on 8fda649 (by design; none triggered). The full local `check-all.sh` at 8fda649 is run
  by the orchestrator in another checkout (see the check-all row); this pass did not re-run it.
- **Carried-forward evidence (stated explicitly):** `git diff --stat 2615798 8fda649` is one file,
  `docs/adr/20261211-node-deployment-and-credential-bootstrap.md` (+2 lines, 0 removed). Every product, test, spec and
  other docs byte is identical to 2615798, so the executed evidence of the 2615798 full pass (check-all, focused
  suites, mutants, CI re-read) applies to this tree unchanged and is carried forward as such; rows marked
  "(carried, 2615798)" were not re-executed in this pass. Rows whose inputs include the changed ADR (docs checks, ADR
  pins, QE-D3, forge-state) were re-executed at 8fda649.

## QE verdict: PASS (scope: full, measured at 8fda649)

QE-D3 is closed: the ADR now annotates D3 with the maintainer's amendment (original text kept, as decisions.md does)
and records it in its History. No remaining doc claims that WF-008B delivers a credential to a worker or verifies
in-worker delivery. All re-executed checks are green; no other row changed.

## History

- **QE at 64f0cbd (full): FAIL.** D1 (high, inode reuse in the "replaced socket" test on Linux), D2 (low, B-1 V4
  wording), O2 (mutants hung).
- **QE at 8f7c683 (full): PASS.** D1, D2, O2 closed; S-1/S-4 verified with 9 killed manual mutants; O3, O4, O5 raised.
- **QE at c5b90fb (full): PASS.** Records-only change; O5 closed; O6, O7, O8 raised.
- **Official eval at c5b90fb: FAIL, 65.5/100** (AC-7.2 unmet; kept as history).
- **Maintainer D3 amendment (2615798):** AC-7.2 worker delivery and in-worker verification transferred to WF-008C
  AC-6.2 / I15.
- **QE at 2615798 (full): FAIL** on one low records defect, QE-D3 (ADR D3 still claimed 7.2 delivery for WF-008B, no
  History entry); O4 and O6 closed, O9 raised; every other check green.
- **8fda649:** ADR-only fix for QE-D3 (D3 annotated, original kept; 2026-12-13 History entry).
- **This pass (8fda649, full):** QE-D3 closed; re-executed the rows touched by the ADR; the rest carried forward.

## Checks

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Diff since the last full pass is the ADR only | `git diff --stat 2615798 8fda649` = the ADR | 1 file, `docs/adr/20261211-node-deployment-and-credential-bootstrap.md`, 2 insertions, 0 deletions (D3 annotation after line 18; History line 98). `git status`: only untracked `.venv` | ✓ |
| QE-D3: ADR D3 matches decisions.md's amendment | annotated, original kept, scope matches | ADR:19 "Amended 2026-12-13 (maintainer, D3 amendment in `decisions.md`): the worker-delivery and in-worker verification part of 7.2 ... moved to WF-008C AC-6.2 / I15 ... WF-008B keeps the protected provisioning, storage, access and integrity of a slot, including the vault keeping the value for later attempts without re-reading the source. The text above is the original decision." Matches decisions.md:20-22 (D3 note) and :326-345 ("D3 amendment" section: transferred part = worker delivery and in-worker digest check to AC-6.2 / I15; retained = provisioning, storage, access, integrity, later attempts without re-reading) | ✓ (QE-D3 closed) |
| QE-D3: ADR History records the amendment | History entry present | ADR:98 "2026-12-13. D3 amended by the maintainer: AC-7.2's worker delivery and in-worker verification transferred to WF-008C (AC-6.2 / I15); WF-008B keeps provisioning, storage, access and integrity." | ✓ |
| No remaining claim that WF-008B delivers to a worker or verifies in-worker delivery (whole repo docs) | 0 unannotated claims | `grep -rn "7\.2"` and `grep -rniE "deliver... (to\|into) the (authorized\|granted)? worker\|in-worker"` over `docs/`, `README.md`, `site/`, `wellforge-plugin/`: hits are only NODE-DEPLOYMENT.md:89-91 (states the retained part and that worker delivery and the in-worker digest check are WF-008C AC-6.2), ADR:18 (original text, immediately annotated by ADR:19 as superseded), ADR:19, ADR:98, and unrelated AC-7.2/§7.2 references of other features' ADRs. Placements: spec ✓, decisions ✓, plan ✓, tasks ✓, evidence ✓, NODE-DEPLOYMENT ✓, FEATURES ✓, README ✓, site ✓, ADR ✓ (now) | ✓ |
| `forgenode-docs.test.py` (at 8fda649) | 0 failed | 44 passed, 0 failed, rc 0 | ✓ |
| `check-docs.py` (check-all's docs check, `check-all.sh:115`, at 8fda649) | rc 0 | rc 0: "docs consistent — 23 commands, 27 skills, 2 MCP servers listed; version 2.80.0 in sync" | ✓ |
| ADR pin suites (check-all rows over `docs/adr`, at 8fda649) | 0 failed | `forgerun-adr` 101/0; `forgeworker-adr` 506/0 | ✓ |
| Closing task shape and drift (`forge-state.py --feature 20261211-autonomous-deployment --json`, at 8fda649) | closing task identified, no drift, no problems | `closing_status: single` (T13), engineering 13/13, `official_eval_ready: true`, `drift.drifted: false`, `problems: []`. Done gate not yet passing, as expected before T13: eval FAIL at c5b90fb (re-eval against the amended spec required), qe/security evidence bound to c5b90fb (re-bound by this pass and the concurrent security pass) | ✓ |
| `bash scripts/check-all.sh` at 8fda649 (orchestrator's run, other checkout) | all pass, only standard skips | not finished when this report was written (started 14:48Z; last read in the `hooks` section, every row so far `ok`, 0 FAILED lines, no `rc=` yet). Carried: 2615798 run 137 ok, 8 standard skips, 1 FAILED = E1 (mise trust), shellcheck re-run directly rc 0; the tree differs only by the ADR, whose checks are re-run above | ✓ (carried, 2615798; 8fda649 run pending, its result recorded by the orchestrator) |
| Focused suites | 0 failed | `forgesched-autonomous` 57/0, `forgenode-service` 169/0, `forgenode-secrets` 190/0, `forgeworker-runner-session` 193/0, `forgenode-layout` 121/0 (carried, 2615798; inputs byte-identical); `forgenode-docs` 44/0 re-run here | ✓ |
| Amended AC-7.2 retained part (availability for later attempts, no exposure) + mutants | executed tests + mutants | `forgenode-secrets.test.py:98-129` green; S4b named FAIL; three Vault-retention mutants noticed (carried, 2615798; code and tests unchanged) | ✓ |
| Mutation pass (definition step 1b) | per tool | ADVISORY - not run: no Vitest/Maven/Cargo/uv+pytest/go package (plain Python script suites). Manual mutants in the 8f7c683 and 2615798 passes, all noticed | ADVISORY |
| CI run 49097659434 (head 64f0cbd) | evidence for real-Linux ACs | 65 jobs, 61 success, 3 skipped by design, 1 failure (`plugin hooks`, D1, fixed and verified at 8f7c683); real Linux install job success (carried, 2615798 re-read; product paths unchanged since 8f7c683) | ✓ for unchanged paths |
| CI on the final candidate (27 required contexts, strict) | all green on the PR head | merge precondition enforced by branch protection, verified by the orchestrator at merge (none triggered here) | not judged here |
| Privacy/secret scan of the `2615798..8fda649` diff (home paths, usernames, emails, tailnet ids, key shapes) | 0 hits | 0 hits | ✓ |
| Tree clean after the pass | only this report added | `git status`: untracked `.venv` (pre-existing), this report | ✓ |

## AC coverage

Product and test code byte-identical to 2615798 (and 8f7c683). Evidence per AC is the 2615798 pass's executed
evidence, carried forward for the identical tree, plus CI run 49097659434 for real Linux; AC-7.2's record row and AC-12
re-executed here.

| AC | Evidence (executed) | Env | Result |
|---|---|---|---|
| AC-1 | forgenode-bundle/-install/-cli (carried); CI e2e B1 inventory, verify, uninstall/purge | local + CI | ✓ |
| AC-2 | forgenode-identity (carried); CI e2e identity, ops probe refused | local + CI | ✓ |
| AC-3 | forgenode-install (carried); CI e2e tamper refusals | local + CI | ✓ |
| AC-4 | forgenode-service 169/0, forgenode-services (carried); CI e2e retry/no-restart | local + CI | ✓ |
| AC-5 | CI e2e survival (limit stated: the runner cannot end a real SSH login) | CI | ✓ (limit stated) |
| AC-6 | forgenode-secrets 190/0 incl. S-4, S4b named FAIL (carried); doctor 243 mapping (CI) | local + CI | ✓ |
| AC-7.1 | forgenode-secrets (carried); CI systemd-creds round trip, digest match, leak scan 0 with positive control | local + CI | ✓ |
| AC-7.2 (as amended, retained part) | forgenode-secrets:98-129, Vault conversion checks, retention mutants noticed (carried) | local + CI | ✓ |
| AC-7.2 (transferred part) | WF-008C AC-6.2 / I15; no longer claimed by any WF-008B record, ADR included (this pass) | - | n/a (transferred); record ✓ |
| AC-7.3 | not exercised, as the spec allows | stated | ✓ (as specified) |
| AC-7.4 | WF-008C | - | n/a |
| AC-8 | forgesched-autonomous 57/0 (carried); CI 13b SIGKILL recovery; mid-attempt = WF-009 s04 | local + CI | ✓ with limit O3 |
| AC-9 | check-all green apart from E1 (carried, 2615798); 8fda649 run pending at the orchestrator | local | ✓ |
| AC-10 | forgenode-policy (carried) | local | ✓ |
| AC-11 | forgesched-autonomous, forgenode-service (carried); G1/S1a-c mutants killed at 8f7c683; CI 13b cross-uid gateway | local + CI | ✓ |
| AC-12 | forgenode-docs 44/0, check-docs rc 0 (this pass); NODE-DEPLOYMENT and ADR state the amended 7.2 split | local | ✓ |
| AC-13 | forgenode-cli/-bootstrap/-limalaunch/-doctor, forgeworker-runner-session 193/0 (carried); CI Linux admission | local + CI | ✓ |
| AC-14 | forgenode-runtimeid (carried); CI 9b PASS | local + CI | ✓ |
| B-1 V1-V4 | forgesched-request in check-all (carried) | local | ✓ |

## Verdict reasoning

The only change since the 2615798 full pass is the ADR fix for QE-D3. That row is now green with evidence (annotation
consistent with decisions.md, History entry, no remaining overstatement anywhere in the docs), and every check whose
inputs include the ADR was re-executed green at 8fda649. All other rows rest on executed evidence for a byte-identical
tree. No ✗ and no unexecuted blocking row: PASS. The orchestrator's check-all at 8fda649 and the final-candidate CI are
merge preconditions recorded outside this report; a red result in either reopens this verdict.

## Defects

- **QE-D3: closed** (fixed in 8fda649; it was new since the amendment). Root cause: the D3 amendment updated spec,
  decisions, plan, evidence, NODE-DEPLOYMENT, FEATURES, README and site but not the ADR. Verified: ADR:19 annotation and
  ADR:98 History entry; repo-wide grep shows no other claim.
- D1, D2 (64f0cbd): stay closed. No new defects.

## Environment faults (not defects)

- **E1 (carried).** `check-all.sh` `shellcheck (via mise)` fails on an untrusted `mise.toml` in a fresh worktree;
  shellcheck run directly on the same files and flags gave rc 0 at 2615798 (shell files unchanged since).
- **E2.** `.venv` is an untracked symlink not matched by `.gitignore`'s `.venv/`; `forge-state.py` lists it among
  changed inputs. In no commit; no effect on the verdict.

## Observations

- **O3 (carried):** AC-8 mid-attempt SIGKILL only via WF-009 s04; outstanding for WF-008C.
- **O7 (carried):** real-socket cross-uid CI evidence is ping/list/reconcile, not a submit; equivalent in mechanism.
- **O8 (carried):** qe/security evidence still bound to c5b90fb in forge-state, and the eval FAIL at c5b90fb needs a
  re-eval against the amended spec.
- **O9 (carried, low, test quality):** two Vault-retention mutants are caught only by an uncaught exception, not a
  named check. Optional hardening.

## Blocked

None. The final-candidate CI row is a merge precondition enforced by branch protection, verified by the orchestrator at
merge.

## Security

The concurrent security gate writes `security-report.md`; this pass did not read it as evidence.

## Tests added

None (no test or product edits authorized for this gate).
