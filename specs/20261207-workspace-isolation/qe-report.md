# QE report - WF-008 workspace and worker isolation, CHECKPOINT 1, REMEDIATION ROUND 1

State: checkpoint 1, remediation round 1 of 2. Candidate **afdf677** (immutable). Scope: T1, T2, T4-T7 plus remediation `efe06e6` (forgerun) and `58966bf` (forgeworker). Production tier, full mode (nothing advisory).
Baseline: `qe-report-checkpoint1-r0.md` (r0 PASS at 15642d6, kept untouched), `security-report-checkpoint1-r0.md` (3 medium + low findings).
Not in scope: T3, T8-T17 (not started; B2 is owned by T8/T13, see below).

HEAD note: `git rev-parse HEAD` was afdf677 at start. During the run HEAD advanced to b2e6b15 (adds only `specs/.../security-report-checkpoint1-r1.md`; `git diff afdf677 b2e6b15` = that one file). Every test, mutation and container run used `git archive afdf677` extracted to scratch, so it measured the candidate tree exactly. Only `mise run check -- --quick` ran in the worktree (at b2e6b15, code tree identical).

## Verification environment

- Host: macOS 26 (Darwin 25.3.0) arm64 Mac Studio; mise Python 3.13.18 (Clang 23.1.3), SQLite 3.54.1 (>= 3.51.3); `PYTHONDONTWRITEBYTECODE` unset (bytecode on) for all suite runs; `WF_REQUIRE_STORE=1`.
- Real runtime (read-only): Docker Desktop, Docker 28.5.1, API 1.51 (min 1.24), socket `~/.docker/run/docker.sock` (`WF_DOCKER_SMOKE_SOCKET`); kernel-reported peer uid=501, exe `/Applications/Docker.app/Contents/MacOS/com.docker.backend`, socket owner uid 501.
- Linux: `ghcr.io/astral-sh/uv:debian` (image d07f69407107), linuxkit 6.10.14 aarch64 under Docker Desktop, uv-managed Python 3.13.18 / SQLite 3.54.1 on `--tmpfs /tmp:exec`, `--user 0:0` and `--user 1000:1000`, tree mounted read-only and copied.
- Scratch: `/tmp/qe-wf008-r1-5v7kIl/` (suite logs `host-worker/`, `host-run/`, `linux-0.log`, `linux-1000.log`, `check-quick.log`, `mut1.out`, `rep-*.log`, `mutants.py`, `mut.py`, `probe_replace.py`). The worktree was never mutated; `__pycache__` removed from it (0 left); `git status` clean.

Evidence classes are kept apart: **F** = fake Engine API server over a real unix socket (kernel peer credentials are real, the daemon is not); **R** = real Docker Desktop, read-only endpoints only.

## QE verdict: PASS        (measured at afdf677; all checks executed, no failing row)

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Candidate identity | HEAD = afdf677 | afdf677 at start; docs-only b2e6b15 landed mid-run, all runs from `git archive afdf677` | ok |
| forgeworker suites, host (F) | all pass | base 273, dockerapi 353 (346 F + 7 R smoke), fence 407, runtime 352, quiesce 230, reconcile 272; 0 failed | ok |
| forgerun suites incl. WF-007 regression, host | all pass | cli 195, concurrency 51, crash 317, db 93, effects 407, export 95 (uv, pyyaml), idempotency 257, import 191, leases 217, lifecycle 113, location 150, migrations 41, obligations-api 383, obligations 350, recovery 487, replay 85, store 170, v1client 72; 0 failed | ok |
| Linux container uid 0 and uid 1000 (F) | all pass | every forgeworker + forgerun suite green at both uids (base 273, dockerapi 346, fence 407, runtime 352, quiesce 230, reconcile 272, obligations 350, obligations-api 383, v1client 72, recovery 487, crash 317, effects 407, export 95 ...); only platform/uid conditional counts differ from host (cli 193 at uid 0 vs 195, db 92, location 148 at root) = same as r0 | ok |
| Real Docker Desktop (R) | read-only endpoints + peer checks pass | 353/0 with smoke: real peer verified (chain, owner, uid+exe), wrong uid refused `peer_uid_not_allowed`, right uid wrong exe refused `peer_exe_mismatch`, read-only client cannot mutate | ok (local R only) |
| 5x repeat, race/crash suites | identical, no flake/hang | fence 407, runtime 352, dockerapi 346, quiesce 230, reconcile 272, forgerun-crash 317, concurrency 51, v1client 72, obligations 350, recovery 487: 5/5 runs each, 0 failed, run as 2 concurrent lanes (50/50 green) | ok |
| `mise run check -- --quick` | exit 0 | rc=0 "all run checks passed, 3 skipped" (root-render etc, prompt evals, generated-gates are --quick/off by default); all forgeworker/forgerun suites and forgerun-install `ok` | ok |
| r0 security: 3 medium (#1-#3) | fixed + negative test failing without the fix | fixed; 23 targeted mutants (A1 8, A2/A3 11, C1 4), all killed by the cited suite (table below) | ok |
| r0 security: lows #4-#14 | same | fixed; every one has >= 1 killed mutant, except one untested branch of #13 (see Q1) | ok, 1 test gap |
| Plan 19 A1 | endpoint chain, owner, mode, peer, allowlist, recorded, never skipped | implemented in `dockerapi.py` (EndpointPolicy mandatory, chain re-checked every connect, socket identity before/after connect, peer uid+exe, `DockerEndpointRefused`), `runtime.py` (recorded `peers`, realpath endpoint, `endpoint_changed`); 8 mutants killed | ok (R only for Docker Desktop) |
| Plan 19 A2 | one sealing protocol; crash tests converge | store/`recover` read-only report (`requires_worker_reconciliation`), worker sole sealer; reconcile suite G1 kills a real child process at 18 points (`before_seal_guard`, `before_seal_file`, `seal_file_before_journal`, `after_seal_file`, `after_seal_row`, store txn points, quiesce points): exit 77 each, next verifier converges, ONE seal id file/row/journal anchor, further reconcile is a no-op; 3+2 A2 mutants killed | ok |
| Plan 19 A3 | lease re-read in transition txn; no expiry = active; incomplete = active | `lifecycle.lease_active` single rule; 8 mutants killed (recovery, obligations-api, reconcile) | ok |
| Plan 19 A4 | replace bypass, skipped continuity, journal bound, ASCII digits | see replace-bypass row; continuity hook mandatory (L7 killed); journals bounded (6 mutants killed); ASCII (3 killed) | ok |
| SQLite replace bypass | INSERT OR REPLACE, REPLACE, UPDATE OR REPLACE, UPSERT, `recursive_triggers` off, released v1 client incl. pre-migration connections | forgerun-obligations runs the whole matrix at `recursive_triggers` 0 and 1 (exact guard asserted at 0); forgerun-v1client section 5 runs each statement on the released v1 connection BEFORE migration (cached statement) and after, plus a raw legacy connection with the pragma OFF; 11 replacement-guard mutants killed by obligations (2 of them also re-run against v1client alone and killed there; `runs_no_replace_ob_upd` is pinned only by obligations) | ok for v2 objects; see D1 for v1-owned tables |
| Plan 19 B1 | boot UUID authoritative, boottime diagnostic, clock-step regression | injected-clock regression in base (kern.boottime moved, same UUID = same epoch); mutant folding boottime into identity killed; real read on this host: bootsessionuuid and boottime both read, DarwinReader agrees with `sysctl` (F/host only; a real wall-clock step needs root and was not performed) | ok |
| Plan 19 B2 | plan says T8/T13 owns it | plan 6 + 19 B2 + tasks.md header say T8/T13; `negotiate(probe_network_name=)` is still opt-in in T4 code (as approved) | ok (see N2) |
| Plan 19 C1 | attested_loss refused while same daemon answers, sentinel missing too; EACCES/timeout never loss | only ENOENT/ECONNREFUSED or another daemon ID is "no"; 4 mutants killed (errno dropped, EACCES as no, any errno, wrong-ID accepted) | ok |
| Plan 19 C2 | terminal `unused`, evidence-gated, not from held | triggers `ob_unused`, `ob_unused_evidence`, `ob_unused_guard` + store proof + journal proof; 7 mutants killed; 2 survivors are redundancy (Q2) | ok |
| Plan 19 C3 | public journal API, validated, cannot fabricate | `Fence.journal_event` allows only `adopted` and `barrier.canary`, exact fields, verifier+seal holder; 3 mutants killed | ok |
| AC-13.7 WF-007 suites | diff vs 303562b = approved exceptions only | WF-007-era suites diffed vs 303562b: edits are only the r0-approved version literals (1 to 2), closed-set additions (`resource_unreconciled`), synthetic-v2 scaffolding replaced by real v2 + released v1 client (crash, db, export, import, leases, lifecycle, location, migrations, store, driver); r1 touched no WF-007-era test except the shared helper `forgerun_testlib.ob_insert` (adds `verb`/`suffix` args, a WF-008-added helper); cli, concurrency, effects, idempotency, recovery, replay untouched | ok |
| v1 compatibility | released v1 cannot violate invariants | v1client 72/0 host and Linux; v1 `complete` still refused by G2 after a REPLACE forge attempt | ok |
| forge-run.py / gates | unchanged | `git diff 303562b afdf677` on `forge-run.py`, `forge-state.py`, `gates/**`, plugin hooks/commands/agents: empty | ok |
| Codex package | generated, not hand-edited | `adapters/codex/generate.py --package` (uv + pyyaml) into scratch: `diff -rq` against `wellforge-codex-plugin` empty; forgerun copy under `wf-setup/project/.codex/wellforge/scripts/forgerun` identical to the plugin's (forgeworker is not shipped yet, T16) | ok |
| Wiring | each suite in check-all/CI | no suite added in r1; same 6 forgeworker + forgerun suites; `mise` check ran them all | ok |
| Mutation evidence | each fix fails without it | 73 distinct mutants in scratch copies: 70 killed, 3 survived (Q1, Q2 x2); plus 3 re-runs against v1client alone (2 killed, 1 survived = covered by obligations); one first attempt (nested transaction) was invalid and redone | ok |

## Mutation table (scratch copies of the full tree, one mutation each; each run against the named suites in order)

Killed by suite (fw = forgeworker, fr = forgerun):
- #1 M1 / A1: peer admits skipped, chain not re-checked per connect, socket swap undetected, unreadable exe admitted, no policy accepted, uid-only any peer, registration without peers, recorded-allowlist compare dropped: fw-dockerapi (6), fw-runtime (2).
- #2 M2 / A2 / A3: recover seals again, store `reconcile_attempt` seals (twice, second mutant after an invalid first), seal-step guard skipped, adopted anchor not journaled, no-expiry lease not active, no-evidence claimed not active, lease not re-read in transition, resolve rule, worker report lease, pre-check skipped: fr-obligations-api, fr-recovery, fw-reconcile, fw-fence.
- #3 M3 / C1: any errno is "no", EACCES is "no", errno dropped by the client, wrong daemon ID accepted: fw-runtime (4).
- #4 own-group `killpg`, pidfd liveness poll: fw-base (2). #5 no continuity re-check after a 404: fw-reconcile. #6 None digests accepted, raw exception text returned: fr-obligations-api (2). #7 no continuity hook skipped: fw-fence. #8 unreadable canary counted continuous: fw-runtime. #9 nlink unchecked, mode only write bits: fw-base (2).
- #10 fence journal unbounded, reserve removed, runtime journal unbounded, unreadable journals ignored, all unreadable excluded, scan cap tiny: fw-fence (5), fw-runtime (1).
- #11 Unicode digits in `_DIGITS`, `_VER`, lenient chunk size: fw-dockerapi (3).
- #12 each of the 11 replacement guards removed one at a time (`ob_no_replace`, binding, seal, retirement, exposure, tasks, attempts, runs, and the three UPDATE guards): fr-obligations (11); v1client independently kills `tasks_no_replace_ob` and `ob_no_replace` removals (re-run alone).
- #13 runtime clean no label re-read: fw-runtime; quiesce volume no re-read: fw-quiesce.
- #14 secret screen off, source_kind free, revocation free: fr-obligations-api (3).
- C2: three triggers removed (fr-obligations), operations_concluded unchecked, conflicting_id unchecked, guard state unchecked (fr-obligations-api), 409-only not required (fw-quiesce). C3: any event writable, extra fields, role unchecked: fw-fence (3). B1 boottime folded into boot session: fw-base. A3 take-over override not recorded: fw-reconcile. A1 bad runtime.json peers accepted: fw-runtime.
- Survived: see Q1, Q2.

## Defects

None. No failing check, no unproven done-when for the approved scope.

## Test gaps (low, owner backend-dev, no fix round needed unless the maintainer wants them)

- Q1 (#13): `Runtime._clean_one` branch "volume vanished between the first and the re-read" (`again is None` -> `absent`) has no test; mutant survives. Without the branch the code would hit an AttributeError, not a wrong deletion; the swap case (labels changed) is covered and killed.
- Q2 (C2): "held may not become unused" is enforced by three independent layers (lifecycle table, store `_target` check, trigger `ob_unused` via `ever_held`). Removing the first two (two mutants) survives because the trigger still refuses with the same code; no test pins each layer. Behavior is correct, defence in depth is only partly pinned.

## Drift and decisions needed (maintainer / architect; not QE defects)

- **D1 (open, needs a ruling): v1-owned tables stay replaceable.** Probe (`probe_replace.py`, v2 store, plain sqlite3 connection, `recursive_triggers` 0): `INSERT OR REPLACE` into `journal`, `plans` and `runs` runs without error, so the v1 append-only/historical/terminal triggers (`*_no_delete`, `runs_historical_no_delete`, `attempts_no_delete`) can be bypassed by a writer with DB access. The agents recorded this in decisions.md ("REPLACE guards NOT added for v1-owned invariants"); the independent security review lists it as its N3 and notes it is not a plan 19 residual. Pre-existing from WF-007; finding #12 literally named `ob_no_delete`/`ob_graph`. Plan 19 A4 ("triggers must hold against INSERT OR REPLACE ... legacy connections") can be read either way. If the maintainer reads A4 as covering all triggers this becomes a FAIL row owned by backend-dev (generic BEFORE INSERT guards per v1 table); otherwise it must be written into plan 15/19 as a residual. I did not mark it a defect because the literal approved scope is met and the choice was disclosed.
- N1 note: the r0 security report header says "9 low" but lists 11 (#4-#14); all 11 were verified.
- N2: B2 appears only in the tasks.md header and plan 19; the T8 and T13 task lines themselves do not carry it in refs/done-when, and `negotiate()` keeps `probe_network_name` opt-in. Add it to T8/T13 so it is not lost.
- N3: the unexplained 36-minute dockerapi hang the agent reported (not reproduced in ~1000 runs; a 900 s watchdog with all-thread dump was added to the suite). My runs: dockerapi 5x repeat under concurrent load, 8+ runs inside 6-way parallel mutation load, host + 2 Linux uids: no hang. It stays an unexplained residual; the watchdog diagnoses, it does not fix.

## Behavior changes outside the described fixes: scope classification

| Change (agents' report) | Class |
|---|---|
| Worker `reconcile_attempt` refuses an active lease (`capability_unavailable/lease_active`, NULL expiry = active), lease re-read under `ops.lock` | WITHIN: security #2 fix ("re-read lease in the seal transaction, NULL = live") and plan 19 A3 |
| `Env.take_over_active_lease` override (default False; recorded in seal file and anchor) | OUTSIDE explicit approval: plan 19 is silent on overriding; safe default, recorded, tested (mutant killed); agent marked it "maintainer to confirm". Needs a ruling or removal |
| `DockerClient` requires `EndpointPolicy`, `endpoint=None` is `unverifiable/no_endpoint_policy` | WITHIN: plan 19 A1 (mandatory verification, never skipped); package unreleased |
| `runtime.json` records `peers`, `observed_peer`, `requested_socket`; record without valid peers is `bad_record`; realpath endpoint | WITHIN: A1 ("explicit, recorded peer allowlist", "resolved socket path"); format never released |
| `fs.open_file_at` now refuses ANY group/other permission bit (was write bits) and nlink > 1 | nlink WITHIN (#9). Mode tightening to `0o077` is beyond #9's text, safe direction; classify OUTSIDE-literal, low risk |
| `recover` drops the `reconciled` key for `requires_worker_reconciliation`; store `reconcile_attempt` read-only, no `inspector_unregistered` | WITHIN: A2 (explicitly approved WF-007 recovery change for attempts with managed-resource obligations) |
| `lifecycle.lease_active` also governs `recover` and `resolve` of ordinary tasks (NULL expiry or no evidence on claimed/running = active) | WITHIN A3 (general rule); changes WF-007 recovery only for anomalous lease data, WF-007 recovery suite untouched and green |
| `source_kind` closed set, `declared_revocation` grammar, secret-shape refusal of the whole exposure record, redacted inspector errors | WITHIN: finding #14 |
| Legacy store-only seals (no seal file) refused as `seal_not_adoptable` | WITHIN: A2 consequence; schema v2 unreleased |
| `forgeworker/__init__.py` imports all modules | WITHIN tasks.md touch list; verified `import forgeworker` imports neither `forgerun` nor `sqlite3`, and works on system Python 3.9 |
| dockerapi suite 900 s watchdog | test-only, diagnostic; see N3 |
| `Fence`: journal refusal past `MAX_JOURNAL - 1 MiB` (`journal_full`), registry scan up to 256 MiB, unreadable journal exclusion by mtime | WITHIN: #10 (residual "trusts mtime" recorded in plan 19) |

## Still pending (real-runtime, not part of this checkpoint's gate; F-level evidence only)

- Linux CI real Docker, rootless and rootful (T14): peer allowlist for a rootful `dockerd` (root) and rootless socket, CI smoke step has not run (nothing pushed).
- Lima on macOS: forwarded-socket peer identity is unverified (recorded residual).
- Real daemon restart canary exit codes 255 / 137 (fake only), and real mutating flows (registration sentinel volume, tombstones, removals) against a real daemon.
- A real wall-clock step on macOS for B1 (needs root); the regression uses an injected reader.
- Security r1 notes N1/N2/N4/N5 (separate report `security-report-checkpoint1-r1.md`) were not re-verified by QE.

## Environment faults

None. (`uv` is not on PATH; used from `~/.local/share/mise/installs/uv/0.13.10/`. First mutation harness attempt copied only `scripts/` and failed on missing repo files; redone with full-tree copies, those first results were discarded.)

## Recommendations

- Maintainer ruling on D1 and on `take_over_active_lease` before accepting the checkpoint.
- owasp-reviewer r1 pass already exists (b2e6b15); its N1-N5 are the next remediation input (round 2 of 2).
- Commands: `cd <tree>/wellforge-plugin/scripts/tests && WF_REQUIRE_STORE=1 $(mise which python) <suite>.test.py`; `WF_DOCKER_SMOKE_SOCKET=$HOME/.docker/run/docker.sock` for the R smoke; `PATH=<main>/.venv/bin:$PATH mise run check -- --quick`; `docker run --rm --user {0,1000}:{0,1000} --tmpfs /tmp:exec,mode=1777,size=3g -v <tree>:/src:ro ghcr.io/astral-sh/uv:debian bash linux.sh`.
