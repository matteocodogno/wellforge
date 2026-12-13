# QE report: WF-009 headless runner and minimal scheduler

## Re-check at 161a856 (2026-12-13): QE verdict: PASS   (measured at 161a856, working tree clean)

Mode: full (production rigor, critical risk, every gate blocks). Scope: the remediation round since the previous pass (fc2c473): 5d0f209 (B-1, one bounded validated compiled-plan snapshot at submit), 6bd1a1a (api-key credential mode refused at readiness as reserved), 728e370 (end-to-end scenarios s17 for AC-3.4 and s18 for AC-4.6), 161a856 (spec records). Local runs: macOS arm64, venv Python with SQLite >= 3.51.3 and `WF_REQUIRE_STORE=1`. Linux evidence is CI run 49090185766. No production code, test or other file was modified by this pass; no paid or live-model test, no VM.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage (35 ACs) | 35/35 met | 35 met, 0 unmet, 0 untested. 31 unchanged and re-confirmed by green suites; 4 touched by the diff re-verified individually (AC-3.4, AC-4.6, AC-5.1 plan binding, AC-9.1 credentials) | PASS |
| CI run 49090185766 | head 161a856, all green | head sha 161a85659d52, conclusion success, 62 jobs, 59 green, 3 skipped by design (Homebrew formula advisory, prompt evals optional, release guard only on release tags). Includes `forgesched scenarios (Linux)`, `Claude Code settings boundary`, `forgeworker real Docker` rootful and rootless, CLI, plugin hooks | PASS |
| Linux scenarios (CI log, job `forgesched scenarios (Linux)`) | s17 and s18 pass, no FAIL | `verified: 22 pass, 0 FAIL; not applicable (not counted): 14`; `forgesched-scenarios: 196 passed, 0 failed`. s17 host pass (15 claims: R1, R2, R3 each spec-approval, execute, review, verify, close); s18 host pass; both `n/a` on the container backend (D-NATCONT-1, not counted as a pass, distinct label) | PASS |
| s17 asserts AC-3.4 (not vacuous) | tests the stated property | Two independent worlds; three runs held at an unapproved gate, serve stopped, nothing live; durable state compared equal before restart; the same approvals recorded in the same non-submit order by `request.decide`; a NEW serve per world on a node bound of 1; the claim sequence read from the journal and compared across worlds; it also asserts all three runs were dispatched (>= 9 claims) and accepted, so an empty sequence cannot pass. Limit, accepted and stated in D4: it tests the same-state, same-sequence property from a state with no live attempt; orphan timing is s04's subject | PASS |
| s18 asserts AC-4.6 (not vacuous) | tests the stated property | Real serve; run B at an approval, run A's attempt orphaned by SIGKILL; stored plan damaged, restart gives `recovery_required` for both; a resolve of the runs to open and of the task to ready is refused (`invalid_transition` x3), socket reconciles leave both there, zero `run.reopened` journal rows; with the plan restored a new serve reopens B exactly once, reason `reconciled`, after its last obligation observation, then B closes accepted; A (task unreconciled, blocking obligation) is never reopened. Both halves of the AC (resolve alone never reopens; reopen only after reconcile and settled obligations) are covered. Recorded finding, store design and out of scope: a run that enters recovery_required with a task in flight is not auto-reopened and is left to an administrative end | PASS |
| B-1 regression fails on the old code | fails before, passes after | Evidence log (`<local scratch dir>`, fail-before): with 7cafce1's request.py and store.py the request suite is `530 passed, 17 failed`; notably the same-steps valid replacement is ACCEPTED and bound silently (persisted digest differs from the authorized plan). With 161a856: 552/0 (re-run here) | PASS |
| B-1 mutants | all killed | 6/6 ad hoc mutants killed (double read restored, snapshot unvalidated, unbounded read, read truncated, provenance dropped, digest check dropped), log in `<local scratch dir>`; counts 1 to 8 failures each | PASS |
| Mutation suite (forgesched-mutants.py, final tree, log in `<local scratch dir>`) | 0 unexplained survivors | 131 mutants, 130 killed, 1 survived and documented equivalent (`hist:complete-stays-depth-1`, reason unchanged and accepted in the previous pass), 0 invalid, exit 0. Subset re-run here: `-k delivery:forge-case` 2 killed, 0 survived. A first `-k plan` matched nothing (0 mutants), not counted | PASS |
| Focused suites (macOS, `WF_REQUIRE_STORE=1`) | all pass, none skipped | request 552/0, claude-code-adapter 35/0, workflow-compat 180/0, scheduler 120/0, supervisor 157/0, harness-contract 51/0, scenarios 11/0 (macOS runs s11/s12), accounting 28/0, gateway 161/0, history 13/0, forgerun-store 177/0, forgerun-v3 435/0, policy 529/0, delivery 396/0, ownership 29/0. 15 suites, 0 failures | PASS |
| `scripts/check-all.sh --quick` | exit 0 | exit 0, "all run checks passed, 11 skipped". Its forgesched and forgerun suites skip under the default python3 (SQLite older than 3.51.3), which is why the suites above were run directly with the venv interpreter; its skips are all local-environment (copier, mise, Docker socket, live opt-in, evals) and are covered by CI | PASS |
| Plan binding (AC-1.x, AC-2.x, AC-5.1) | tasks, run and persisted plan from one snapshot | Code read: `submit` step 5 takes one bounded read (`read_plan_snapshot`, at most MAX_JSON_BYTES + 1 bytes) validated by the store's authoritative validator; `create_run(plan_bytes=, plan_source=)` persists those bytes; digest cross-check before the request record; broken validator install is a structured `plan_not_executable` (`validator_unavailable`) before any row; the envelope check (AC-5.1 refusal of native on container) is unchanged and s16 passes on Linux container | PASS |
| AC-9.1 credentials | missing, malformed and api-key all refused with a named error and action | adapter suite 35/0: a well-formed api-key grant is refused `harness_unavailable` naming the reserved reason (WF-008C); malformed or missing grants stay `credential_unavailable`; login path, argv and macOS refusal unchanged. Capability declaration, docs and references re-synced (adapter drift suites in CI green) | PASS |
| Production-code diff scope | only the stated files | `git diff fc2c473..161a856` production files: forgerun/store.py (and its generated Codex copy), forgesched/request.py, claude_code/adapter.py (readiness refusal), the capability declaration (line refs and wording). All read. No unexpected file | PASS |
| Privacy of added lines | no local path, username, host | grep of the added lines of the whole diff for local home paths and the local username: no match (scratch paths are cited here as `<local scratch dir>`) | PASS |
| Security floor | no new findings | Independent review D5 in decisions.md: PASS WITH NOTES, 0 critical/high/medium, 4 low (L2 fixed with a regression, L1 reworded, L3 and L4 accepted and documented). I read the diff and found nothing contradicting it. A further owasp-reviewer pass is not needed for this diff | PASS |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all or CI (unchanged) | n/a |
| Live test (opt-in, paid) | n/a | SKIPPED, not counted; earlier live evidence stands for the unchanged login path | n/a |

Per-AC summary: 35 ACs: 35 met, 0 failed, 0 untested, 0 blocked. AC-12.1 remains reported as the AC allows (deadline enforcement not exercised live, effort unknown), unchanged.

### Defects

None open. Nothing new since the fix and nothing missed earlier in this pass.

### Notes (not defects, none blocks)

- N1 (low, accepted by decisions D1): the snapshot read is not `O_NOFOLLOW`; a swapped link resolves once and cannot split the plans.
- N2 (design note L3, out of scope): approval bindings and the request fingerprint do not include `plan_sha256`; acceptable now that the persisted plan equals the authorized one; later change owned by WF-008B/WF-010.
- N3: the s17 and s18 scenarios run only on Linux host backend; macOS evidence for them is the CI log, as intended.
- N4: the mutation suite has no mutant for dispatch-order determinism specifically (AC-3.4); s17 asserts the property end to end, and the policy and scheduler suites cover ordering rules. An order-randomizing mutant was not run here (it would need a production edit, which this pass may not make); recommended as a follow-up, not a gate.

### Environment faults

- Default `python3` links an older SQLite, so `check-all.sh --quick` skipped the forgesched and forgerun suites; the venv interpreter was used for them. Local setup, not a product fault.
- First mutation filter `-k plan` matched no mutant.

### Blocked rows

None.

---

## Previous pass (kept): fc2c473

Mode: full (production rigor, critical risk). Final re-check after the operator-authorized test-only round (option B). Measured at `fc2c473` (branch `wf009-headless-runner`), working tree clean before and after (the mutation script restores its edits). Local runs: macOS arm64, Python 3.13, Docker 28.5.1 for Linux.

History (kept, not erased):
- FAIL at `81c15f2` (product `a10d5fb`): five defects (AC-5.1 native+container, AC-9.1 macOS login, surviving forge-case mutant, n/a counted as pass, privacy). Four were closed at `7cafce1`; see the closed-defect table below.
- FAIL at `f54b0e5` (record head `1d5ce6e`, product `7cafce1`): one defect, mutant `delivery:forge-case-walk-dropped` survived on macOS and Linux (T8 done-when).
- This pass: the only test change since is regression X2b in `forgesched-delivery.test.py` (commit `fc2c473`).

## QE verdict: PASS   (measured at fc2c473; product code identical to 7cafce1)

The one red row of the previous report is closed with executed evidence on both platforms. No row failed, no row was blocked. Nothing product-side changed, so the 34 AC results of the previous report stand.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Full mutation suite, macOS (`forgesched-mutants.py -j 6`) | 0 unexplained survivors | 131 mutants, 130 killed, 1 survived and documented equivalent, 0 invalid, exit 0 (7m35s). `delivery:forge-case-walk-dropped` now KILLED | PASS |
| Equivalent `hist:complete-stays-depth-1` justified | stated reason holds | Reason in `EQUIVALENT`: a depth-1 complete-history fetch is deepened from the same source (the boundary it leaves is a gap), so refs and history are identical, one more round trip. The deepening step is itself mutation-tested and killed (`hist:boundary-not-deepened`, `hist:depth-refetches-present`, `hist:source-boundary-ignored`, `hist:gap-not-refused`). Only latency differs. Accepted | PASS |
| Same mutant on Linux (ubuntu:24.04, git + python3, non-root user, umask 022, copy of the tree with `if not rel and name.casefold() == ".forge":` replaced by `if False:`) | killed | mutated: `333 passed, 3 failed`; unmutated copy: `336 passed, 0 failed`. The 3 failures are exactly X2b's: "no file under .Forge was read" (got `.Forge/runs/x.json`, `.Forge/zz-payload.bin`), "nothing under .Forge was staged" (same two), "no blob written ... hash-object" (got 1). The `forge_case` code assertion still passes under the mutant (second layer), as the decisions record says | PASS |
| X2b is a meaningful invariant | not a mutation-score artifact | The test spies on the instance's `_read_regular`, `_stage` and `_run`, restores them in `finally`, and asserts side effects: a hostile mis-cased `.Forge` is refused before any file under it is opened, counted against the caps, staged, or written to the scratch object store. That is a real property (never touch content under a name the runner owns in another case), observable only through side effects because both layers return the same code. It uses real behaviour (real git, real tree), only wraps methods. Judged meaningful. Limit: it is coupled to the private method names `_read_regular`, `_stage`, `_run`; a rename breaks the test loudly (fails closed), not silently | PASS |
| Production identity | no production, runtime config or dependency file changed | `git diff --name-only 7cafce1 fc2c473`: `README.md`, `site/index.html`, `specs/20261211-headless-runner/{decisions,linux-acceptance,qe-report,tasks}.md`, `wellforge-plugin/scripts/tests/forgesched-delivery.test.py`. README and site hunks read: wording of the verification status only. So window-3 live evidence (linux-acceptance.md section 11, raw files read in the previous pass) applies unchanged | PASS |
| CI run 49047470108 | head `fc2c473`, all green | head sha `fc2c4739794ef3fdf5bef7b6fe5b732c412e3f03`, conclusion `success`, 59 jobs green, 3 skipped by design: `Homebrew formula (advisory)`, `prompt evals (commands + agents, optional)`, `release guard (every job green on a release tag)` (the last only on release tags). Includes `forgesched scenarios (Linux)`, `Claude Code settings boundary`, `forgeworker real Docker` (rootful and rootless) | PASS |
| Branch protection (main) required contexts | each has a successful check run on fc2c473 | 27 required contexts (strict: true); all 27 present with `success` on `fc2c473` (`comm` of required against successful check-run names: no missing). No check run on the commit is neither success nor skipped | PASS |
| Focused suites (macOS, `WF_REQUIRE_STORE=1`) | all pass, no skip counted | delivery 396/0, policy 529/0, request 521/0, supervisor 157/0, runner-session 189/0; adapter suites: adapter-agents 15/0, adapters-drift 18/0, claude-code-adapter 35/0. Linux delivery 336/0 (unmutated). Counts differ between OSes because some cases are platform-specific; the 336 figure matches the decisions record | PASS |
| AC coverage (35 ACs, spec amended) | 35/35 met | 35 met. Previous report: 34 met plus the mutation row; that row is now closed. AC-12.1: deadline enforcement not exercised live and effort `unknown`, both reported unverified as the AC allows (unchanged) | PASS |
| Security floor / security verdict | 0 findings at the floor | No code change since the independent re-check (PASS WITH NOTES, 0 critical/high/medium, 5 low), which was against production code identical to this tree; a test-only diff cannot change it. Not re-run here. See record note R1 | PASS |
| Privacy at the tip | no local username, path or VM id in added lines | Not re-scanned in depth this pass; the diff since 7cafce1 is X2b and prose records. `git diff 7cafce1 fc2c473` shows no username in README/site/test hunks I read. Historical exposure in 5f0421a, e5e6772, 61b6c5e remains and is reported, no rewrite per the operator. The maintainer's pre-push privacy check still applies to the record text | PASS (tip, spot-read); history exposure reported |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all; unchanged | n/a |
| Live test (opt-in, paid) | n/a | SKIPPED, not counted as a pass; window-3 live evidence stands (scoped as before) | n/a |

## Defects

None open.

Closed this round: Defect 1 of `f54b0e5` (mutant `delivery:forge-case-walk-dropped` survived on macOS and Linux). Root cause: the walk's early refusal of a mis-cased top-level `.forge` and `_with_input_forge`'s later refusal give the same code `forge_case`, and X2 asserted only the code, so no test could tell the layers apart. Fix is test-only (X2b asserts the early refusal's own guarantee through side effects). It was **missed earlier** (present since T8), not new since a fix.

## Closed defects (history)

| Old | What | Status |
|---|---|---|
| 1 (AC-5.1, D-NATCONT-1) | native + container admitted at submit | closed at `7cafce1` (submit-time refusal, policy suite) |
| 2 (AC-9.1 macOS, D-AUTH-1) | login action not working on macOS | closed as a stated scope limit (refusal with honest action; no macOS success claimed); macOS live subscription stays unsupported |
| 3 | forge-case-walk mutant | closed now (X2b), see above |
| 4 (TD-SCEN-NA) | n/a counted as pass | closed (distinct label and count) |
| 5 (privacy) | names and paths in spec files | closed at the tip; history exposure remains, reported |

## Record notes (not defects, none blocks)

- R1 (owner: main loop, before eval): decisions.md carries the security re-check summary and low findings in prose (for example line 342), but I could not find F3 (controls probe checks flag names only), F4 (CI supply chain, partly applied) and F5 (Read can reach the config dir, pre-existing) written down as such, nor labelled F1 to F5. The eval input should carry them. If they are recorded under other wording, ignore this.
- The earlier note that section 11 overstated "no runner process left" is fixed: linux-acceptance.md now says the count included its own pipeline and a direct `ps` before VM deletion listed none.
- Container backend has no "real worker kill at a deadline" scenario by design (AC-12.2 amendment); deadline kill is verified on host (s05) only.
- X2b depends on private method names (see above).

## Environment faults

- My first Linux copy omitted `gates/`, so the unmutated run showed 1 failure (S1 reading `gates/scripts/check-commit-msg.py`). That was my harness, not the product; with `gates/` copied the unmutated run is 336/0. The mutated figures above are from that corrected run.
- A stock image lacks pyyaml and a new enough SQLite for the mutants script's baseline, so on Linux only the delivery suite was run (it needs neither); the full mutation suite ran on macOS.

## Blocked rows

None.

## Recommendations

- Nothing in QE blocks T12, the eval or `done`. The previous blocking condition (Defect 1) is closed.
- The owasp-reviewer pass is not needed again: only a test and prose changed; its last verdict (PASS WITH NOTES, 0 at or above medium) applies.
- Not run, and still out of scope: any model call, macOS live login, the container backend live, Codex.
- Evidence on disk: `<local scratch dir>/qe-mut.log` (mutation run), `<local scratch dir>/qe-docker-a.fail` (unmutated Linux), `<local scratch dir>/qe-docker-b.fail` (mutated Linux). Tests added by QE this round: none.
