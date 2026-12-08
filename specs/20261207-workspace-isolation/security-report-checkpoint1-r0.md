# Security review — WF-008 checkpoint 1 (T1, T2, T4–T7), round 0

Reviewer: wellforge:owasp-reviewer, read-only, at 15642d6 (2026-12-08). Verdict: **REVIEW REQUIRED** — 0 critical · 0 high · 3 medium · 9 low.
Preserved verbatim in substance as the baseline for remediation round 1 (plan §19). Paths relative to `wellforge-plugin/scripts/`.

Correct as reviewed: fs.py descriptor-relative walks; Docker request construction (validated ids/names/paths, capped bodies, JSON depth, frames); fence ordering (`may_execute` fsynced before byte 1, failed journal write sends nothing); no credentials in journals/errors; SQL parameterized, trigger set sound for plan §7.3 M1.

## Medium
1. **[A05/A02] Docker socket ancestor chain, ownership and peer never validated** — `dockerapi.py:217-262`, `runtime.py:226,541,904`, `reconcile.py:74`. `fs.check_socket_path` has no production caller; `check_socket` is lstat + is-socket, not atomic with `connect()`; no owner/mode/peer-credential check. A local user swapping in a relaying socket sees container configs and attach-stdin credential bytes; continuity (daemon ID + sentinel) passes through a relay. Fix: call the chain check in `DockerClient.__init__` and `_Conn.connect`; verify peer via `LOCAL_PEERCRED`/`SO_PEERCRED`; record the resolved real path (macOS `/var` symlink).
2. **[A04/A07] Two unreconciled seal authorities** — `forgerun/recovery.py:452-500`, `forgerun/obligations.py:~560-600` vs `forgeworker/reconcile.py:~155`. `recover(reconcile_resources=True)` writes only the DB seal (`seal-<uuid>`), no `ops.lock`, no seal file, no controller termination: the fence ignores it (controller with valid lease may still mutate / write credentials) and the worker `reconcile_attempt` then refuses (`seal_not_adoptable`), stranding the attempt. Lease skip uses a pre-pass `now` (TOCTOU); NULL `lease_expires_at` is not-live in recovery but live in `_revalidate`. Fix: store side never seals; delegate to the worker protocol; re-read lease in the seal transaction, NULL = live.
3. **[A07 fail-open] `attested_loss` treats any connect failure as dead daemon** — `runtime.py:900-910`, `dockerapi.py:551`. All `DockerConnectError` are `connect_failed` incl. EACCES/EPERM; errno dropped. A live daemon the admin cannot open → retired, blocking obligations discharged. Fix: "no" only for ENOENT/ECONNREFUSED; carry errno; everything else unverified.

## Low
4. [A04] `procid.py:362-394` `signal_group_verified`: pidfd opened but unused (`killpg` by number); residual group-recycle window; no `getpgrp()==pid` guard here.
5. [A04] `inspector.py:113-150` confirm mode: one 404 → `removed` → `released` with continuity checked once per batch; re-check after each 404.
6. [A04] `forgerun/obligations.py:386` binding check passes when both digests are `None`; `:451` `str(exception)` returned in report.
7. [A05] `fence.py:777` daemon continuity silently skipped when no hook is configured.
8. [A05] `runtime.py:~716` unreadable canary state → `continuous`; add `canary_unverified`.
9. [A05] `fs.py:150-179` `open_file_at` checks only `mode & 0o022`, no `st_nlink`.
10. [A09] `fence.py:447` / `JournalRegistry.lookup`: unbounded appends vs 16 MiB read cap → one oversized journal makes every verifier `lock_owner_unidentified` (cross-attempt DoS, fails closed).
11. [A03] `dockerapi.py:425,440,461,926` `str.isdigit()` accepts Unicode digits; bare `ValueError` escapes typed errors.
12. [A08] `forgerun/migrations.py` triggers: no `recursive_triggers`; `INSERT OR REPLACE` deletes without DELETE triggers (bypasses `ob_no_delete`, `ob_graph`).
13. [A04] `runtime.py:_clean_one`, `quiesce.py:_remove_volume`: volume label check then delete by name, non-atomic.
14. [A02] `forgerun/obligations.py:record_credential_exposure`: free-text `declared_revocation`, `source_kind`, `scope_note` journaled unscreened.
