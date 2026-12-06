---
spec: 20261206
evaluated: 2026-12-06
rubric: default-v4
score: 78.2
verdict: FAIL
---
# Eval report: Durable run state and recovery (WF-007), official eval attempt 2

Candidate: HEAD `eb638d3`. Code revision `a32d5a0`. `git diff --stat a32d5a0 HEAD` touches only
`specs/…/decisions.md` and `qe-report.md`. Baseline: `main` `7558323`. Production tier.
Rubric: `gates/configs/eval-rubric.yml`, `version: default-v4` (resolution step 1). There is no
`eval.md`, so no overrides apply. No paid evals were run. Attempt 1
(`eval-report-1-FAIL-78.2.md`, code `1849f5f`) is kept unchanged. This report scores the candidate
afresh and then checks whether attempt 1's findings were resolved.

**My own evidence at `eb638d3`.** I used `.venv` Python 3.13.18 with SQLite 3.54.1 and ran each suite
on its own. All were green with 0 failures, and the counts match QE round 3: forgerun-cli 183,
concurrency 51, crash 317, db 93, export 95, idempotency 257, import 191, leases 217, lifecycle 102,
location 150, migrations 34, recovery 401, replay 85, store 170, forgerun-install 20, forgerun-adr 92
and codex-plugin 25. The forgerun sources and `forge-run.py` are byte-identical (`cmp`) to their
Codex copies. `slop-check --diff-base 7558323` reports no signs in 1 file. The full check log
(`/tmp/wf007-check3.log`) shows rc=0 at `81bad5b` with 2 skips (prompt evals, generated-gates). I did
not re-run it. Bypass and location probes were run as library and CLI scripts against throwaway
repositories in `/tmp`. Those repositories were deleted afterwards, the worktree stayed clean, and
the suite logs are in `/tmp/wf007-eval2/`.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 68 ACs PASS (QE round 3, `qe-report.md` round 3, "AC table"), and my suite re-runs agree. Checked directly: **AC-4.3/6.4/6.6** (attempt 1's open question). A `lease_expired` task asked to go `resolve → ready`, with or without `attempt=lost` and effects, is refused with `invalid_transition` / `reconciliation_required` (`recovery.py:614-618`). From `needs_human`, `ready` requires the explicit `attempt=lost` plus every effect (`recovery.py:625-648`). **AC-2.5/2.7 (amended)**: from a subdirectory and from a linked worktree the store resolves to the same `<common>/wellforge/run-state/runstate.sqlite3`. With a pre-existing 0755 `wellforge/`, `doctor` exits 0 and the parent is untouched, while `run-state/` is 0700 and the db/wal/shm are 0600. A loose `run-state/` is reported (`permissions_loose`) and its mode is not changed. A symlinked `run-state/` is refused with `store_inaccessible` and nothing is written. A stray old `runstate.sqlite3-wal` gives `store_relocated` (exit 3) from the worktree, and `doctor` reports the same. Thin: **AC-9.6**: `AGENTS.md:70` still says the store lives "at `<git-common-dir>/wellforge/runstate.sqlite3`", which is the withdrawn location, while `AGENTS.md:151` gives the new one. **AC-9.5**: there is no automated test (`check-all.sh` has no Groma step). It rests on QE's `groma view`, and the round-2 Groma texts are "tool-produced" only by the main loop's account (`decisions.md`, fix round 2, "correction by the main loop"). **AC-10.1**: still resolvable only through `needs_human` plus a person. |
| Spec fidelity / no drift | 20 | 3 | 3 | 12.0 | Attempt 1's deciding drift is fixed. The second amendment is withdrawn (`plan.md:476-484`). `lifecycle.py:45-69` has no `recovery_required → ready/open` by a person. I re-ran attempt 1's bypass and it is refused, and I found no indirect route (see Findings). The CONTRACT.md/runtime README edits are now recorded (`decisions.md`, eval 1 entry). Remaining drift is documented and harmless, but it changes behaviour and has no recorded maintainer approval, in a round the maintainer scoped as a cut-back: **(1)** `recover` now moves lapsed-lease tasks of non-open runs (`recovery.py:445-454`). **(2)** `resolve` to `closed` of a waiting run now succeeds over `pending`/`ready` tasks (`recovery.py:722-738`), whereas at `1849f5f` every task had to be terminal, as `close_run` (`store.py:570-590`) still requires. This loosens a run-close invariant despite the maintainer's "closing a run must not bypass invariants". QE asked for a maintainer acknowledgement of both (`qe-report.md` round 3, "Scope additions"), and none is recorded. **(3)** The plan's run lifecycle `open ↔ recovery_required`, `recovery_required → needs_human` (`plan.md:232-234`) is only partly built. No code moves a run to `needs_human` (`_record_run` is the only run mover, `recovery.py:382-401`), so the rows at `lifecycle.py:48,50,51` are dead, and a run in `recovery_required` can never reopen. This is documented as a known limit in the leases ADR. Smaller recorded additions: `lease_in_force`, the fallback `.forge/state` symlink refusal, and `store_relocated` on `-journal`. |
| Test quality | 20 | 4 | 3 | 16.0 | 2,458 checks. The round-2 negative tests are table-driven over state × flags and compare whole-store snapshots to prove nothing was written (`forgerun-recovery.test.py:1444-1551`, `:1503-1507`). There are named direct and indirect bypass checks (`:1444`, `:1549`, `:1634`). QE killed 15/15 mutants of the maintainer guards. Crash tests use real `os._exit` kills at named points, and both crash and concurrency ran 20/20. **No `mutation.json`.** Mutation evidence is partial: guards, recovery and CLI only, while export, import, location, migrations, leases and replay still have no mutation pass. That was attempt 1's request and it was not done. The round-2 negative tests were test-after (`decisions.md`, fix round 2, "note (TDD)"). The concurrent-export test is still timing-probabilistic. The `unstarted` list that the new admin close emits is never asserted, and its `ready` case is built with raw SQL on a task with no attempt history (`:1700-1716`), so the realistic case is untested (see Findings). |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Standard library only. `resolve` does every check in one `BEGIN IMMEDIATE` transaction, and a refusal writes nothing. `ValueError` separates usage errors from state refusals (`recovery.py:565-586`). The location boundary uses `lstat` owner, kind and symlink checks. Attempt 1's `stop-verify.sh` overlap is fixed by design: the store now owns `run-state/` and never judges `wellforge/`. Nits: dead transition rows that name `recover` as their operation, which misleads readers of the table. `unstarted` also lists `ready` tasks that ran (reproduced). `close_run` returns no `unreconciled` field (it is in the journal only). `store.py` is 1,327 lines. Security lows are accepted (lstat-then-open by path). |
| Design fidelity (UI) | 15 | N/A | 3 | — | No `design.md`. Excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | Applies because `site/index.html` is in the diff. It adds one prose sentence (`site/index.html:683`), and `slop-check --diff-base 7558323` reports no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | The run trace `.forge/runs/2026-12-06T0900Z-implement-20261206.json` shows T1→T11 (backend-dev, devops for T10), QE ×3 and owasp-reviewer ×3, the eval 1 FAIL, `fix_rounds {used: 2, cap: 2, extensions: []}`, and the T5 drift recorded as withdrawn. Round 2 was authorized by the maintainer as the last round (`decisions.md`, "Maintainer decisions"), and the maintainer's spec/plan amendment `5aa6d50` came before the code `a32d5a0`. The full check ran alone at `81bad5b` (rc=0). Gaps: the round-2 agent hand-edited four Groma-owned files against the repo rule, and the main loop redid them with `groma edit`. The accidental `git checkout` is now in decisions.md but the trace still has `env_faults: []`, and neither incident is a `drift_event`. Round-2 tests were test-after. |
| **Total** | 110 applicable | | | **86.0/110 = 78.2/100** | |

**Verdict: FAIL.** The score is 78.2, below `pass_score` 80, normalised over 110 points of applicable
weight. Every applicable dimension is at or above its floor. Without ui_craft the total would be
76.0/100. The result again turns on spec fidelity: at 4 the total would be 81.8. The score equals
attempt 1's, but the reasons are different. Attempt 1's deciding issue is resolved. What holds spec
fidelity at 3 now is round-2 behaviour added without approval, plus plan-lifecycle rows that were
never built.

## Findings

- **Maintainer cut-back: met. No direct or indirect human bypass reproduced.** Probes run through
  the library with a FakeClock, plus the CLI:
  1. Attempt 1's bypass: a task goes to `recovery_required(lease_expired)` through a refused renew.
     Then `resolve ready` is tried plain, and again with `attempt=lost` and every effect. Both are
     refused with `invalid_transition`/`reconciliation_required`, and the state is unchanged.
  2. `resolve --run-id … open` on an open run is refused; only a waiting run is resolved.
     `resolve … open` on a `recovery_required` run is refused with `reconciliation_required`.
  3. Claiming a `recovery_required` task, or any task of a non-open or closed run, is refused.
     Adding a task to a closed run is refused, and so is re-adding the same ref after an
     administrative fail (`UNIQUE(run_id, ref)`).
  4. Administrative `failed` with `effects=`/`attempt=` gives a `ValueError`. Without them, the
     attempt stays `running`, the effect stays `unknown`, the old holder's `complete` and
     `confirm_effect` get `stale_lease`, and a later `recover` still lists the effect under
     `scanned.intended_effects`.
  5. In a non-open run, a lapsed lease is moved to `recovery_required(lease_expired)` while a live
     one is left alone. A probe that would answer `not_found` is never called (0 calls), and the
     task still cannot be made `ready` by a person. Resolving a task whose lease is still in force
     is refused, and so is closing the run while that task is live.

  Accepted by design, not a bypass: a library caller can supply its own `session_probe` or
  `verifier`. This is the caller's trust boundary (spec "Trust boundary"; WF-010). The CLI has no
  probe flag (`forge-run.py:174-175`).
- **Edge case reproduced: a `ready` task inside a non-open run, later reported as `unstarted`.**
  Steps: a task is `needs_human` in an open run. `recover(requested_plans={run: other})` moves the
  run to `recovery_required(plan_mismatch)`. A person then resolves the task to `ready` with
  `attempt=lost` and `effects={efA: not_done}`, which is allowed because `_resolve_task` does not
  check the run state. `resolve run closed` with result `completed` then succeeds, and the event
  lists that task as `unstarted` even though it ran an attempt (now `lost`) and had a decided effect.
  No work can be claimed, so this is not an eligibility bypass. But the closing event misdescribes
  what happened, and the result vocabulary lets `completed` close a plan-mismatched run in which
  nothing succeeded.
- **Spec fidelity (3/5): what would raise it to 4.**
  - Get a maintainer decision on the two round-2 additions, recorded in plan.md. Addition 1 arguably
    only applies AC-4.3/AC-6.1 to non-open runs. Addition 2 relaxes the run-close precondition.
    Alternatively, restrict addition 2 to `pending` tasks, or label `ready` tasks separately.
  - Either remove the unreachable run rows from `lifecycle.TRANSITIONS` or mark them as
    WF-009-reserved, so the table matches what is built.
  - Fix `AGENTS.md:70`. As written it points agents and people at the withdrawn path, and any tool
    that creates a file there (for example `sqlite3 <path>`) would trigger `store_relocated` on
    every later operation.
- **Docs consistency (focus item).** The leases ADR is now coherent: Decision `:16`, Option A
  `:28`, the first amendment `:98` (restated) and the fix-round-2 amendment all say that only
  reconciliation makes a task `ready` or a run `open`, and that a person can make a task `ready`
  only from `needs_human`. `AGENTS.md:152` agrees, and so does idempotency ADR `:39`. README,
  FEATURES, PLAN, the observability skill, the Groma container/storage-engine docs, the storage ADR
  (`:16,:27,:29,:47,:253`, including the corrected "not used" claim) and PLUGIN-MIGRATIONS all
  carry the new location. The one remaining inconsistency is `AGENTS.md:70`.
- **Store location requirements: met** (probes above; QE round 3 also probed `-journal`, a
  directory-as-db, symlinked db and wal, and git 2.47.3). Foreign-owner refusal is shown only by
  the euid test, because no second uid was available. That is the same limit QE had.
- **Round-2 scope additions against "do not expand feature scope".** Addition 1 (`recover` records
  lapsed leases in non-open runs) adds no capability: it runs no probe, touches no attempt or effect,
  and is what AC-4.3 and AC-6.1 already require. I treat it as acceptable but unapproved.
  Addition 2 (administrative close over `pending`/`ready`) is new behaviour. It is the only way the
  maintainer-approved `recovery_required → closed` can work for a run that has pending later steps,
  since a person cannot end a pending task. But it does loosen a close invariant, and its `ready`
  half mislabels evidence (finding above). Both are documented in `decisions.md`, the leases ADR and
  QE round 3. Neither has the maintainer acknowledgement that QE asked for.
- **Test quality (4/5). No `mutation.json`.** To reach 5: run mutation over export, import,
  location, migrations, leases and replay; assert `unstarted` content, including a `ready` task
  with attempt history; make the concurrent-export check deterministic.
- **Trajectory (4/5).** Record the checkout incident and the Groma hand-edit correction in the
  trace (`env_faults`/`drift_events`), not only in decisions.md.
- **Status of attempt 1's findings.** The unapproved resolve extension is resolved (withdrawn and
  cut back, with negative tests). The contradictory ADR/AGENTS lease wording is resolved. The
  unrecorded CONTRACT/README edits are now recorded. The `stop-verify.sh` directory overlap is
  resolved by `run-state/` and verified. Trace-recorded incidents are partly resolved
  (decisions.md only). Mutation breadth is not addressed. The concurrent-export timing check is not
  addressed. The Groma "triggers" overstatement was not re-checked in depth; the round-2 Groma edits
  concern location and recovery text.

## Recommended next step
- FAIL. Fix rounds are exhausted (2 of 2, no extension recorded), so `/wellforge:implement` cannot
  open a third round without the maintainer's explicit extension. The maintainer has two options:
  - **Decide, without new code:** approve or reject the two round-2 additions in plan.md, and
    decide the `ready`-in-close / `unstarted` labelling. If both are approved, the remaining code
    work is small: `AGENTS.md:70`, the dead rows of `lifecycle.TRANSITIONS`, and an `unstarted`
    assertion. That needs a small, explicitly authorized extension round, then QE on the
    lifecycle, recovery and adr suites, then a re-eval. With spec fidelity at 4 the total would
    be 81.8.
  - **Or reject addition 2:** restrict the administrative close to `pending` tasks, or require
    terminal tasks and give people a `pending → cancelled` exit, which would be a spec change.
- T12 (closing task) stays open. The spec must not move to `done`.
