# QE report - WF-008 checkpoint 1, remediation r2 (final), targeted re-verification

Candidate d69f3e5 (= e608bd0 + generated codex-package commit; e608bd0 = code 7b3d69f on r1 candidate afdf677). Scope: `git diff 01f522d e608bd0` (N1-N5 + docs) plus the d69f3e5 package regeneration. Everything the diff does not touch reuses `qe-report-checkpoint1-r1.md` (the r1 report, copied unchanged). Measured from `git archive` into /tmp scratch; host = mise Python 3.13.18, SQLite 3.54.1, PYTHONDONTWRITEBYTECODE unset, WF_REQUIRE_STORE=1. `mise run check -- --quick` not run here (main loop).

## QE verdict: PASS (production mode, measured at d69f3e5)

No blocking invariant violations. One process defect and one non-blocking debt recorded below.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| d69f3e5 vs e608bd0 | only generated package | only 2 files differ, both under wellforge-codex-plugin (migrations.py, obligations.py copies); no other path changed, so the host results below (taken from the e608bd0 tree) apply to d69f3e5 | ok |
| Codex package == fresh generation | empty `diff -rq` | `generate.py --package` (repo .venv, pyyaml) into scratch: `diff -rq` against d69f3e5's wellforge-codex-plugin empty; marketplace.json identical; same generation vs e608bd0 differs in exactly those 2 files (the stale copies) | ok |
| forgeworker host | 0 failed | fence 408, quiesce 233, reconcile 272 | ok |
| forgerun host | 0 failed | obligations 350, obligations-api 385, v1client 228, migrations 41, db 93, store 170, recovery 487, replay 85, crash 317, concurrency 51, cli 195, effects 407, idempotency 257, leases 217, lifecycle 113, location 150, import 191; export 95 (repo venv) | ok |
| Linux container fence (uid 1000, uv:debian, managed Python on tmpfs, source read-only) | 0 failed | fence 408 passed, 0 failed | ok |
| WF-007-era tests untouched | empty diff | `git diff --stat 01f522d e608bd0 --` over all 17 forgerun/forgeworker-era files present at 303562b (cli ... store, forgerun_driver.py, forgerun_testlib.py) is empty. The 6 test files that changed are all WF-008-added (obligations-api, obligations, obligations-mutants, v1client, fence, quiesce) | ok |
| N1 unreadable journal always blocks (no wall-clock exclusion) | negative test fails without fix | mutant restoring mtime-vs-start exclusion: fence 405/3 failed (3 r2 N1 checks) | ok |
| N2 unused proof read under ops.lock | negative test fails without fix | mutant using the pass's earlier snapshot: quiesce 231/2 failed (append-between-read-and-proof; read happened inside an ops.lock hold) | ok |
| N3 REPLACE/UPSERT guards on remaining v1 tables | negative test fails without fix | mutant disabling one guard (executions attempt_id UPDATE): v1client 12 failed; all guards off: v1client 97 failed (migrations suite does not catch it, v1client does) | ok |
| N3 legacy behavior preserved | v1 client, OR IGNORE plans, plain duplicate text/mapping | v1client 228/0: pre-migration v1 and raw connections; `INSERT OR IGNORE INTO plans` of a stored plan still ignores (row unchanged), v1 and v2 clients store the same plan again and create the run; non-colliding REPLACE/UPSERT insert; plain duplicate gives `UNIQUE constraint failed: requests.request_id`; replay identical | ok |
| N3 `plans` exemption accurate | only gap, justified | decisions.md entry matches the code comment (migrations.py 312-314). Verified by inspection: forgerun-recovery.test.py:966-968 drops every trigger on `plans` and then damages a plan (:977-998), and the legacy `INSERT OR IGNORE INTO plans` collides by design (v1client:448). Guarded tables: meta, journal, runtime_events, requests, executions, effects, historical runs, terminal attempts; `tasks` also unguarded (decisions.md, no historical tasks, obligation tasks already guarded). `plans` and `tasks` are the only gaps. I did not execute a build with a `plans` guard to watch the recovery suite fail | ok (see debt 1) |
| N4 unused requires settled (`released`) guard | negative tests fail without fix | three mutants: quiesce proof accepts `held` -> quiesce 1 failed; obligations.py `_unused_proof` accepts `held` -> obligations-api aborts with `invalid_transition (ob_unused_guard)`; schema trigger ob_unused_guard accepts `held` -> obligations 1 failed ("not unused while guarded is held") | ok |
| N5 declared_revocation ref secret-screened | negative test fails without fix | mutant removing `_has_secret_shape(ref)`: obligations-api 3 failed (secret-shaped reference refused; nothing written/journaled) | ok |
| Other r1 checks (gates, mutant sweep, AC sweep, exploratory) | unchanged by diff | not repeated, per instruction | n/a |

## Blocking invariant violations
None.

## Non-blocking technical debt
1. `plans` (and `tasks`) remain replaceable by a writer with direct DB access (N3 partial, outside the plan 2/M1 threat model); recorded in decisions.md for the maintainer. Accuracy of the justification confirmed by inspection only (see row).
2. N4a mutant (obligations.py `_unused_proof`) is caught as an uncaught `StoreError` abort of the api suite rather than a counted FAIL line; it still turns the suite red (rc 1), but a dedicated check at that layer would be cleaner. The N4c schema-trigger mutant is caught by `forgerun-obligations`, not by `-api`.
3. The N3 all-guards-off mutant is not caught by `forgerun-migrations` (41/0); coverage sits entirely in v1client.

## Process defect
The round-2 code commit 7b3d69f changed `wellforge-plugin/scripts/forgerun/{migrations,obligations}.py` without regenerating wellforge-codex-plugin, so e608bd0 would have failed `codex-plugin.test.py` ("committed package == a fresh generation") and the `--quick` check. Caught by the main loop; fixed in d69f3e5 (generator output only, verified above). The dev agent's own quick-check run was reported as an env fault (yaml missing from PATH) which masked this. Remedy: a dev task touching plugin scripts must run the generator and the codex-plugin test with the repo venv on PATH before handing over.

## Environment faults
None observed. (`timeout` absent on macOS and `-B` vs "bytecode unset" were harness slips of mine, re-run without; scratch dirs removed, no __pycache__ in the worktree.)

## Tests added
None (round-2 tests came with 7b3d69f; spot-mutation proved them). owasp-reviewer: r1 security pass already covers N1-N5 as findings; a re-check of the r2 diff is the reviewer's call, nothing new in auth/input surface beyond N5's stricter validation.
