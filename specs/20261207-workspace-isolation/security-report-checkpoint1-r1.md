# Security review — WF-008 checkpoint 1, remediation round 1

Reviewer: wellforge:owasp-reviewer, read-only by inspection, candidate afdf677 (2026-12-08). Baseline: `security-report-checkpoint1-r0.md`.
Verdict: **PASS WITH NOTES** (trace: `verdicts.security: "PASS"`) — 0 critical · 0 high · 0 medium · 5 low.

## r0 findings
- M1 socket chain/owner/peer — **fixed** (`dockerapi.py:400-445`, `:222-250`, `:270`; `runtime.py` register/endpoint_policy/continuity).
- M2 two seal authorities — **fixed** (store side read-only; worker sole sealer; lease re-read under `ops.lock`; `lifecycle.lease_active`).
- M3 attested_loss fail-open — **fixed** (`runtime.py:947-967`, errno carried).
- #4 procid — partly fixed, residual recorded (no pidfd on macOS). #5, #6, #7, #8, #9, #11 — fixed. #10 — mostly fixed (see N1). #12 — partly fixed (see N3). #13 — partly fixed, residual recorded (no conditional DELETE). #14 — mostly fixed (see N5).

## New findings (all low)
- **N1 [A04/A07]** `fence.py:274` `_excluded`, `procid.py:271` `start_epoch`: on Linux a wall-clock step > 2 s can make an unreadable journal holding the target's registration be excluded → role_conflict protection lost. Fix: never exclude on wall clock (treat every unreadable journal as blocking), or compare boot-relative stamps.
- **N2 [A04]** `quiesce.py:322,356,765+`: the `unused` proof uses a journal snapshot read without `ops.lock`; a second verifier could create the tombstone meanwhile → orphan tombstone (guarded already settled). Fix: re-read the journal under `ops.lock` before emitting `tombstone_unused`.
- **N3 [A08]** `migrations.py:260-298`: REPLACE/UPSERT guards cover only v2 tables and obligation-carrying rows; v1 `journal`, `plans`, `runtime_events`, `requests`, `executions`, `effects`, historical runs, terminal attempts, `meta` remain replaceable on a connection with `recursive_triggers` off (FKs block rows with dependents). Needs direct DB write access (excluded by §2/M1). Not listed as a §19 residual. Fix: generic BEFORE INSERT/UPDATE OF key guards per v1 table.
- **N4 [A04, liveness]** `quiesce.py:740`: an `unused` tombstone whose guarded obligation later goes `held → unknown` makes `_settle_tombstone_for` return `tombstone_not_established`, and the UNIQUE(guards) index prevents a new tombstone → guarded obligation blocks until administrative retirement (fails closed).
- **N5 [A02]** `obligations.py:717` `_REVOCATION_REF`: the `declared_revocation` ref suffix is not secret-screened. Fix: apply `_has_secret_shape(ref)`.

## Notes
- attested_loss: ENOENT/ECONNREFUSED or another daemon ID still open the attested path (with admin authorization); C1 says socket unavailability never *independently* establishes loss — confirm that authorization + decommissioning evidence is the required other evidence and state it in §19 C1.
- `Fence.journal_event` is structurally sound (cannot write may_execute/outcome/lock/seal/registration/grant lines) but not semantic: a verifier can self-assert `adopted` and `barrier.canary(after_controller_dead=True)`. Defense in depth: check obligation ∈ attempt snapshot and controller recorded dead.
- `_StrictResponse` relies on CPython's private `_read_next_chunk_size`; add a test asserting the override is invoked.
- `runtime._observe` returns raw exception text (admin CLI only).
- §19 residuals acceptable; unrecorded: N1, N3, N4.
