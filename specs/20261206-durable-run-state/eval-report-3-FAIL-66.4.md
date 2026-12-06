---
spec: 20261206
evaluated: 2026-12-06
rubric: default-v4
score: 66.4
verdict: FAIL
---
# Eval report: Durable run state and recovery (WF-007), official eval attempt 3

Candidate: HEAD `ed7b1cf` on `wf007-durable-run-state`. Code revision `3b3cfc9`. I checked that
`git diff --stat 3b3cfc9 HEAD` touches only `specs/…/decisions.md` and `qe-report.md`. Baseline:
`main` `7558323`. Production tier. Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4`
(resolution step 1). There is no `eval.md`, so no overrides apply. No paid evals were run.
`eval-report-1-FAIL-78.2.md` (code `1849f5f`) and `eval-report-2-FAIL-78.2.md` (code `a32d5a0`)
are unchanged since their own commits, `f95e18f` and `50dd4e8`. This report scores the candidate
afresh, then checks the findings of attempts 1 and 2.

**My own evidence at `ed7b1cf`.**
- **Host suites.** `.venv` Python 3.13.18 with SQLite 3.54.1, each suite run on its own, all
  rc=0 with 0 failures: cli 185, concurrency 51, crash 317, db 93, export 95, idempotency 257,
  import 191, leases 217, lifecycle 109, location 150, migrations 34, recovery 487, replay 85,
  store 170, forgerun-adr 92, forgerun-install 20 and codex-plugin 25. The 16 forgerun, adr and
  install suites add up to 2,553 checks; QE round 4 states 2,554, an arithmetic nit.
- **Linux container.** `ghcr.io/astral-sh/uv:debian` with git 2.47.3 and managed Python 3.13:
  lifecycle 109, recovery 487, replay 85 and cli 183, all with 0 failures.
- **Codex copies.** All 15 forgerun modules and `forge-run.py` are byte-identical (`cmp`) to
  `wellforge-codex-plugin/skills/wf-setup/project/.codex/wellforge/scripts/`.
- **UI.** `slop-check --diff-base 7558323` reports no signs in 1 file.
- **Full check.** The log `/tmp/wf007-check4.log` reads `rc=0 rev=4406e9c`, with 2 skips (prompt
  evals, generated-gates). I did not re-run it.
- **Probes.** I ran library probes against throwaway repositories made by
  `forgerun_testlib.make_tmp` and removed by `cleanup`. The worktree stayed clean.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 2 | 4 | 14.0 | **AC-6.4 is not met (reproduced).** `_resolve_task` decides whether every effect is addressed against `_unresolved_effects()`, a query capped at `LIMIT 20` (`recovery.py:531-534`, used at `:651`). Reproduced: a task with 25 effects in `unknown` goes to `needs_human(effect_outcome_unknown)`. `resolve(decision="ready", effects=<first 20 only>)` succeeds, the task is `ready` with 5 intents still `unknown`, and `claim` then creates attempt seq 2. That breaks AC-6.4 ("ready only when … no unresolved effect intent"), AC-6.3 and the maintainer's cut-back rule ("must explicitly address every … effect intent", `decisions.md:214`). This is the duplicate-effect hazard named in the spec's Problem statement. The completeness check came in with fix round 2 (`a32d5a0`), so it was present at eval 2 and was missed there and by QE rounds 3–4. **AC-6.8's "unresolved effect intents … are listed" is partly met, from the same root cause.** `store._unreconciled` caps both lists at 20 (`store.py:202-210`). An administrative close over 25 unresolved effects lists 20, with no count and no truncation marker. The intents do stay recorded. **Everything else holds.** QE round 4 marks all 70 ACs PASS, my suite re-runs agree, and AC-6.7/6.8 are otherwise implemented exactly (see Findings). |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | Eval 2's deciding drift is resolved. Both round-2 additions are now approved by the maintainer as AC-6.7/6.8 (`spec.md`, `plan.md:492-502` third-round amendment, committed in `73c0839` before the code `3b3cfc9`). The code follows the amended text: admin close refuses `completed` (`recovery.py:735-742`); a `pending` task with attempts blocks the close (`:757-764`), which matches AC-6.8's "pending with no attempt ever created"; never-run `pending` tasks are abandoned with one replayable event each (`:766-777`); `ready` tasks are left unchanged and listed with their attempt history (`:780-785`); `_resolve_task` checks the run first (`:615-623`). Additions are small and needed: `TRANSITION_REASONS` (`lifecycle.py`), and a `reason` column in replay of `task.resolved` (`replay.py:271-275`), which ordinary resolve events leave NULL because they carry no `reason`. Remaining drift, all recorded or harmless: the run rows `recovery_required→needs_human` and `needs_human→open` are still unreachable (deferred follow-up, `decisions.md:263`). The tasks.md traceability table maps AC-6.1–6.6 to T5 but has no row for AC-6.7/6.8. `close_run` on an *open* run can still record `completed` over administratively ended tasks. That is outside AC-6.8's literal scope and QE noted it as WF-010 policy. |
| Test quality | 20 | 4 | 3 | 16.0 | Round 3's tests are strong. The AC-6.8 matrix runs for both waiting states (`forgerun-recovery.test.py:1700-1788`) and compares whole rows and attempts/effects/executions to prove nothing changed. It checks the journal lists, one `task.resolved` per abandonment, unclaimability afterwards and idempotent repeats. `attempts_exist` (`:1790`), two-attempt history (`:1816`), unresolved intents listed (`:1837`), AC-6.7 run-state validation with no-write snapshots for closed/waiting runs (`:1845`), and recover on non-open runs ×3 run states ×2 task states with no probe or verifier call (`:1892`). `build_scenario` reaches an abandonment through the real path (`requested_plans` → `plan_mismatch`), so replay and export cover it. The lifecycle table asserts per-transition reasons. QE killed 11/11 round-3 guard mutants. **Gaps:** no test crosses the 20-item cap on an invariant check, which is how the AC-6.4 hole survived four QE rounds and two evals. Many AC-6.7/6.8 fixtures set the run state with raw SQL (`waiting_run`). **No `mutation.json`.** Mutation breadth for export, import, location and migrations is deferred, and the concurrent-export test is still timing-based (`decisions.md:261-262`). |
| Code quality & conventions | 15 | 3 | 3 | 9.0 | Standard library only. Each `resolve` is one `BEGIN IMMEDIATE` and a refusal writes nothing. Refusals carry `detail.reason` (`run_not_open`, `run_closed`, `attempts_exist`, `completed_not_administrative`), and the storage ADR's error table documents them. Comments are precise. **Correctness gap that looks right:** a cap meant for display (`LIMIT 20`, sensible for error detail) is reused as the set that a safety invariant is checked against (`recovery.py:534` → `:651`). The same cap silently truncates the audit lists that AC-6.8 promises (`store.py:205,210`). Pre-existing nits from eval 2 remain: dead transition rows name `recover` as their operation, and `store.py` is about 1,330 lines. |
| Design fidelity (UI) | 15 | N/A | 3 | — | No `design.md`. Excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | Applies because `site/index.html` is in the diff against `7558323`. It adds one prose sentence, and `slop-check --diff-base 7558323` reports no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | Trace `.forge/runs/2026-12-06T0900Z-implement-20261206.json` (gitignored, schema v3): T1–T11 by backend-dev/devops, QE ×4, owasp ×3 in the trace, evaluator ×2. `fix_rounds {used: 3, cap: 2, extensions: [{round: 3, granted_by: maintainer, scope: …}]}`: the cap is unchanged, the counter was not reset, and the extension is recorded. `eval_history` holds both FAIL reports. `env_faults` now carries the checkout incident (eval 2's gap). Order: the maintainer authorization and amendment (`73c0839`), then the code (`3b3cfc9`), then the decisions (`4406e9c`), then QE round 4 and the full check (rc=0) at `4406e9c`. Gaps: security round 4 appears in `decisions.md:280` but not in the trace's `agents`. The round-2 Groma hand edit is noted in agent notes only, not as a `drift_event`. The round-3 recover-on-non-open-run tests were written after the code (`decisions.md:266`, proven by mutants). |
| **Total** | 110 applicable | | | **73.0/110 = 66.4/100** | |

**Verdict: FAIL.** The score is 66.4, below `pass_score` 80, normalised over 110 points of applicable
weight. AC satisfaction is 2, below its floor of 4: AC-6.4 can be broken through the public API (a
task is made `ready`, and re-claimed, with unresolved effect intents). This fails the eval on its
own. With AC satisfaction at its floor (4), the total would be 85.5.

## Findings

- **Deciding defect: AC-6.4 / AC-6.3 / maintainer cut-back (reproduced).**
  `recovery._unresolved_effects` ends in `LIMIT 20` (`recovery.py:531-534`), and `_resolve_task`
  builds the set it must check against from it: `outstanding = {…_unresolved_effects(c, task_id)}`,
  `left = outstanding - set(effects)` (`:651-657`). Steps:
  1. Create a task, claim and bind it, and record 25 effect intents.
  2. Let the lease lapse, then `recover` with probe `ended` and verifier `unknown`. The task goes to
     `needs_human(effect_outcome_unknown)`.
  3. `resolve(task, decision="ready", effects={ef00..ef19: "not_done"})` succeeds.
  4. The task is `ready` while `ef20..ef24` are still `unknown`.
  5. `claim` succeeds and creates attempt seq 2.

  The CLI reaches the same path, since 20 effect ids fit easily in `--effects` under its 64 KiB cap.
  Nothing in the spec, ADRs or code limits the number of effects per attempt, and recording 25 is
  accepted. To fix, compute the completeness check over the uncapped set and cap only the error
  detail. Add a regression test with more than 20 effects for `resolve → ready`.
- **AC-6.8 listing is truncated (same root cause).** `store._unreconciled` (`store.py:195-211`)
  caps `attempts` and `effects` at 20. This list is the closure record that AC-6.8 relies on
  ("discards no unresolved effect intent (they stay recorded and are listed)"). Reproduced: a run
  with 25 `unknown` intents is closed administratively, and `unreconciled.effects` has 20 entries,
  with no count or truncation flag. To fix, list them all, or add `total`/`truncated` so the record
  does not under-report silently. This also applies to `close_run` and to task administrative ends.
- **AC-6.7/6.8 as the maintainer specified: met, apart from the two items above.** I checked each
  clause against the code and tests:
  - Never `completed`: `:735-742`, test `:1741`.
  - Never-executed `pending` tasks are explicitly cancelled with `abandoned_unstarted`, with their
    own `task.resolved` event (`administrative`, `closed_with_run`) before `run.resolved`, and replay
    reproduces it (`build_scenario` `run_e`, replay 85/0).
  - Classification is by actual attempts: a `pending` task with attempts gives `attempts_exist` and
    writes nothing (`:757-764`, test `:1790`; reachable only through raw SQL, as QE notes).
  - `ready` tasks stay unchanged as whole rows and are listed with every attempt (`attempt_id`,
    `seq`, `state`) in order (tests `:1756`, `:1816`).
  - No terminal is fabricated and no attempt is erased: the attempts, effects and executions tables
    are unchanged (`:1774`). No worker is presumed stopped: open attempts stay `running` and are
    listed.
  - Nothing becomes eligible: claims in the closed run are refused (`:1782`).
  - `claimed`, `running`, `recovery_required` and `needs_human` still block the close.
  - `_resolve_task` reads the run in the same transaction: `run_closed` for any decision, and
    `run_not_open` for `ready` (`:615-623`). Eval 2's reproduced edge case is now refused (test
    `:1866`, no-write snapshot).
  - `recover` on a non-open run makes one move only, the task to
    `recovery_required(lease_expired)`: no probe or verifier call, no new or changed attempt,
    effects untouched, the run unchanged and not claimable, and a second pass writes nothing
    (`:1892-1935`).
- **Round 3 stayed within its authorized scope.** `git diff a32d5a0 3b3cfc9` touches:
  - code: `recovery.py`, `lifecycle.py`, `replay.py` (one reason column needed for the abandonment
    replay), and the help text of `forge-run.py`;
  - their regenerated Codex copies;
  - tests;
  - AGENTS.md:70 and the AGENTS.md lease rule;
  - FEATURES.md;
  - the leases ADR (a dated round-3 amendment) and the storage ADR (reason list only);
  - one Groma overview;
  - spec, plan, tasks and decisions.

  There is no diff in `location.py`, `db.py`, `store.py`, `migrations.py` or `errors.py`. The
  permissions conclusion (AC-2.7 asks for looser modes to be reported, not refused) is recorded
  (`decisions.md:253`), and the behaviour is unchanged. The deferred follow-ups are recorded
  (`decisions.md:256-263`) and **not** implemented: the dead run rows are still present, no new
  mutation suites exist, and export, location and the concurrency test are untouched.
- **Docs consistency.** `AGENTS.md:70` now gives the `run-state/` path. Every remaining mention of
  `wellforge/runstate.sqlite3` outside the spec dir is deliberate "earlier location" text (storage
  ADR `:29`, `:234`; PLAN.md:952; PLUGIN-MIGRATIONS:52; `location.py:8`). The AGENTS.md lease rule
  (`:152`), FEATURES.md:434, the leases ADR (the edited "Closing a run hides nothing" bullet plus
  the round-3 amendment at `:113`), the storage ADR's `invalid_transition` row and the Groma
  `recovery` overview all state the AC-6.7/6.8 behaviour, and forgerun-adr is 92/0. These docs say
  a person makes a task ready by "naming … every effect". The code does not enforce that past 20
  effects. This is a code defect, not a docs defect. Small gap: tasks.md traceability has no row for
  AC-6.7/6.8.
- **Trajectory governance.** The extension is recorded in the trace and in decisions.md as
  round 3 of an extended cap of 2. Counters are not reset (`used: 3`), thresholds are unchanged,
  and both FAIL reports are preserved and referenced in `eval_history`. The maintainer authorized
  "no fourth round". The defect above therefore cannot be fixed under the current authorization.
- **Status of attempts 1 and 2's findings.**
  - Attempt 1's findings stay resolved: the withdrawn resolve extension (the bypass was not
    reintroduced), the ADR/AGENTS contradiction, the CONTRACT/README record, and the stop-verify
    overlap.
  - Attempt 2's findings:
    - The unapproved round-2 additions are **resolved**: approved and bounded as AC-6.7/6.8.
    - The `unstarted` mislabel and ready-in-a-waiting-run case are **resolved**: refused, and the
      `unstarted` field is replaced by `abandoned`/`ready`.
    - The admin close as `completed` is **resolved**.
    - The stale `AGENTS.md:70` is **resolved**.
    - The checkout incident missing from the trace is **resolved**: it is now in `env_faults`.
    - The dead run lifecycle rows, mutation breadth and the timing-based export test are
      **deferred** (recorded follow-ups, acceptable under the strict scope).
    - The Groma hand edit as a `drift_event` is **partly resolved**: noted in agent notes only.

## Recommended next step
- FAIL. Do not move the spec to `done`. T12 stays open.
- The remaining work is small and well-bounded, but the maintainer's authorization allowed exactly
  one extra round ("No fourth round"). Any fix needs a new, explicit maintainer decision. Route it
  back through `/wellforge:implement` with this scope:
  1. In `recovery._resolve_task` (T5 / AC-6.4, AC-6.6), check completeness against the uncapped
     set of unresolved effects. Cap only the refusal detail.
  2. Make `store._unreconciled` complete, or add `total`/`truncated` (AC-6.8).
  3. Add regression tests with more than 20 effects for `resolve → ready` (refused until every
     effect is decided) and for the administrative close listing.
  4. Re-run QE (the recovery, store and replay suites, plus a mutant on the cap), then re-evaluate.
- Optionally, in the same change, add AC-6.7/6.8 to the tasks.md traceability table.
