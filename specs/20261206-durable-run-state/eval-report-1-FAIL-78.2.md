---
spec: 20261206
evaluated: 2026-12-06
rubric: default-v4
score: 78.2
verdict: FAIL
---
# Eval report: Durable run state and recovery (WF-007)

Candidate: HEAD `b14bd35`. Code revision `1849f5f`. `git diff --stat 1849f5f HEAD` touches only
`specs/…/decisions.md` and `qe-report.md`. Baseline: `main` `7558323`. Production tier.
Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4` (resolution step 1). There is no
`specs/20261206-durable-run-state/eval.md`, so no overrides apply. No paid evals were run.

Evaluator's own re-runs at this revision used `.venv` Python 3.13.18 with SQLite 3.54.1. These suites
are green: forgerun-cli 173, concurrency 49, crash 306, db 93, export 95, idempotency 257, import 191,
leases 217, lifecycle 96, location 78, migrations 34, recovery 343, replay 85, store 170,
forgerun-install 20, forgerun-adr 81, codex-plugin 25, run-report 69 and forge-state 303, all with 0
failures. The counts match QE round 2. All forgerun sources are byte-identical (`cmp`) to their
copies in `wellforge-codex-plugin/skills/wf-setup/project/.codex/wellforge/scripts/`. `slop-check
--diff-base 7558323` reports no signs in 1 file. I also ran my own probes; they appear in the
Findings.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 68 AC ids PASS in QE round 2 (`qe-report.md:161-162`), and every forgerun suite is green on my re-run. Mandatory corrections were checked directly. (1) AC-2.12: with `/usr/bin/python3` (SQLite 3.51.0), `forge-run.py info` → exit 3 `sqlite_unsupported`, and neither `.git/wellforge` nor `.forge` was created (`db.py:28-41`, called first at `store.py:301`). (2) No silent fallback: a broken gitfile → `store_inaccessible` (`location.py:93-98`). (3) Fencing scope: leases ADR. (4) Probe answers: non-observations and exceptions/timeouts → `inconclusive` (`recovery.py:38-40,94-104`). (5) `failed` is terminal (`lifecycle.py:31-35`). (6) No exactly-once claim: idempotency ADR `:78,:98`, FEATURES `:439`. (7) History is not fabricated: absent stays absent (`export.py:122-197`). (8) The v3 export passes the run-report and forge-state oracles (`forgerun-export.test.py:486-517`). Thin points: AC-9.5 rests only on QE's `groma view` run, with no test and no way to show the docs were tool-produced. AC-10.1's "resolvable by recovery" is met only through `needs_human` plus a human `resolve` (`forgerun-crash.test.py:158-172`). |
| Spec fidelity / no drift | 20 | 3 | 3 | 12.0 | The core contracts follow the plan. Drift: (a) the T5 amendment came from the main loop's own brief, and the plan records it only as "flagged to the maintainer" with no approval (`plan.md:476-482`). (b) The code goes beyond that amendment's stated exits (task → `failed\|cancelled`, run → `closed`). `resolve` also moves a task `recovery_required → ready` and a run `recovery_required → open` (`lifecycle.py:44,59`; `recovery.py:514-516,574`). I reproduced it: a `lease_expired` task went straight to `ready` by `resolve` with recovery never run, its attempt was written `lost(execution_unobservable)` with no probe, and the journal event is typed `recovery.attempt_resolved`. (c) The docs now contradict each other: leases ADR `:16` and `:28` and AGENTS.md `:152` say only reconciliation/`recover` makes a task ready, but ADR `:98` says `resolve` can. (d) The `adapters/contract/CONTRACT.md` and `adapters/runtime/README.md` prose edits (fa71746) are in no task's touch list and are not recorded in decisions.md. Smaller recorded additions: `request.recorded` events, `get_run`/`get_plan`, `recover` not writing `requests`. |
| Test quality | 20 | 4 | 3 | 16.0 | 2,288 checks across 16 suites. The lifecycle tests are table-driven over every (from, to) pair. Replay has meta-checks that every emitted event type has a handler (`forgerun-replay.test.py:85-87`) and corrupts every column. Crashes are real `os._exit(137)` kills at named points, installed only by the driver (`hooks.py`, `forgerun_driver.py:149-151`). A child with about 40 crash-looking environment variables still runs clean (`forgerun-crash.test.py:615-640`). There are no sleeps (asserted), and both the 20× runs and the Linux container are green. QE's mutation results: recovery/AC-10.13 28/28 killed; CLI exits 13/13 after the fix; CLI input 5/7 (2 survivors triaged); store idempotency 14/19 (survivors triaged as equivalent or no-op, one gap closed). There is no `mutation.json`. Mutation testing covered only those areas. In the two test-after tasks QE found real gaps (T4 T-gap-1; T8 4 of 13 survivors, i.e. 31%), and export, import, location, migrations, leases and replay had no mutation pass. The concurrent-export test is timing-probabilistic (decisions T6). |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Standard library only. SQL is parametrized. There is one write transaction per mutation with an up-front request lookup (`store.py:336-404`). Holder, token and expiry are checked in the mutation's own transaction, with commit-then-raise on expiry (`store.py:615-664`). Pragmas are applied, then read back (`db.py:83-118`). git runs with a filtered environment (`location.py:42-48`). Atomic publish sweeps dead temp files. Nits: `<git-common-dir>/wellforge/` is the same directory `stop-verify.sh:169,359` creates via `mkdir -p --git-path wellforge/…` in a main worktree. I reproduced it: with that directory pre-existing at 0755, `doctor` exits 1 with `permissions_loose` for good. The ADR says the `--git-path` location "is not used" and misses the overlap. `store.py` is 1,292 lines. The Groma component doc overstates "transitions … the database also enforces with triggers"; the triggers only guard immutability. The probe-timeout worker threads are abandoned (documented). |
| Design fidelity (UI) | 15 | N/A | 3 | — | No `design.md`. Excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | Applies because `site/index.html` is in the diff. It adds one prose sentence, and `slop-check --diff-base 7558323` reports no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | The run trace `.forge/runs/2026-12-06T0900Z-implement-20261206.json` and the git order show T1→T11 with backend-dev and devops (T10). QE round 1 FAIL at b88ba9a was followed by fix round 1 of 2 (1849f5f), then QE round 2 PASS. owasp-reviewer ran both rounds, and the full check ran alone (rc=0). Gaps: the second plan amendment came from the orchestrator's own brief, with maintainer approval not recorded. The main loop's accidental `git checkout <old sha> -- .` appears in neither the trace nor decisions.md; it was disclosed only in the eval brief, which also says it was restored with nothing lost. The CONTRACT.md and runtime README edits went in without any record. T4 and T8 were test-after. |
| **Total** | 110 applicable | | | **86.0/110 = 78.2/100** | |

**Verdict: FAIL.** 78.2 is below `pass_score` 80, normalised over the 110 points of applicable weight.
Every applicable dimension is at or above its floor. Without ui_craft the total would be 76.0/100,
which also fails. Spec fidelity decides the result: with it at 4, the total would be 81.8.

## Findings

- **Spec fidelity (3/5): an unapproved lifecycle widening and contradictory docs.** Three things are
  needed to reach 4:
  1. Get an explicit maintainer decision on the T5 amendment as implemented, recorded in plan.md.
     The decision must cover task `recovery_required → ready` and run `recovery_required → open` by
     `resolve`, and a human-asserted `lost` written with no probe. Otherwise, restrict `resolve` to
     the amendment's text: task `recovery_required → failed|cancelled`, run `recovery_required → closed`.
  2. Make leases ADR `:16`/`:28`, AGENTS.md `:152` and ADR `:98` say the same thing. If human
     resolution stays, give that journal event a non-`recovery.*` type or state why it keeps one.
  3. Record the `adapters/contract/CONTRACT.md` and `adapters/runtime/README.md` edits in
     decisions.md as out-of-touch-list scope.
- **AC satisfaction (4/5).** Every AC is met. The evidence is thin for AC-9.5 (only a tool view, with
  no test or provenance) and for AC-10.1, which resolves only through a human. AC-4.3 ("only
  reconciliation can make it ready") holds only if a human `resolve` counts as US-6 reconciliation.
  The finding above has to settle that reading.
- **Test quality (4/5). This score has partial mutation evidence and no `mutation.json`.** To reach 5,
  run a mutation pass over export, import, location, migrations, leases and replay. Also make the
  concurrent-export check deterministic, for example with a file barrier at a named point.
- **Code quality (4/5).** Either create or repair the store directory without colliding with
  `stop-verify.sh`'s pass file, or have `doctor` and the ADR explain the shared `<git-dir>/wellforge/`
  directory. Right now a main-worktree user whose Stop hook ran first gets a permanent
  `permissions_loose` (exit 1) from `doctor`. This does not violate AC-2.7, which only requires the
  problem to be reported, but `doctor` will report it every time.
- **Trajectory (4/5).** Record main-loop incidents and orchestrator-originated scope in the run trace
  as `drift_events` or `env_faults`. The accidental checkout was disclosed only out of band.
- **Docs (no score of its own; checked under AC-9.6).** README, FEATURES, PLAN Phase 55, the site
  sentence, AGENTS.md, the four ADRs and the PLUGIN-MIGRATIONS 2.80.0 entry are present.
  `plugin.json` stays at 2.79.0. The Codex package was regenerated (byte-identical, codex-plugin
  25/0). The ADR pins are green.

## Recommended next step
- FAIL → return through `/wellforge:implement` as fix round 2 of 2, scoped to the T5 drift:
  - get the maintainer's decision on `resolve` from `recovery_required`, then align
    `lifecycle.py:44,59`, `recovery.py:514-516` and the tests with it, or amend and approve plan.md;
  - make the leases ADR (`:16`, `:28`, `:98`) and AGENTS.md (`:152`) consistent;
  - record the CONTRACT.md and runtime README edits in decisions.md;
  - optionally handle the shared `<git-dir>/wellforge/` permissions with `stop-verify.sh`.

  Then re-run QE on the affected suites (lifecycle, recovery, crash, adr) and re-evaluate. T12 stays
  open.
