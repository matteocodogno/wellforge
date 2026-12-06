## QE verdict: FAIL        (measured at b88ba9a; code revision fa71746, later commits are specs/ only, confirmed with git)

Full mode, production tier. Python 3.13.18 from the repo `.venv`, SQLite 3.54.1 (`PATH=$PWD/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1`).
The full `mise run check` was NOT re-run, as instructed (earlier run at this revision: rc=0, 2 skipped, /tmp/wf007-check.log).
The tree was left as found: `git status --short --ignored` before and after shows only the pre-existing ignored `.venv`, `groma/.groma-state`, `__pycache__` dirs. No commit. This file is the only file written.

### Blocked / not executed (first lines, as required)
- AC-9.5 Groma "via the tool": the Groma artifacts exist (`groma/systems/wellforge/containers/run-state-store/`, 10 files, +181 lines), but `groma` is not on PATH, so I could not run the tool's validation or confirm they were produced by it. BLOCKED (artifact presence verified only).
- Linux CI behaviour of the real GitHub runner: not executable here. I reproduced the CI commands in `ghcr.io/astral-sh/uv:debian` (git 2.47.3, aarch64, root) instead; see D1/D2.

### Verdict table
| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgerun suites on host (14 + install + adr) | all green | 16/16 rc=0: cli 151, concurrency 49, crash 306, db 93, export 84, idempotency 254, import 191, leases 217, lifecycle 96, location 65, migrations 34, recovery 343, replay 85, store 170, install 15, adr 81 (2,234 checks, 0 failed) | PASS |
| AC-10.12 repeat runs | 20 consecutive | forgerun-crash 20/20, forgerun-concurrency 20/20 (306/0 and 49/0 each time) | PASS |
| Existing behaviour (AC-8.1, AC-9.3) | unchanged | run-report 69/0, forge-state 303/0, workflow 993/0, workflow-compat 164/0, workflow-prose 92/0, harness-conformance 57/0, harness-contract 51/0, harness-matrix 19/0, harness-runtime 90/0, codex-plugin 25/0 | PASS |
| `git diff --stat 7558323..b88ba9a` over wellforge-plugin/commands, hooks, agents | empty | empty | PASS |
| WF-005 interface unchanged | no code diff | `adapters/runtime/**`, `wellforge_harness/contract.py`, `*.schema.json` untouched; only prose in `adapters/contract/CONTRACT.md` (+8/-4) and `adapters/runtime/README.md` (+6/-3) marking persistence/recovery as built | PASS |
| Docker T7 depth boundary (decisions.md gap a) | forgerun-import green, 64 MiB stack | 191 passed, 0 failed, rc=0 | PASS |
| All forgerun suites in Linux container (managed 3.13, aarch64, root) | green | cli 150, concurrency 49, crash 306, db 92, idempotency 254, import 191, leases 217, lifecycle 96, migrations 34, recovery 343, replay 85, store 170, install 15, adr 81 green; **export 83/1 failed, location 60/3 failed** | FAIL (D1, D2) |
| Mutation: idempotency / effect gating / event terminal (gap b) | killed | 14 of 19 killed; 5 survivors analysed: 3 equivalent, 1 no-op mutant, 1 real test gap (T-gap-1) | PASS with note |
| Mutation: CLI exit-code mapping (gap b) | killed | 9 of 13 killed; 4 survivors = test gaps (T-gap-2) | PASS with note |
| Mutation: recovery race / probe failure / SQLite gate (gap c, AC-10.13) | killed | 28 of 28 killed | PASS |
| Exploratory CLI run (linked worktree, store, perms, refusals) | per brief | all as specified except D3/D4 minor notes | PASS |
| AC coverage | 68/68 | 67 executed PASS, 1 BLOCKED (AC-9.5 tool provenance); spec has 68 distinct AC ids (the brief says 73) | see table |
| CI wiring of the new suites | green on a clean managed Python | forgerun-export fails without pyyaml (D1) | FAIL |

### AC-by-AC (suite names are `forgerun-<x>.test.py` in wellforge-plugin/scripts/tests/ unless noted)
| AC | Verdict | Evidence |
|---|---|---|
| 1.1 plan bound, bytes+hash stored, invalid refused | PASS | store suite; manual: `run create` returned plan_sha256 0d9e12da... = plan file hash |
| 1.2 plan immutable, recovery uses stored plan, plan_* reasons | PASS | recovery + store suites; recover report `plans.<run>.source = stored, status ok` |
| 1.3 unknown step refused | PASS | manual: `task add --ref nosuchstep --ref-kind step` -> not_found, exit 1 |
| 1.4 run id shape + randomness, concurrent creation | PASS | concurrency, crash, store; id `2026-12-06T12-12-12Z-implement-20261206-x-49b61f61` |
| 2.1 stdlib sqlite3, state+event in one transaction | PASS | crash (mid_txn_after_state / after_event), idempotency, leases, store |
| 2.2 journal append-only (triggers) | PASS | db suite (UPDATE/DELETE attempts refused) |
| 2.3 constraints as DB constraints | PASS | db, store |
| 2.4 schema version, migration race, interrupted migration, newer refused no write | PASS | migrations suite; manual: user_version=99 -> schema_unsupported exit 3, file sha unchanged (cf6457cd94ac) |
| 2.5 one store under git common dir, any worktree/subdir | PASS | location suite; manual: create from linked worktree, repeat from main repo returned same run; file at `repo/.git/wellforge/` |
| 2.6 no silent fallback | PASS on host; FAIL in git 2.47 | host: garbage, foreign DB, newer schema, unreadable dir all exit 3 with no `.forge` and no second DB. **Broken `.git` pointer file falls back on git 2.47.3 (D2)** |
| 2.7 0700/0600, looser reported not changed | PASS | manual: dir 700, db 600, -wal/-shm 600 (info `permissions.checked`); chmod 644 -> reported in `loose`, mode still 644 |
| 2.8 never committed; fallback self-ignoring; store_tracked | PASS | manual: nothing under `repo`/`wt` work trees, git status clean; non-git fallback `.forge/state` 0700, db 0600, `.gitignore` = `*`; location suite for store_tracked |
| 2.9 settings applied and read back | PASS | db suite; info shows wal, synchronous 2, fullfsync 1, foreign_keys 1, busy 5000 |
| 2.10 no write txn across external work | PASS | idempotency (two-process test) |
| 2.11 ADR content | PASS | forgerun-adr 81/0 |
| 2.12 SQLite >= 3.51.3 | PASS | db suite; manual: shim 3.51.2 -> sqlite_unsupported exit 3 before any file (no `.git/wellforge`, no `.forge`); system python3 (3.51.0) refused exit 3; mutants on threshold (3.51.2, 3.51.4, disabled, allowlist) all killed |
| 3.1 never touches specs/ | PASS | db suite (no writer under specs/); `grep` of package finds no spec path writes |
| 3.2 closed state sets + transition table | PASS | lifecycle 96/0, store |
| 3.3 reasons closed set, exits are transitions | PASS | lifecycle |
| 3.4 terminal only from adapter session_ended; lost is reconciliation | PASS | lifecycle, recovery; manual second session_ended recorded as after_terminal evidence only |
| 3.5 failed attempt never overwritten | PASS | lifecycle, store, migration triggers |
| 4.1 lease fields, monotonic token, renewal keeps token | PASS | leases 217/0; manual claim token 1, 3 s expiry |
| 4.2 holder/token/expiry checked in same txn; stale_lease, lease_expired | PASS | leases; manual: renew after expiry -> lease_expired exit 1 |
| 4.3 expiry -> recovery_required, only recovery -> ready | PASS | leases, idempotency; manual task moved to recovery_required(lease_expired) |
| 4.4 stale live worker refused (two processes) | PASS | concurrency, leases |
| 4.5 injectable clock, no sleeps | PASS | db, leases (suite asserts no sleep) |
| 4.6 ADR states fencing limits | PASS | forgerun-adr |
| 5.1 runtime event dedupe/conflict/seq/terminal | PASS | idempotency; manual: dup -> recorded:false, other payload -> conflict exit 1, second session_ended not a terminal |
| 5.2 request_id + fingerprint | PASS | idempotency; manual: same id+payload returns same run, other payload -> conflict |
| 5.3 effect intent/confirm/conflict | PASS | idempotency; manual intent + completion refused while intended, allowed after confirm |
| 5.4 no universal hash key | PASS | idempotency |
| 5.5 no exactly-once claim | PASS | forgerun-adr |
| 6.1 recovery finds expired, unfinished executions, unconfirmed intents | PASS | recovery; manual `scanned` listed the candidate, the unfinished execution and the intended effect |
| 6.2 read-only probe, only observations resolve, exception/timeout inconclusive, race re-verified | PASS | recovery; 28/28 mutants killed |
| 6.3 verifier outcomes, unknown -> needs_human | PASS | recovery; manual (no verifier): effect -> unknown, task -> needs_human(execution_status_unknown) |
| 6.4 ready only with resolved attempt and no unresolved intent | PASS | recovery (mutants "unresolved -> ready" killed) |
| 6.5 idempotent recovery | PASS | recovery; manual second pass `changed:false` |
| 6.6 human resolution explicit, who + decision | PASS | recovery; manual `resolve --decision failed --resolved-by alice` recorded |
| 7.1 replay reproduces state | PASS | replay 85/0; manual `replay --verify` identical (93 events); a corrupted row gives differences and exit 1 |
| 7.2 deterministic JSONL, single snapshot | PASS | export 84/0; manual two exports `cmp` identical |
| 7.3 v3 trace accepted by run-report / forge-state; open run refused | PASS | export suite (needs pyyaml, see D1); manual trace has no fabricated fields (verdicts, started, finished only) |
| 7.4 exports derived, atomic publish | PASS | export, crash (kill before rename, stale temp swept) |
| 7.5 WF-006 fixture, rounds/extensions preserved | PASS | import, export |
| 8.1 old behaviour unchanged | PASS | run-report 69/0, forge-state 303/0 untouched |
| 8.2 import provenance, nothing invented | PASS | import 191/0; manual import of wf006-trace.json: 55 facts, sha recorded |
| 8.3 historical read-only, distinguishable | PASS | import |
| 8.4 import twice no-op, conflict on different file | PASS | import; manual second import `imported:false` |
| 8.5 v1/v2/v3, malformed, unknown schema | PASS | import (also 64 MiB stack in Docker) |
| 8.6 historical export carries original hash | PASS | import, export |
| 9.1 library first, CLI parity | PASS | cli 151/0 (every verb vs API) |
| 9.2 stdlib only, SQLite prerequisite | PASS | cli; system python refused explicitly |
| 9.3 no existing command/hook/agent changed | PASS | empty diff over commands, hooks, agents; observability SKILL.md +15 lines is a pointer only |
| 9.4 Codex regenerated, install/drift pass | PASS | codex-plugin 25/0, forgerun-install 15/0 (host and container) |
| 9.5 Groma covers new components | BLOCKED | artifacts present; Groma tool unavailable to verify provenance or validity |
| 9.6 docs updated | PASS | grep hits in AGENTS.md, docs/FEATURES.md, README.md, docs/plans/PLAN.md, PLUGIN-MIGRATIONS.md, site/index.html (+1 sentence), observability SKILL.md |
| 10.1 dispatch kill | PASS | crash 306/0 |
| 10.2 completion kill | PASS | crash |
| 10.3 handoff kill | PASS | crash |
| 10.4 mid-txn kills | PASS | crash |
| 10.5 N concurrent claimers, one lease | PASS | concurrency 49/0 |
| 10.6 duplicate event, request conflict, stale holder, expiry with live worker | PASS | concurrency, idempotency, leases |
| 10.7 plan identity during recovery | PASS | recovery |
| 10.8 worktrees share, repos do not | PASS | location; manual |
| 10.9 schema/storage failures | PASS on host | migrations, crash, location, concurrency (but see D2 on git 2.47) |
| 10.10 export failures | PASS | crash, concurrency |
| 10.11 expired renewal refused, stays recovery_required | PASS | leases; manual |
| 10.12 20 consecutive runs | PASS | 20/20 for crash and concurrency |
| 10.13 unsupported SQLite, probe failure paths, reconciliation race | PASS | db, recovery; independent mutation 28/28 (probe timeout/raise/invalid -> not_found/ended, no race check, each race field removed, threshold 3.51.2/3.51.4/off); manual shim |

### Re-verification of decisions.md gaps
(a) T7 Linux Docker depth boundary: forgerun-import 191/0 with `--ulimit stack=67108864`, rc=0. Closed. All other suites in the container: see D1/D2 (export, location) - everything else green.
(b) T4 / T8 test-after, own mutants (scripts in /tmp/qe/mutate.py, run on a /tmp copy, never in the worktree):
- Store idempotency set: 14 killed / 19 valid. Survivors: "other-operation not conflict" (equivalent: the fingerprint includes the operation name), "seq == last accepted" (equivalent: an equal seq is caught earlier by the existing-row check; last_seq starts at -1), "terminal overwrite allowed" (equivalent: the role is already computed, the SQL guard is defence in depth), "terminal-after-terminal" (my mutant was a no-op), and **"complete gate: `unknown` effect not blocking" (real gap T-gap-1)**: no test pins that an effect in state `unknown` blocks `complete`. Probably unreachable through the holder path (the lease is gone once an effect is `unknown`), so low.
- CLI exit mapping: 9 killed / 13. All exit-class mutants (store error always 1 / always 3, usage 2 -> 1, unavailable 3 -> 1, doctor unavailable, dry-run applies, claim/renew duration dropped, error JSON shape) killed. **Survivors (T-gap-2)**: "not ok -> exit 0", "replay differences not failing", "doctor failure not failing", "run close success exit 1" - exit 1 for a failed `replay --verify`/`doctor` and exit 0 for a successful `run close` are not asserted by forgerun-cli (only the cli-vs-API result parity and a few exit codes are). I confirmed by hand that replay with differences exits 1 and prints the report, so behaviour is right today; the tests would not catch a regression.
(c) T5: recovery race, probe-failure and SQLite-threshold paths 28/28 killed (list above); AC-10.13 closed.

### Defects
1. **D1 (FAIL, CI wiring) forgerun-export fails on a clean uv-managed Python.** `forgerun-export.test.py` feeds the export to `forge-state.py`, which needs pyyaml to read spec frontmatter (without it it warns "pyyaml unavailable" and treats the spec as production tier, so the done gate is False). `.github/workflows/ci.yml:1414` runs it as `uv run --managed-python --python 3.13 python ...` with the comment "Standard library only, no pyyaml", and `scripts/check-all.sh` `forgerun_py` has the same uv fallback without `--with pyyaml`. Repro: `docker run --rm -v "$PWD":/w:ro ... ghcr.io/astral-sh/uv:debian sh -c 'cp -r /w /tmp/w && cd /tmp/w && uv run -q --no-project --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-export.test.py'` -> `FAIL: ...the gate is decided by them (QE PASS, tasks done: it passes) want True got False`, 83 passed 1 failed; with `--with pyyaml` 84/0. The host run passes only because `.venv` has pyyaml. Root cause: the suite has an undeclared pyyaml dependency and the CI step and the check-all fallback do not provide it. Owner: devops (add `--with pyyaml` to the CI step and the `forgerun_py` uv branch, fix the comment), and backend-dev if the suite should refuse loudly without pyyaml. New since the fix? Missed earlier (never ran in a clean env).
2. **D2 (FAIL, product, medium-low) a repository with a broken `.git` pointer falls back to `.forge/state` on git 2.47.3.** `location.py:68` treats any 128 + "not a git repository" stderr as "outside git". git 2.56 (host) says "gitfile does not point to a valid repository" for `.git` containing `gitdir: /nonexistent/elsewhere`, but git 2.47.3 says "fatal: not a git repository: /nonexistent/elsewhere", so a fallback store is created inside a (broken) repository, against AC-2.6 and the module's own docstring. forgerun-location in the container: 60 passed, 3 failed ("git failing for another reason is not 'outside git' -> store_inaccessible", "a broken repository got no fallback store", "...no .forge directory"). Root cause: classification by message text that differs across git versions. Fix direction (not applied): decide "outside git" from the absence of any `.git` entry up the tree (or the exact message form without a path), not from the substring. Owner: backend-dev. Also affects any CI runner whose git is 2.47-like; the same suite would be red there. Missed earlier (the host git is newer).
3. **D3 (low, doctor diagnostics)** `doctor` reports `migration_pending` (exit 1) for a store file that every other verb refuses as `store_corrupted` (exit 3): a foreign DB with `user_version 0`, or our tables with `user_version 0`; and reports `store_absent` for an existing store directory that is unreadable (chmod 000), where `info` says `store_inaccessible` (exit 3). Misleading hint, not a safety issue. Owner: backend-dev.
4. **D4 (test gaps, low)** T-gap-1 and T-gap-2 above (survivors of my mutants). Owner: backend-dev (tests only).
5. **Observation O1 (not a defect, for the WF-009 author)**: `resolve --decision failed` on a task whose effect is `unknown` leaves that effect unresolved forever; later `recover` lists it under `scanned.intended_effects` with no candidate task. Visible, never silently hidden; AC-6.4 only constrains `ready`.

### Environment faults
None. The two container failures were checked: D1 reproduces from a clean env deliberately matching CI (root user was not the cause: `forgerun-db`/`cli`/`crash` pass as root), D2 reproduces with `git --version` 2.47.3 directly.

### Tests added
None (the brief restricts writes to this file). Mutation scripts live in /tmp/qe/ (outside the worktree).

### Commands (reproduce)
- Suites: `for t in wellforge-plugin/scripts/tests/forgerun-*.test.py scripts/tests/forgerun-install.test.py scripts/tests/forgerun-adr.test.py; do python $t; done`
- 20x: `for i in $(seq 20); do python wellforge-plugin/scripts/tests/forgerun-crash.test.py; done` (same for concurrency)
- Docker: the brief's command for forgerun-import; all suites via the same wrapper looping over `forgerun-*.test.py`.
- Mutation: /tmp/qe/mutate.py (store|cli), /tmp/qe/mutate2.py, /tmp/qe/mutate3.py against a /tmp copy.
- Exploratory: /tmp/qe/ex1..ex4.sh against /tmp/qe/ex.

### Recommendations
- owasp-reviewer pass recommended: the feature takes JSON/file/path inputs (trace import, export target paths, `--file`), writes files with permissions, shells out to git with a filtered environment, and is a trust-boundary story (store file permissions, no tamper-proofing). Run it before release.
- Route: D1 -> devops (rigor-tiers: a CI break, no fix round needed for the product), D2 -> backend-dev (counts as a fix round), D3/D4 -> backend-dev (can ship with a recorded follow-up at the maintainer's call). AC-9.5: re-run QE for that single row after the Groma tool is available.

---

# Round 2 (2026-12-06) - re-verification after fix round 1

## QE verdict: PASS        (measured at bf867aa; code revision 1849f5f, later commit is specs/ only, confirmed with `git diff --stat 1849f5f HEAD`)

Full mode, production tier. Python 3.13.18 `.venv`, SQLite 3.54.1. The full `mise run check` ran alone at bf867aa (rc=0, 2 skipped, /tmp/wf007-check2.log) and was not repeated. Tree clean before and after (`git status --short` empty; this section is the only edit, uncommitted). Round 1 above is kept unchanged.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgerun suites + install + adr on host | all green | 16/16 rc=0: cli 173, concurrency 49, crash 306, db 93, export 95, idempotency 257, import 191, leases 217, lifecycle 96, location 78, migrations 34, recovery 343, replay 85, store 170, install 20, adr 81 (2,288 checks, 0 failed); codex-plugin 25/0 | PASS |
| Same 16 in Linux container as ci.yml now says (git 2.47.3, clean uv-managed 3.13, `--with pyyaml` only on export and install, 64 MiB stack) | 16/16 | 16/16 green: db 92, location 76, migrations 34, lifecycle 96, store 170, leases 217, idempotency 257, recovery 343, replay 85, export 95, import 191, cli 171, crash 306, concurrency 49, install 20, adr 81 (was: export 1 failed, location 3 failed) | PASS |
| AC-10.12 crash and concurrency repeats | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| AC-9.5 Groma via the tool | every forgerun path mapped | `mise run groma -- view --plain run-state-store` (groma.md 0.8.0) lists container run-state-store with 8 components over forge-run.py, export.py, hooks.py, recovery.py, replay.py, canonical.py, db.py, store.py; the component docs name all 14 package files and forge-run.py (location, migrations, importer, lifecycle, errors, clock, __init__ are covered by their component docs); the tool's scan left the tree clean. `groma lint` exits non-zero repo-wide on "possible duplicates" (advisory, includes unrelated files and two forgerun pairs flagged "not identical"); it is not a mapping check | PASS |
| Mutation, CLI exit-code mapping (D4) | killed | 13 of 13 (was 9 of 13): replay/doctor failure exit 1, not-ok exit, close success exit 0 now killed | PASS |
| Mutation, new CLI input path | killed | 5 of 7 killed (cap check, bounded file read, NaN guard, depth scan x2). Survivors: unbounded stdin read (cap is still enforced right after the read, only memory differs for an endless pipe: low test gap) and removal of the OSError/ValueError wrapper (equivalent, `main` catches ValueError as usage) | PASS |

### Defect re-verification (own probes, scripts /tmp/qe2/p.sh)
| Item | Probe | Result |
|---|---|---|
| D1 CI pyyaml | container run above with ci.yml's exact flags | fixed: export 95/0; the suite now exits 2 without pyyaml (per decisions) |
| D2 broken gitfile on git 2.47 | `.git` = `gitdir: /nonexistent/elsewhere` in the container (location suite 76/0) and on host git 2.56 | fixed: `store_inaccessible`, nothing created (`ls -A` shows only `.git`) |
| D3 doctor classification | our tables with `user_version 0`; unreadable store dir | `doctor` exit 3, `schema`: `store_corrupted`; `store`: `store_inaccessible` (same as the other verbs) |
| D4 test gaps | mutation above | fixed (13/13); `unknown`-effect gap covered by a raw-SQL test (state unreachable via the holder path, as noted) |
| L1 export mode | `umask 0`, export jsonl + trace | files 0600 |
| L2 absolute import source | import `/tmp/qe2/x/ext/t.json`, export jsonl + trace | 0 occurrences of the path in either export; header has `source_outside_worktree: true`; the store keeps the full path by design |
| L3 CLI input | 200,000-deep, 300 KB, NaN via `--data`, `event ingest --file`, `import`, stdin | no traceback in any case: oversize and depth -> `payload_too_large` / `trace_invalid(too_deep)` exit 1, NaN and malformed -> exit 2 |
| L4 git env | `GIT_CEILING_DIRECTORIES` and `GIT_DISCOVERY_ACROSS_FILESYSTEM=0` inside a repo, also ceiling at the repo with start in a subdirectory | store created under `.git/wellforge`, no `.forge` fallback |
| L5 fallback symlink escape | `ng/.forge -> outside`, and `ng/.forge/state -> outside` | `store_inaccessible` "resolves outside the project directory", outside directory stays empty |

### AC table (68 ids)
All 68 AC ids are PASS: the 67 from round 1 re-ran green on the new revision (counts above), and AC-9.5 moved from BLOCKED to PASS (Groma tool run). AC-2.6 / AC-10.9 (the D2 and L4 cases) and AC-7.3 (export suite on a clean Python) are now also proven on git 2.47 and in the clean container. AC-1.x 1.1-1.4, 2.1-2.12, 3.1-3.5, 4.1-4.6, 5.1-5.5, 6.1-6.6, 7.1-7.5, 8.1-8.6, 9.1-9.6, 10.1-10.13: PASS.

### Observations (no defect)
- `export` creates a missing parent directory with the process umask (777 under `umask 0`); only the exported files are forced to 0600. The caller chose the target directory; noted, not filed.
- O1 (an `unknown` effect stays unresolved after a human `resolve ... failed`) is now documented as a known limit in the leases ADR.

Defects: none open. Blocked: none. Environment faults: none. owasp-reviewer pass is still recommended before release (trace import, export paths, input parsing, symlink handling, git subprocess environment).

---

# Round 3 (2026-12-06) - final candidate, after eval 1 and fix round 2

## QE verdict: PASS        (measured at 81bad5b; code revision a32d5a0, `git diff --stat a32d5a0 HEAD` = decisions.md only)

Full mode, production tier. `.venv` Python 3.13.18, SQLite 3.54.1. The full `mise run check` ran alone at 81bad5b (rc=0, 2 skipped, /tmp/wf007-check3.log) and was not repeated. Tree clean before and after (`git status --short` empty; this section is the only edit, uncommitted). Rounds 1 and 2 are kept above.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgerun suites + install + adr on host | all green | 16/16 rc=0: cli 183, concurrency 51, crash 317, db 93, export 95, idempotency 257, import 191, leases 217, lifecycle 102, location 150, migrations 34, recovery 401, replay 85, store 170, install 20, adr 92 (2,458 checks, 0 failed) | PASS |
| Other suites on host | green | codex-plugin 25, run-report 69, forge-state 303, workflow 993, workflow-compat 164, workflow-prose 92, harness-conformance 57, -contract 51, -matrix 19, -runtime 90: all 0 failed | PASS |
| 16 forgerun suites in Linux container with ci.yml flags (git 2.47.3, clean managed 3.13, `--with pyyaml` only on export/install, 64 MiB stack) | 16/16 | 16/16: db 92, location 148, migrations 34, lifecycle 102, store 170, leases 217, idempotency 257, recovery 401, replay 85, export 95, import 191, cli 181, crash 317, concurrency 51, install 20, adr 92 | PASS |
| AC-10.12 repeats | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| Existing behaviour | unchanged | diff 7558323..HEAD over commands, hooks, agents, adapters/runtime: 1 file, 6+/3- (adapters/runtime/README.md prose only) | PASS |
| Mutation of the maintainer guards (own, /tmp copy, restored) | killed | 15 of 15 killed | PASS |
| AC-9.5 Groma | mapped via the tool | `mise run groma -- view --plain run-state-store`: 8 components over forge-run.py and the package files; tree unchanged by the tool | PASS |

### Maintainer requirements, own probes (scripts /tmp/qe3/p12.sh, p3.sh, loc.sh)
Resolve cut-back (CLI, real 1 s leases, no probe):
- Task in `recovery_required` (after a refused expired renew): `resolve --decision ready` (even with `--attempt lost` and every effect named) -> `invalid_transition`, reason `reconciliation_required`. Only `recover` leaves that state.
- After `recover` (no probe) the task is `needs_human(execution_status_unknown)`; `ready` without `--attempt lost` -> `attempt_unresolved`; without naming the effect -> `effect_unresolved`; with an unknown effect id -> `effect_unresolved`; only the full explicit form (`--attempt lost` plus every effect) succeeds, journalled as human evidence (`answer: human`, never a probe finding).
- `--attempt` or `--effects` with `failed`/`cancelled` -> usage error (exit 2): an administrative end cannot pretend to reconcile.
- Administrative `failed` over a task with a running attempt and an `unknown` effect: attempt stays `running`, effect stays `unknown`, event carries `administrative: true` and the `unreconciled` list; the task cannot be claimed again (`task cannot move from failed to claimed`); a later `run close` lists the same `unreconciled` set in `run.closed` and in the JSONL export.
- Run in `recovery_required(plan_corrupted)` (stored plan altered in a /tmp store): `resolve --run-id ... open` -> `reconciliation_required`; `closed` while tasks are `recovery_required` -> refused ("a run is not closed over work it would hide"); after ending A and B administratively, `closed` over the never-started task succeeds with `unreconciled` and `unstarted` recorded; claiming the pending task afterwards -> refused (closed run); attempts/effects left as they were (`running`/`intended`, `claimed`).
- Resolving a run that is `open` (the "resolve run while a task is recovery_required" indirect route) -> refused: only a waiting run is resolved.
Location (host git 2.56, and the suite on git 2.47.3):
- Pre-existing `wellforge/` at 0755 (as `stop-verify.sh` leaves it): `info` and `doctor` ok, `loose: []`, parent untouched (755), `run-state/` 700, db 600.
- `run-state/` at 0755: reported in `permissions.loose`, `doctor` fails `permissions_loose`, mode not changed.
- Symlinked `run-state/`: `store_inaccessible` "resolves outside the git common directory", nothing written to the target. Symlinked db, symlinked `-wal`, db that is a directory: `store_inaccessible` "private boundary is not safe". `doctor` classifies the same.
- Old-location database (and a stray old `-journal`): `store_relocated` (exit 3) from the main repo and from a linked worktree; `doctor` reports `location: store_relocated`; nothing created (`ls` shows only the old file).
- One store for the main repo, a subdirectory and a linked worktree (same run read from all three; no other db files).
- Non-git fallback unchanged in spirit: `.forge` 755 (project dir), `.forge/state` 700, db 600.
- Foreign owner: not testable here (not root); covered by the suite's euid comparison (forgerun-location.test.py:232-245) - verified by reading and by the suite passing, not by a real foreign uid.

### Scope additions, judged against "do not expand feature scope"
1. `recover` moves a lapsed-lease `claimed`/`running` task of a non-open run to `recovery_required(lease_expired)`. Judgement: acceptable. It runs no probe, resolves nothing, touches no attempt or effect, creates no attempt, and only records an expiry that AC-4.3 already defines for open runs; without it a waiting run with a stale-leased task could not be closed at all, so it is a consequence of the cut-back, not a capability. Worth a one-line maintainer acknowledgement because it widens `recover`'s scan (it is recorded in decisions.md and the ADR).
2. Administrative close of a waiting run over never-started tasks (`pending`, `ready`), listed as `unstarted`. Judgement: acceptable. Tasks that never ran have no attempt to reconcile, stay unclaimable, and are named in the event; in-flight and waiting tasks still block the close (mutants killed). It does not let a run hide work. `ready` tasks (reconciled but not re-claimed) are treated like pending ones; their prior attempt evidence remains in the journal.
Neither adds a way to make execution eligible again or to hide evidence.

### AC table (68 ids)
All 68 PASS on 81bad5b. The amended texts: AC-2.5 (`<git-common-dir>/wellforge/run-state/`, shared by all worktrees, any subdirectory): PASS (probe f, location 150/0 host, 148/0 container). AC-2.7 (private dir 0700, files 0600, shared parent not judged or changed, looser reported not changed, old-location db detected and refused as `store_relocated`): PASS (probes a, b, e). AC-2.6/AC-10.9 (no fallback; refusals create nothing): PASS (symlink, relocated, directory-as-db). AC-3.2/3.3/3.4/6.2/6.4/6.6 (lifecycles, reasons, probe-only resolution, ready only after resolution, explicit human resolution): PASS with the cut-back semantics above (lifecycle 102/0, recovery 401/0, 15/15 mutants). AC-9.5: PASS. All other ids unchanged from rounds 1 and 2 and re-run green (counts above): 1.1-1.4, 2.1-2.4, 2.8-2.12, 3.1, 3.5, 4.1-4.6, 5.1-5.5, 6.1, 6.3, 6.5, 7.1-7.5, 8.1-8.6, 9.1-9.4, 9.6, 10.1-10.13.

### Notes (no defect)
- Nothing in WF-007 moves a run to `needs_human`; `needs_human -> open` for runs is exercised only through raw-SQL state in tests (documented as a known limit). Not a defect, but WF-009 owns that path.
- A run closed administratively with `result` `completed` over unreconciled work is allowed and carries the `unreconciled` list; the result vocabulary does not force `partial`. Caller policy (WF-010), noted.

Defects: none open. Blocked: none. Environment faults: none. owasp-reviewer pass remains recommended before release (symlink/owner handling, input parsing, import/export paths).

---

# Round 4 (2026-12-06) - final candidate, after eval 2 and remediation round 3

## QE verdict: PASS        (measured at 4406e9c; code revision 3b3cfc9, `git diff --stat 3b3cfc9 HEAD` = decisions.md only)

Full mode, production tier. `.venv` Python 3.13.18, SQLite 3.54.1. The full `mise run check` ran alone at 4406e9c (rc=0, 2 skipped, /tmp/wf007-check4.log) and was not repeated. Tree clean before and after (`git status --short` empty; this section is the only edit, uncommitted). Rounds 1-3 are kept above; all earlier evidence was re-run from scratch, nothing carried over.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgerun suites + install + adr on host | all green | 16/16 rc=0: cli 185, concurrency 51, crash 317, db 93, export 95, idempotency 257, import 191, leases 217, lifecycle 109, location 150, migrations 34, recovery 487, replay 85, store 170, install 20, adr 92 (2,554 checks, 0 failed) | PASS |
| Other suites on host | green | codex-plugin 25, run-report 69, forge-state 303, workflow 993, workflow-compat 164, workflow-prose 92, harness-conformance 57, -contract 51, -matrix 19, -runtime 90: 0 failed | PASS |
| 16 forgerun suites in Linux container, ci.yml flags (git 2.47.3, clean managed 3.13, `--with pyyaml` on export/install only, 64 MiB stack) | 16/16 | 16/16: db 92, location 148, migrations 34, lifecycle 109, store 170, leases 217, idempotency 257, recovery 487, replay 85, export 95, import 191, cli 183, crash 317, concurrency 51, install 20, adr 92 | PASS |
| AC-10.12 repeats | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| Mutation of the round-3 guards (own, /tmp copy, restored) | killed | 11 of 11 killed (run_closed guard, ready-outside-open-run guard, completed refusal, attempts_exist block, history query, abandonment, abandonment reason, ready listing, ready attempt history, in-flight blocking, ADMIN_CLOSE_RESULTS) | PASS |
| Round-3 scope (`git diff a32d5a0 3b3cfc9`) | only authorized scope | code touched: `recovery.py`, `lifecycle.py`, `replay.py` (one reason column), `forge-run.py` (help text), Codex copies of these (regenerated); tests; AGENTS.md:70, docs/FEATURES.md, two ADRs, one Groma overview, spec/plan/tasks/decisions. `location.py`, `db.py`, `store.py`, `migrations.py`, `errors.py`: no diff | PASS |
| Permission handling unchanged | no change | zero diff in `location.py`/`db.py`/`migrations.py`; location suite 150/0 host, 148/0 container; round-3 probes of loose/symlink/relocated all still pass in the suite | PASS |
| AGENTS.md:70 path | `run-state/` path | line 70 now reads `<git-common-dir>/wellforge/run-state/runstate.sqlite3`; remaining old-path mentions grep as deliberate "moved from"/earlier-location text only | PASS |
| Docs/ADR alignment | consistent | AGENTS.md rule, FEATURES.md, storage ADR `invalid_transition` row and leases ADR (administrative closure, task resolve validates its run) all state the AC-6.7/6.8 behaviour; forgerun-adr 92/0 | PASS |
| Groma | mapped via the tool | `mise run groma -- view --plain run-state-store`: container with 8 components over the package; tree unchanged by the tool. The changed `recovery.md` overview is stated to be tool-produced (`groma edit`); I cannot re-derive that provenance, only that the tool reads it | PASS |

### AC-6.7 / AC-6.8 probes (own CLI run, real 1-5 s leases; /tmp/qe4/p.sh, p2.sh)
Setup: run with A (running, effect unknown), Rd (made `ready` by an explicit resolve while the run was open: attempt lost, effect decided), P (pending, never claimed), L (claimed, 5 s lease), E (running); stored plan then altered so `recover` puts the run in `recovery_required(plan_corrupted)`.
- Recover on a non-open run (AC-6.7): pass 1 with L's lease still live changed only the run and left L alone; after the lease lapsed, pass 2 recorded exactly one thing, L -> `recovery_required(lease_expired)`. Run state unchanged, no task made ready, no new attempt (attempts table unchanged: 4 rows), no probe called (CLI has none), journal shows only `recovery.task_state`.
- Person makes a task ready in a non-open run (needs_human task E, run `recovery_required`): refused `run_not_open`; reopening the run: refused `reconciliation_required`. Eval 2's reproduced edge case (a task that ran, resolved to `ready` while its run waits) is therefore refused.
- Any decision on a task of a closed run (`cancelled`, `ready`): refused `run_closed`.
- Administrative close, result `completed`: refused `completed_not_administrative` (before and after the blockers were cleared); with tasks still `recovery_required`/`needs_human`: refused (open_tasks).
- Pending-with-attempts blocks: in a separate store a `pending` task given an attempt by raw SQL (state unreachable through the API) makes the close fail `attempts_exist`, run and task unchanged.
- Close with result `escalated` after A, E, L were ended administratively: run `closed`/`escalated`; P (never executed) -> `cancelled` with `state_reason = abandoned_unstarted` and its own replayable event; Rd stays `ready`, listed under `ready` with its full attempt history (`attempt ... seq 1 lost`); no attempt row changed (running, lost/execution_unobservable, running, claimed as before); the unresolved effects and open attempts are listed under `unreconciled`; no harness terminal fabricated; claiming P or Rd afterwards -> `invalid_transition` (closed run); `replay --verify` identical (57 events, 0 differences, 0 problems).
- The old `unstarted` field is gone from the event (replaced by `abandoned`/`ready`), so the misdescription eval 2 found cannot recur.

### AC table (68 ids + AC-6.7, AC-6.8 = 70)
All 70 PASS on 4406e9c. New: AC-6.7 (recovery records an expired lease on non-open runs as an operational fact only; ready only while the run is open; administrative ends in any non-closed run; nothing resolved in a closed run): PASS (probes above; recovery 487/0; mutants 11/11). AC-6.8 (administrative closure only over terminal / never-executed pending / ready; abandonment recorded; ready listed with attempt history unchanged; classification by attempt history; never `completed`; no fabricated terminal; attempts and effects preserved; nothing becomes eligible; in-flight and waiting tasks block): PASS. Re-run green and unchanged in substance: 1.1-1.4, 2.1-2.12 (2.5/2.7 per amended text, location 150/148), 3.1-3.5, 4.1-4.6, 5.1-5.5, 6.1-6.6, 7.1-7.5, 8.1-8.6, 9.1-9.6, 10.1-10.13. AC-3.2/3.3 (lifecycle table and closed reason sets) cover the new `pending -> cancelled(abandoned_unstarted)` transition (lifecycle 109/0).

### Notes (no defect)
- `pending` with attempts is unreachable through the API (a claim leaves `pending`); the guard is defensive and proven by raw SQL and mutants.
- `ready` tasks in a closed run stay `ready` by design (AC-6.8: not changed, accounted for); a reader of task states alone sees them as eligible, the closed run is what makes them unclaimable. The close event carries the explanation.
- Run states `needs_human` and run `recovery_required -> open` remain unreachable/known limits (WF-009); deferred follow-ups in decisions.md are unchanged and not WF-007 defects.

Defects: none open. Blocked: none. Environment faults: none. owasp-reviewer pass remains recommended before release.

---

# Round 5 (2026-12-06) - final candidate, after eval 3 and remediation round 4

## QE verdict: PASS        (measured at 45c8d3b; code revision 9ef0cde, `git diff --stat 9ef0cde HEAD` = decisions.md only) - with one open test-coverage finding (T-gap-3), see below

Full mode, production tier. `.venv` Python 3.13.18, SQLite 3.54.1. The full `mise run check` ran alone at 45c8d3b (rc=0, 2 skipped, /tmp/wf007-check6.log) and was not repeated. Tree clean before and after (`git status --short` empty; this section is the only edit, uncommitted). Rounds 1-4 are kept above. Earlier evidence was not reused; everything below was re-run.

Acknowledgement: rounds 3 and 4 confirmed that a suite passed and mutation-checked the guards the developer had just written. They did not treat AC-6.4 as an invariant over every input of the "ready" decision, which is how the capped list slipped through. This round attacks the invariant itself, independently of `forgerun-effects.test.py`.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgerun suites (15 + effects) + install + adr on host | all green | 17/17 rc=0, 2,928 checks, 0 failed: cli 185, concurrency 51, crash 317, db 93, effects 375, export 95, idempotency 257, import 191, leases 217, lifecycle 109, location 150, migrations 34, recovery 487, replay 85, store 170, install 20, adr 92 | PASS |
| Other suites on host | green | codex-plugin 25, run-report 69, forge-state 303, workflow 993, workflow-compat 164, workflow-prose 92, harness-conformance 57, -contract 51, -matrix 19, -runtime 90: 0 failed | PASS |
| Same in Linux container with ci.yml's exact flags (git 2.47.3, clean managed 3.13, `--with pyyaml` on export/install only, 64 MiB stack; `forgerun-effects` step present in ci.yml:1416) | all green | 17/17: db 92, location 148, migrations 34, lifecycle 109, store 170, leases 217, idempotency 257, effects 375, recovery 487, replay 85, export 95, import 191, cli 183, crash 317, concurrency 51, install 20, adr 92 | PASS |
| AC-10.12 repeats | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| Round-4 scope (`git diff 3b3cfc9 9ef0cde`) | only authorized scope | code: `store.py`, `recovery.py` (+ Codex copies, regenerated), new `forgerun-effects.test.py`, ci.yml (+3, the new suite), check-all.sh (the suite name), two ADR amendments, spec-dir records. No diff in `lifecycle.py`, `replay.py`, `location.py`, `db.py`, `migrations.py`, `errors.py`, `forge-run.py`; permission handling unchanged. The `unreconciled` change is additive | PASS |
| AC-6.4 as a general invariant, own probes | invariant holds | 39/39 probe checks passed (script /tmp/qe5/inv.py), see below | PASS |
| Mutation of the invariant guards (own, /tmp copy, restored) | all killed | 10 of 11 killed by the dev suites; M2 survives the suites but my probes kill it (T-gap-3) | PASS with finding |
| Audit table vs code (grep of LIMIT, slices, fetchmany, islice in forgerun/) | complete | every site classified in decisions.md matches the code; no missed truncation | PASS |

### AC-6.4 invariant: every path that can make a task claimable or create an attempt
Enumerated by grep of every write to `tasks.state` / `INSERT INTO attempts` / `INSERT INTO tasks`:
1. `store.claim` - the only statement that creates an attempt (`store.py` INSERT INTO attempts), and the only way into `claimed`. Guard: a database query over every attempt of the task (`_unresolved_of_task`, `COUNT(*)` in the same `BEGIN IMMEDIATE` transaction), applied from `pending` and from `ready`, after the lifecycle check.
2. `recovery._record` (-> `ready`): complete effect set over every attempt of the task at scan, race compare over the same set, and an in-transaction guard that refuses `ready` while any effect is unresolved.
3. `recovery._resolve_task` (-> `ready`): complete set from an unbounded query joined over every attempt, decided in the same write transaction; only the refusal's list is cut (20) and reports `total`/`truncated`.
4. `recovery._resolve_run` (open / closed): reopen needs no waiting tasks; closure never makes anything ready (abandons never-executed pending tasks only), existence checks via COUNT.
5. `store.close_run`, `complete`: terminal moves only; `complete` still checks the completing attempt's effects (by design).
6. `store.add_task`: creates `pending` tasks with no attempts and so no effects; `importer`: historical runs, no tasks; `replay`: builds rows in memory, verified to write nothing (snapshot equal before/after).
No other statement writes `ready`, `pending` (apart from insert) or `claimed`.

Own probes (library, plus CLI for the 25-effect case; a real SQLite store each; no timing):
- Cardinality 1000: with 1000 effects (task `needs_human` after `recover`), deciding all but the first, a middle, the last, position 21 and position 980 -> each refused `effect_unresolved` with `total=1`; state unchanged, no second attempt, 1000 still unresolved. Deciding the first 20 -> refused with `total=980`, `truncated=true`. Deciding all 1000 -> `ready`, 0 unresolved; the claim then creates attempt 2.
- Older attempt: after a legitimate second attempt, one effect of attempt 1 forced back to `intended` (and in a second run to `unknown`) while attempt 2 has no effects: `recover` leaves the task `needs_human(effect_outcome_unknown)`, `resolve ready` with `{}` is refused, and a task forced to `ready` or to `pending` by raw SQL is refused at `claim` (`effect_unresolved`, attempt count stays 2).
- `recover` with a verifier at cardinality 1000: `unknown` returned for the first, middle or last effect -> never `ready`, one effect left unresolved, no second attempt; verifier `done` for all 1000 -> `ready`, 0 unresolved.
- Stale holder after `ready` (old token): `record_effect_intent`, `confirm_effect`, `complete`, `renew` all refused `stale_lease`; after a re-claim the old token is refused too.
- Other routes: `close_run` and `resolve run open` refused with an unresolved task; administrative `failed` over 30 unresolved effects keeps all 30 unresolved, the task stays `failed` and cannot be claimed, and the `run.closed` record carries `effects_total=30`, `effects_truncated=true` with 20 listed.
- Concurrent processes released together by a `multiprocessing.Barrier` (fork, each process its own connection, no timing): 12 trials, each with 2 partial resolvers (all but one effect decided), 3 claimers and one recover (unknown verifier), plus a full resolver on odd trials. Result: attempt 2 existed in exactly the 6 trials with a full resolver, in every case with 0 effects undecided; no partial-only trial ever got a second attempt. 0 violations.
- CLI: 25 effects, `resolve --effects` with 20 of them -> exit 1, `effect_unresolved`, `total 5`; `task claim` -> refused; all 25 -> exit 0 `ready`; claim -> attempt seq 2.

### Mutations (own, against a /tmp copy, never the worktree)
| Mutant | Result |
|---|---|
| M1 `LIMIT 20` reintroduced in `_unresolved_effects` | KILLED (effects suite) |
| M2 `_unresolved_effects` looks at the latest attempt only (resolve path) | **SURVIVED the dev suites**; my probe kills it (older-attempt `resolve ready` with `{}` would succeed) |
| M3 resolve decides on the first 20 of the list | KILLED |
| M4 recover scan sees only the latest attempt's effects | KILLED |
| M5 recover's in-transaction `ready` guard removed | KILLED |
| M6 claim guard removed | KILLED |
| M7 claim guard ignores `unknown` | KILLED |
| M8 claim guard latest attempt only | KILLED |
| M9 `_bounded` reports the shown count as total | KILLED |
| M10 claim guard disabled via a first-page total | KILLED |
| M11 resolve ignores `unknown` effects | KILLED |
Kill count against the developer suites: 10 of 11. With my probe script added: 11 of 11.

### Findings
- **T-gap-3 (test coverage, owner backend-dev, no product defect):** no test in the suites exercises `resolve --decision ready` on a task whose unresolved effect belongs to an OLDER attempt while the latest attempt has none (M2). The product is correct (my probe passes against the real code; the claim guard would additionally refuse the task if it were wrongly made ready, so no second attempt could follow), but a regression there would turn a task `ready` with an unresolved effect, which is the literal AC-6.4 statement, and nothing in CI would notice. Recommended test: build attempt 2 as in my probe (/tmp/qe5/inv.py, "older-attempt" block) and assert `resolve ready` with `{}` is refused. I did not add it because this round may write only qe-report.md. The caller decides whether to close it before release; I verified the behaviour itself, so the verdict stays PASS.
- Observation: `complete` still refuses only on the effects of the attempt being completed. That is by design (it concerns that attempt, not eligibility), and eligibility is held by the claim guard.
- Observation: `DETAIL_LIMIT` bounded lists (20) are used only in error details and closure records and always carry `total`/`truncated`; every decision site uses `COUNT(*)`, `EXISTS` or the full list. `[:10]`/`[:20]` in `store.py:140`, `db.py`, `migrations.py` are schema/corruption diagnostics, not eligibility.

### AC table (70 ids)
All 70 PASS on 45c8d3b. AC-6.4 and AC-6.3 (effect intents resolved before `ready`, regardless of count, order, limits or pagination): PASS by the probes above and the 375-check effects suite, with T-gap-3 noted. AC-6.1, 6.2, 6.5, 6.6, 6.7, 6.8 re-run green (recovery 487/0, lifecycle 109/0). AC-3.2-3.5 and 4.x (leases, stale tokens): PASS (leases 217/0; stale-holder probes). AC-5.x, 7.x, 8.x: replay 85/0, export 95/0, import 191/0 (additive `unreconciled` totals replay exactly). AC-2.x including 2.5/2.7 amended text: location 150/148, no code change. AC-9.x: codex-plugin 25/0, install 20/0, adr 92/0. AC-10.1-10.13: crash 317/0 and concurrency 51/0 at 20/20 repeats on host and green in the container.

Defects: none open. Blocked: none. Environment faults: none. owasp-reviewer pass remains recommended before release.

---

# Round 6 (2026-12-06) - final candidate after the T-gap-3 tests

## QE verdict: PASS        (measured at b1322a1; product code unchanged since 9ef0cde)

Full mode, production tier. `.venv` Python 3.13.18, SQLite 3.54.1. The full `mise run check` ran alone at b1322a1 (rc=0, 2 skipped, /tmp/wf007-check7.log) and was not repeated. Tree clean before and after (`git status --short` empty; this section is the only edit, uncommitted). Rounds 1-5 are kept above; evidence below was re-established at this candidate.

Scope check: `git diff 9ef0cde b1322a1 -- wellforge-plugin/scripts/forgerun wellforge-plugin/scripts/forge-run.py` is empty (0 lines). The three files changed since 9ef0cde are `forgerun-effects.test.py` (+68), `decisions.md` and `qe-report.md`.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| 17 forgerun suites (incl. install, adr) on host | all green | 17/17 rc=0, 2,960 checks, 0 failed: cli 185, concurrency 51, crash 317, db 93, effects 407 (was 375), export 95, idempotency 257, import 191, leases 217, lifecycle 109, location 150, migrations 34, recovery 487, replay 85, store 170, install 20, adr 92 | PASS |
| Other suites on host | green | codex-plugin 25, run-report 69, forge-state 303, workflow 993, workflow-compat 164, workflow-prose 92, harness-conformance 57, -contract 51, -matrix 19, -runtime 90: 0 failed | PASS |
| Same in Linux container with ci.yml's flags (git 2.47.3, clean managed 3.13, `--with pyyaml` on export/install only, 64 MiB stack) | 17/17 | 17/17: db 92, location 148, migrations 34, lifecycle 109, store 170, leases 217, idempotency 257, effects 407, recovery 487, replay 85, export 95, import 191, cli 183, crash 317, concurrency 51, install 20, adr 92 | PASS |
| AC-10.12 repeats | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| T-gap-3 closed | M2 killed by the suites | M2 (resolve path looks at the latest attempt's effects only) applied to a /tmp copy: `forgerun-effects` now fails 375 passed / 16 failed. The new cases cover older-attempt `intended` and `unknown` effects, latest attempt with none and with one decided effect, through the library and through the CLI (`task resolve`), asserting refusal (`effect_unresolved`, total 3), the whole store snapshot unchanged, task still `needs_human`, no new attempt. Mutant restored | PASS |
| Invariant probes /tmp/qe5/inv.py against this candidate | 39 expected | 39 PASS, 0 FAIL (1000-effect cardinalities at every position, older-attempt intended/unknown, recover with verifier, stale holders, other paths, 12 barrier races with 0 violations) | PASS |

### AC table (70 ids)
All 70 PASS on b1322a1, unchanged in substance from round 5 (the product code is byte-identical) and re-run green with the counts above: AC-1.1-1.4, 2.1-2.12 (2.5/2.7 per the amended text), 3.1-3.5, 4.1-4.6, 5.1-5.5, 6.1-6.8 (AC-6.3/6.4 now additionally pinned for the resolve path with an older attempt, T-gap-3), 7.1-7.5, 8.1-8.6, 9.1-9.6, 10.1-10.13.

Defects: none open. Findings still open: none (T-gap-3 closed). Blocked: none. Environment faults: none. owasp-reviewer pass remains recommended before release.

---

# Round 7 (2026-12-06) - final candidate after remediation round 5 (test infrastructure only)

## QE verdict: PASS        (measured at ac9cdca; product code unchanged since 9ef0cde)

Full mode, production tier. `.venv` Python 3.13.18, SQLite 3.54.1. **Environment for this round: `PYTHONDONTWRITEBYTECODE` unset** - `env | grep PYTHONDONTWRITEBYTECODE` printed nothing and `sys.dont_write_bytecode` is `False` (rounds 1-6 ran with it set, which hid the bytecode defect eval 4 found; the host runs below therefore wrote real `__pycache__` files, as CI does). In the container `env` showed no such variable either (`env: []`). The full `mise run check` ran alone at ac9cdca with the variable unset (/tmp/wf007-check8.log: first line `PYTHONDONTWRITEBYTECODE=[unset] dont_write_bytecode=False`, last `rc=0 rev=ac9cdca`, 2 skipped); not repeated. Rounds 1-6 are kept above.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Scope: `git diff --stat b7f5cb9 ac9cdca` | only forgerun-cli.test.py + specs/ | 3 files: `forgerun-cli.test.py` (+41/-2), `decisions.md`, `eval-report-4-PASS-81.8.md` | PASS |
| Product code unchanged since 9ef0cde (`forgerun/`, `forge-run.py`, `wellforge-codex-plugin`, ci.yml, check-all.sh) | empty | 0 diff lines | PASS |
| 17 forgerun suites (incl. install, adr) on host | all green | 17/17 rc=0, 2,969 checks, 0 failed: cli 194 (was 185), concurrency 51, crash 317, db 93, effects 407, export 95, idempotency 257, import 191, leases 217, lifecycle 109, location 150, migrations 34, recovery 487, replay 85, store 170, install 20, adr 92 | PASS |
| Other suites on host | green | codex-plugin 25, run-report 69, forge-state 303, workflow 993, workflow-compat 164, workflow-prose 92, harness-conformance 57, -contract 51, -matrix 19, -runtime 90: 0 failed | PASS |
| 17 suites in Linux container, ci.yml's step commands (`uv run --managed-python --python 3.13`, `--with pyyaml` on export and install only; git 2.47.3; variable absent) | 17/17 | 17/17: db 92, location 148, migrations 34, lifecycle 109, store 170, leases 217, idempotency 257, effects 407, recovery 487, replay 85, export 95, import 191, cli 192, crash 317, concurrency 51, install 20, adr 92 | PASS |
| AC-10.12 repeats (host, variable unset) | 20 consecutive | crash 20/20, concurrency 20/20 | PASS |
| AC-6.4 invariant probes /tmp/qe5/inv.py at this candidate | 39 expected | 39 PASS, 0 FAIL | PASS |
| New bytecode filter in `forgerun-cli.test.py` | hides only the shim's own cache | see below | PASS |

### Review of the new filter (forgerun-cli.test.py, "unsupported SQLite: no file or directory created")
The filter drops from the tree listing only the directory `shim/sqlite3/__pycache__` itself and `.pyc` files directly inside it; everything else under the test root still counts. The suite also plants seven files and asserts that six are seen and the shim's own `.pyc` is not. My own check: I mutated the CLI (in a /tmp copy, restored) to write one stray artifact during an unsupported-SQLite run and re-ran the suite each time:
- stray file in the start directory: DETECTED; `__pycache__/x.pyc` inside the start directory: DETECTED; a store directory `.git/wellforge`: DETECTED; a `runstate.sqlite3` in the start directory: DETECTED;
- a non-`.pyc` file in the shim's own cache directory: DETECTED; a `.pyc` in a subdirectory of that cache directory: DETECTED; a `.pyc` in another cache directory of the shim tree: DETECTED;
- the shim's own `.cpython-313.pyc` directly in its cache directory: hidden, as intended (the only thing hidden). The residual limitation is that a stray `.pyc` placed exactly there would be ignored; that is the expected artifact and cannot be told apart.
(An earlier attempt of mine wrote probe files into the real stdlib `sqlite3/__pycache__` because the shim's `__file__` points at the real module; I removed those three zero-byte files, verified the stdlib directory is clean, and the suite results above were taken after that.)

### AC table (70 ids)
All 70 PASS on ac9cdca. The product code is byte-identical to the round-6 candidate; every AC re-ran green at the counts above, now with bytecode writing enabled: AC-1.1-1.4, 2.1-2.12 (2.5/2.7 per the amended text; the unsupported-SQLite "nothing created" check, AC-2.12/AC-10.13, now holds with and without the bytecode cache), 3.1-3.5, 4.1-4.6, 5.1-5.5, 6.1-6.8, 7.1-7.5, 8.1-8.6, 9.1-9.6, 10.1-10.13.

### Worktree state
After the runs I deleted the `__pycache__` directories they created (adapters, adapters/codex, wellforge_harness (3), gates/scripts, scripts, wellforge-plugin/scripts, forgerun, tests). `git status --short` shows only `qe-report.md` modified; the remaining ignored entries are `.venv/`, `groma/.groma-state/` and `.forge/runs/` (a trace file dated 14:03, not created by these runs).

Defects: none open. Findings: none open. Blocked: none. Environment faults: none. owasp-reviewer pass remains recommended before release.
