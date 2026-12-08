# Security review — WF-008 checkpoint 1, remediation round 2 (final)

Reviewer: wellforge:owasp-reviewer, read-only, diff 01f522d..e608bd0 (code 7b3d69f), 2026-12-08. Baseline: `security-report-checkpoint1-r1.md` N1–N5; scope plan §19.1.
Verdict: **PASS WITH NOTES** (trace `verdicts.security: "PASS"`) — 0 critical · 0 high · 0 medium · 2 new low; no blocking invariant violation.

- N1 fixed (`fence.py:263`, wall-clock exclusion removed; unreadable journals always block).
- N2 fixed (`fence.py:543-557` `read_journal_locked`; `quiesce.py:~782` proof re-read under `ops.lock`; read failure propagates).
- N3 partially fixed (`migrations.py:~314-353` guards on meta, journal, runtime_events, requests, executions, effects, historical runs, terminal attempts; SQLite's own UNIQUE text). `plans` unguarded — non-blocking debt (direct DB write access is outside §2/M1; a BEFORE INSERT abort would break the legitimate `INSERT OR IGNORE INTO plans`; recorded in decisions.md). Suggested follow-up: guard only `WHEN existing.content <> NEW.content`.
- N4 fixed (trigger `ob_unused_guard`, `obligations.py:472`, `quiesce.py:~783/796`: guarded must be `released`/`never_created`).
- N5 fixed (`obligations.py:717-718`).
- New-issue check: `read_journal_locked` has no deadlock or role bypass; N3 guards do not change legitimate legacy behavior.

Non-blocking technical debt (low): (1) `plans` unguarded; (2) `quiesce.py:~782` falls back to the stale snapshot when `fence is None` (test-only path); (3) guards ship in the unreleased V2 step only, so a pre-r2 dev/test v2 store lacks them.
