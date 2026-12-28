# 20261206 — Run State Lives in One Local SQLite Store Under the Git Common Directory; Git-Versioned Files Are Derived Exports

**Date:** 2026-12-06  
**Status:** Accepted (WF-007 spec, plan and this ADR approved by the maintainer 2026-12-06)  
**Deciders:** WellForge maintainers (WF-007 owner; the spec was approved by the maintainer on 2026-12-06, decisions D1–D8 and the store-location and SQLite open questions recorded there)  
**Project:** wellforge (`wellforge-plugin/scripts/forgerun/`, `wellforge-plugin/scripts/forge-run.py`)

---

## Context

Run state does not survive the process that produced it. A run trace (`.forge/runs/<run_id>.json`, `wellforge-run/v3`) is written once, at the end of a run, with no atomic write and no lock, and `.forge/runs/.events.jsonl` is appended with a bare `>>` (`specs/20261206-durable-run-state/spec.md:15-23`). WF-005 fixed where durable persistence and reconciliation attach, keyed by (`execution_id`, `seq`), and built neither (`adapters/runtime/README.md:97-112`). The scheduler (WF-009) cannot be built safely until a crash between "dispatched" and "recorded" can be reconstructed, two processes cannot both own a task, and a retried step cannot repeat a recorded effect.

## Decision

We will use the standard-library `sqlite3` database as the sole canonical operational store for run state, located at `<git-common-dir>/wellforge/run-state/runstate.sqlite3` (amended 2026-12-06, fix round 2: a private `run-state/` directory inside the directory `stop-verify.sh` also uses), shared by every worktree of one repository. Git-versioned or otherwise committed files (JSONL journal, v3 traces) are deterministic exports derived from that store; the store never reads them back as state.

### Repository and worktree identity

- **Repository identity:** a random `repository_id` (uuid4) written into the `meta` table when the store is created, together with the resolved common-directory path. Two clones have two common directories and therefore two stores. A moved repository keeps its id, because the store moves with `.git` (`specs/20261206-durable-run-state/plan.md:76-78`).
- **Worktree identity:** the realpath of `git rev-parse --show-toplevel` for the caller is recorded on every run and every lease (`worktree` column), so provenance survives in a shared store (`plan.md:79-80`).

### Location

- Resolve with `git -C <start> rev-parse --path-format=absolute --git-common-dir`, then `os.path.realpath`. `<start>` is an explicit argument (default: current directory); the result is the same from any subdirectory or worktree of the repository (`plan.md:66-70`; AC-2.5 at `spec.md:99-104`; AC-10.8 at `spec.md:320-321`).
- Git 2.13 or newer is required for `--path-format`; an older git is `store_inaccessible` with the reason.
- `stop-verify.sh` resolves its pass file with `git rev-parse --path-format=absolute --git-path wellforge/stop-verify.pass` (`wellforge-plugin/hooks/scripts/stop-verify.sh:169`). For a path that git does not keep per worktree this lands in the **same** common directory, so `<git-common-dir>/wellforge/` is a directory shared with that script, which creates it with `mkdir -p` (0755 under the usual umask). The store therefore does not own `wellforge/`; it owns the `run-state/` directory inside it (see Permissions). (The first version of this ADR said the `--git-path` location was "not used"; that was wrong, and an earlier build made `doctor` report `permissions_loose` for good on any main worktree where the Stop hook had run first. Corrected 2026-12-06, fix round 2.)
- The store itself is **not** resolved from `--git-path`; it is resolved from the common directory so that worktrees share it, from any subdirectory, by any process, at the same time.
- **Earlier location (`store_relocated`):** WF-007 is unreleased, but its first build put the database at `<git-common-dir>/wellforge/runstate.sqlite3` (no `run-state/`). If that file, or its `-wal`, `-shm` or `-journal`, exists, every operation, `doctor` included, fails with `store_relocated` (CLI exit 3), names the old file and the new directory, and **creates nothing**: no `run-state/`, no second database. There is no migration and no permanent mechanism for it; the person moves or deletes the old file.
- **Fallback:** `<project>/.forge/state/runstate.sqlite3` is used only when git itself answers "not a git repository". Git missing, a permission error, or any other failure is `store_inaccessible`, never a fallback, because the caller then cannot know it is outside a repository (AC-2.5, AC-2.6).
- The fallback directory writes `.forge/state/.gitignore` containing `*` when it creates the directory, so it excludes itself (spec amendment 1 to AC-2.8, approved 2026-12-06; `plan.md:89-92`).

### Isolation between repositories

Stores are never shared across repositories: the store path is derived from the repository's own common directory, and the store refuses a resolved path that is not inside the resolved common directory (`plan.md:437-438`). Two separate repositories never share a store (AC-10.8).

### No silent fallback

Distinct errors (four, plus `store_relocated` for the earlier location above), each raised before any write, with no other database opened or created (AC-2.6, `spec.md:106-108`):

- `store_inaccessible` — the directory or file cannot be created or opened, or the private boundary is not safe to use: `run-state/` or a store file is a symbolic link, is not the expected kind of file, or is not owned by the calling user (`st_uid` ≠ the effective uid);
- `store_corrupted` — the file is not a database, or `PRAGMA quick_check` does not return `ok` on open;
- `schema_unsupported` — the stored `user_version` is newer than the client's.

### Permissions

The private boundary is `<git-common-dir>/wellforge/run-state/`: the directory is created `0700`; the database file is created `0600` with `O_CREAT|O_EXCL|O_NOFOLLOW` before SQLite opens it, because SQLite creates `-wal` and `-shm` with the main file's mode. A boundary directory or file that already has group or other bits is reported (in `doctor` and in the `open()` result as `permissions_loose`) and is **not** changed (AC-2.7). Ownership, kind and symlink checks use `lstat`: a symlinked `run-state/` or store file, or one owned by someone else, is `store_inaccessible` and nothing is opened or created behind it. The shared parent `wellforge/` is not part of the boundary: it is created like `mkdir -p` if absent, keeps whatever mode it has (0755 from `stop-verify.sh` is normal), and is never chmod'ed or reported.

### Connection settings and local concurrency

Applied on every connection, then read back; any mismatch raises `settings_unverified` and the connection is not used (AC-2.9, `spec.md:114-117`; `plan.md:96-102`):

- `journal_mode=WAL`, set before the first transaction;
- `synchronous=FULL`;
- `foreign_keys=ON`;
- `busy_timeout` default 5000 ms, bounded 100–60000 ms, configurable;
- on macOS (`sys.platform == "darwin"`): `fullfsync=ON` and `checkpoint_fullfsync=ON` (see Durability);
- `isolation_level=None`; transactions are explicit.

Writes use `BEGIN IMMEDIATE`, which takes the write lock up front, so busy handling happens at `BEGIN` and never mid-transaction. Reads use `BEGIN` for a WAL snapshot. Busy-timeout exhaustion is `busy` and is retryable by the caller.

Transactions are short. No write transaction is held across a git operation, a harness call, a subprocess or an external effect (AC-2.10, `spec.md:118-121`). The only subprocess (`git rev-parse`) runs before the connection opens. An effect is performed by the caller between `record_effect_intent()` and `confirm_effect()`, each its own transaction (`plan.md:123-126`).

### Filesystem assumptions

- Local disk only, on one host. Network filesystems are unsupported: SQLite locking on them is unreliable (`spec.md:354-357`).
- WAL needs shared memory (`-shm`) on the same filesystem. If the `journal_mode` read-back does not return `wal`, the connection fails with `settings_unverified`; it never silently runs in rollback-journal mode (`plan.md:421`).
- Clocks: one host, one wall clock (AC-4.5); no distributed clock coordination.

### Schema versions and concurrent plugin versions

- The schema version is `PRAGMA user_version`. The current schema is version 1 (`plan.md:136-199`). Amended 2026-12-11: schema v2 added the managed-resource obligations (WF-008, ADR `20261207-managed-resource-obligations`); schema v3 (WF-009 T1, `specs/20261211-headless-runner` plan 3) adds, additively, the run request, task specs and edges, approvals, budgets, attempt deadlines, usage snapshots, deliveries, the run head and the node journal, with its own recorded contract `meta.schema_contract_v3`; a v2 client refuses a v3 store with `schema_unsupported` and writes nothing.
- Migrations are forward-only and ordered. `open()` runs `BEGIN IMMEDIATE`, reads `user_version`, and then: greater than the client's version → rollback and `schema_unsupported` (no write); smaller → apply each step's DDL and set `user_version` in the same transaction, then `COMMIT`. A crash mid-migration rolls back entirely, and the next open migrates again. Two processes opening an old store serialize on the write lock; the second sees the new version and does nothing (AC-2.4, `spec.md:92-98`; `plan.md:207-211`).
- There is no automatic downgrade. An older plugin in another worktree that meets a newer store refuses it.
- Runtime prerequisite (amended 2026-12-06 by the maintainer): the SQLite library **linked into the running Python** (`sqlite3.sqlite_version`, not the `sqlite3` executable) must be **3.51.3 or later**. 3.7.0–3.51.2 carry the WAL-reset corruption bug, which concerns concurrent connections writing or checkpointing — exactly this store's access pattern (https://www.sqlite.org/wal.html#walreset, https://sqlite.org/releaselog/3_51_3.html). An older library is refused with `sqlite_unsupported` before any store file is opened or created; WAL, `synchronous=FULL` and `fullfsync` are never relaxed to accommodate it. A build with a verified backport is accepted only through an explicit, reviewed in-code allowlist, empty in WF-007. Measured 2026-12-06: mise/uv-managed Python 3.12–3.14 link 3.54.1 (supported); macOS system Python 3.9.6 links 3.51.0, Homebrew 3.14.0 here 3.51.1, Debian `python:*-slim` 3.46.1, uv-managed 3.9 3.50.4 (all refused). CI runs the suites on a pinned managed Python. Python syntax stays 3.9-compatible; no `STRICT` tables or `RETURNING` are needed, so column typing is carried by `CHECK` constraints and application code.

### Durability

Process crash and power loss are different failures, and the chosen settings are judged against each (`plan.md:113-121`).

| Settings (platform) | Process crash | Power loss |
|---|---|---|
| WAL + `synchronous=NORMAL` (any) | committed transactions survive | last committed transactions may be lost (rejected) |
| WAL + `synchronous=FULL`, no fullfsync (macOS) | committed transactions survive | **not guaranteed**: macOS `fsync()` does not flush the drive cache |
| WAL + `synchronous=FULL` + `fullfsync=ON` (macOS, **chosen**) | committed transactions survive | committed transactions survive on local disks that honour flush |
| WAL + `synchronous=FULL` (Linux, **chosen**) | committed transactions survive | committed transactions survive on local disks that honour flush (`fsync` reaches stable storage) |

**Measured cost** (macOS, APFS, Python 3.13.18, SQLite 3.54.1; 500 write transactions, each updating one state row and appending one journal row):

| Settings | median | p95 | p99 |
|---|---|---|---|
| WAL + `synchronous=FULL` + `fullfsync=ON` (chosen, macOS) | 4.10 ms | 5.07 ms | 5.14 ms |
| WAL + `synchronous=FULL` (fsync only) | 0.068 ms | 0.080 ms | 0.098 ms |
| WAL + `synchronous=NORMAL` | 0.022 ms | 0.023 ms | 0.029 ms |
| WAL + `synchronous=FULL` (chosen, Linux) | 0.244 ms | 0.299 ms | 0.740 ms |
| WAL + `synchronous=NORMAL` (Linux) | 0.009 ms | 0.012 ms | 0.019 ms |

**Linux row** (measured 2026-12-06 by the T1 implementation task, same 500-transaction script, uv-managed Python 3.13.18, SQLite 3.54.1): `ghcr.io/astral-sh/uv:debian` (Debian 13, glibc 2.41) in a Docker Desktop Linux VM (kernel 6.10.14-linuxkit, aarch64 native, overlayfs on the VM's virtual disk) on the macOS host. This is **indicative, not bare-metal**: the virtual disk and the VM's flush behaviour sit between `fsync` and the physical drive, which is exactly the "virtualization layers" caveat under Consequences. The same run under amd64 emulation gave a 0.249 ms median (p95 0.311 ms, p99 3.42 ms) for FULL and 0.011 ms for NORMAL. FULL on Linux costs well under a millisecond per commit here, so the cost argument for FULL holds on both platforms; the durability meaning of the number on real hardware is the filesystem's and the drive's, not SQLite's.

`synchronous=FULL` without `fullfsync` on macOS does not deliver on macOS the guarantee it delivers on Linux, so `fullfsync` is required for the same meaning. The measurements are on the versions above.

### Backup and restore

No backup service is implemented (AC-2.11, `spec.md:122-126`). The documented procedures are:

- **While the store is in use:** `sqlite3.Connection.backup()` (or `sqlite3 <db> ".backup <file>"`). This is a consistent copy.
- **With no writer:** stop all writers, run `PRAGMA wal_checkpoint(TRUNCATE)`, then copy the main file.
- **Never** copy the main database file alone while a `-wal` file exists; the copy is missing committed transactions.
- **Restore:** replace the three files (`runstate.sqlite3`, `-wal`, `-shm`) while no process has the store open, then run `forge-run.py doctor`.

### Trust boundary

Append-only triggers on the journal, plans and runtime events, together with the database constraints, protect against invalid operations through the supported subsystem and against accidental modification. They are **not** tamper-proof audit storage: anyone with filesystem or direct database access can change the file. WF-007 provides no authenticated human approvals, no cryptographic audit integrity and no security isolation. Preventing unauthorized direct database access and isolating workers is WF-008; verifiable authorization and policy enforcement is WF-010 (`spec.md:358-363`).

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** durable state is located by where the caller stands (working directory, worktree, plugin version, a missing tool) rather than by what the state belongs to, and when the intended place cannot be reached the caller quietly uses a different, empty one. The same history then exists in two places, or a reader sees "no state" and acts as if nothing was ever in flight. No one sees an error, because the empty store is a valid store. The defect is in treating "the store I can reach" as "the store".

The symmetric cases are where this recurs:

- **Create versus open:** creating a fresh store after an `open` failed (permissions, corruption, a newer schema) turns an inaccessible history into an empty one. Recognise it as any "if it cannot be loaded, initialise it" path.
- **Read versus write:** a lookup that returns "nothing found" when the source could not be read is indistinguishable from a true absence. A recovery pass that reads an empty store and classifies "no work in flight" is the read-side form.
- **Location from position:** a path for shared state computed from the working directory, a subdirectory, or a per-worktree resolver gives each caller its own state. Recognise it wherever a durable path is built from `cwd`, from an environment default, or from a per-worktree git path.
- **Copy and restore:** copying one file of a multi-file state (the main database without its WAL) and restoring it as if it were whole; or treating an exported view as the state it was exported from. Both produce a second, drifting source of truth. Recognise it in any backup, restore, sync or "import back" step.
- **Version direction:** an older client writing into a newer store "to be helpful" is the write-side form of the same fallback. The newer store must be refused, not adapted.

Test any proposal against this shape by asking: when the intended store is unreachable, unreadable or from another version, does the code produce an error, or does it produce a plausible empty answer?

## Options considered

### Option A — One local SQLite store under the git common directory, exports derived (chosen)

**Pros:**
- Each state change and its journal event commit together (AC-2.1).
- Uniqueness and foreign keys are enforced by the database (AC-2.3).
- Worktrees of one repository share one store; the store cannot be committed (AC-2.8).
- Standard library only; no server, daemon or network component (AC-2.1, AC-9.2).

**Cons:**
- Binary database; diffs and manual inspection need the CLI.
- Local disk only; network filesystems are excluded.
- Per-commit cost of about 4 ms on macOS with `fullfsync` (measured).

### Option B — Append-only JSONL with file locks as the source of truth (rejected)

**Pros:** human-readable; no schema; no binary file.

**Cons:** the repository has no `flock` or temp-and-rename today, and the telemetry file is appended with a bare `>>` (`spec.md:15-23`). Transactions, constraints and uniqueness would be application checks over lock discipline.

**Rejected** (D2, `spec.md:341`) because transactions, constraints and uniqueness belong in the database. JSONL is kept as a deterministic export (AC-7.2, AC-7.4).

### Option C — A store per worktree (rejected)

**Pros:** each worktree is isolated; no shared-writer contention.

**Cons:** a run started in one worktree is invisible from another; the same feature in two worktrees has two histories.

**Rejected** because two worktrees of one repository must share one store (AC-2.5, AC-10.8). The plan explicitly does not use the per-worktree `--git-path` resolver (`plan.md:62`).

### Option D — A user-level store keyed by repository (rejected)

**Pros:** one place for all repositories; state is outside any repository directory.

**Cons:** needs a mapping from repository identity to a path outside the repository, which the plan does not define; the store is separated from the `.git` directory it describes, so it does not move with the repository.

**Rejected** because AC-2.5 places the store under the repository's common directory. The approved record gives no separate reason; the reasons here are inferred from AC-2.5 and the identity rules in `plan.md:76-80`.

### Option E — A database server (rejected)

**Pros:** multi-client concurrency; no local file-locking concerns.

**Cons:** a daemon to install, start and supervise; a network component; out of scope for one local host.

**Rejected:** AC-2.1 requires no server, daemon or network component, and the database server is a non-goal (`spec.md:376-379`).

## Consequences

**Positive:**
- A crash cannot leave state and its journal disagreeing (AC-2.1, AC-10.4).
- Every worktree of a repository reads the same runs, leases and effects (AC-2.5).
- Corrupt, inaccessible and too-new stores fail loudly, with distinct codes (AC-2.6).
- Exports are deterministic and derived, so committed audit artifacts cannot become a second source of truth (AC-7.2, AC-7.4).

**Negative / trade-offs:**
- Each commit on macOS costs about 4 ms; a run performs tens of transitions per task, so the cost is accepted.
- Backup and restore are procedures, not a feature; a copy taken the wrong way is silently incomplete (see Backup and restore).
- Without `STRICT` tables, column types are enforced by `CHECK` constraints and application code.
- Power-loss durability is conditional, never unconditional: it assumes SQLite's default unix VFS, a local filesystem that implements POSIX advisory locks and shared memory for WAL, and storage hardware that honours flush / `F_FULLFSYNC` requests. Drives or virtualization layers that acknowledge writes before they are stable, network filesystems, and alternative VFSes void it.
- A WellForge user whose only Python is the macOS system Python or a distribution Python cannot open the store (`sqlite_unsupported`); this is a deployment prerequisite for WF-009, documented, not worked around.
- Network filesystems are unsupported. The settings check refuses a connection whose WAL read-back fails, but a network filesystem that accepts WAL is still outside the supported configuration.

**Risks:**
- **Linux durability is measured only in a VM.** The Linux numbers above come from a Docker Desktop VM, not bare metal. Mitigation: they are labelled indicative; the choice (WAL + FULL) does not depend on them, and a bare-metal re-measurement is a documented follow-up, not a prerequisite.
- **Concurrent plugin versions across worktrees.** An older plugin meets a newer schema. Mitigation: `schema_unsupported` with no write and no downgrade; migrations forward-only and transactional (AC-2.4, AC-10.9).
- **Fallback exclusion** is the approved AC-2.8 wording (see the amendment); the `.gitignore` written into the fallback directory is tested.
- **Clock steps change lease expiry** on the single host (AC-4.5). Leases and fencing are decided in a separate ADR.
- **Journal growth with no retention.** Mitigation: size reported by `info`; retention is follow-up work.
- **Fencing protects store operations only.** A stale worker can still write files or commits; that is WF-008 (AC-4.6). Recorded in the leases ADR.

## Amended 2026-12-06 (implementation)

What the built store (`forgerun/location.py`, `db.py`, `export.py`, `hooks.py`; tests `forgerun-crash.test.py`, `forgerun-concurrency.test.py`) does where the plan was silent or narrower.

### Crash-point design

Crashes are tested by killing real processes at **named points**, never by sleeping or by an environment variable. `hooks.point("<name>")` is a no-op registry call placed where a crash matters in the package; it does something only when a test driver process has called `hooks.install(name, action)` in its own process. Nothing outside the process (no variable, file or argument) is consulted, so no deployment can be made to crash by configuration. Package points: `mid_migration`, `fallback_before_database`, `mid_txn_after_state`, `mid_txn_after_event` (inside every mutating transaction, between the state write and the event write), `after_claim_commit`, `after_complete_commit` (after the commit, before the caller proceeds), `mid_export_before_rename`, and the recovery points `recovery_before_record`, `recovery_in_record` and `recovery_after_task_step`. A crash that happens in the *caller* between two store calls, `after_intent_before_effect` and `after_effect_before_confirm`, cannot be seen by the store, so those points live in the test driver (`scripts/tests/forgerun_driver.py`), not in the package.

### Export temp files

`export.publish` writes `<target>.tmp-<pid>-<hex>`, fsyncs, renames over the target and fsyncs the directory. A publisher killed between the write and the rename left the temp file behind, which the "no partial file" criterion (AC-10.10) forbids. Publishing now first sweeps temp files of the *same target* whose pid no longer exists (POSIX only; never a live pid, its own, or another target's). A pid that is alive, including a reused one, keeps its file, and the sweep never deletes a final export.

### Error codes

The closed set in `forgerun/errors.py`; callers branch on `code`.

| Code | Meaning |
|---|---|
| `invalid_transition` | the move is not in the lifecycle table, or an unresolved effect, open task or wrong run state forbids it; `detail.reason` names which where it matters (`run_not_open`, `run_closed`, `attempts_exist`, `completed_not_administrative`, `reconciliation_required`, `attempt_unresolved`, `effect_unresolved`, `lease_in_force`, `tasks_unreconciled`); a refusal's bounded list (`effects`, `open_tasks`, `tasks`) carries the exact `total` and `truncated`, and `claim` itself refuses `effect_unresolved` for a task with an unresolved effect of an earlier attempt |
| `stale_lease` | holder or token is not the current one (superseded, released, or the task moved on) |
| `lease_expired` | the lease has lapsed; the move to `recovery_required` is committed, the mutation is not applied |
| `conflict` | an id reused with a different payload, a duplicate key, or a differing repeat |
| `not_found` | a run, task, attempt, execution, effect or plan step does not exist |
| `historical_readonly` | a write to an imported historical run |
| `run_open` | a v3 export of a run that is not closed |
| `plan_invalid` | the compiled plan is unusable or fails validation |
| `schema_unsupported` | the store's `user_version` is newer than the client's (no write) |
| `store_inaccessible` | the location cannot be resolved, created or opened, including git missing or too old; or `run-state/` or a store file is a symlink, the wrong kind of file, or not owned by the caller |
| `store_corrupted` | not a database, `quick_check` failed, or stored bytes disagree with their hash |
| `settings_unverified` | a required pragma (WAL, `synchronous=FULL`, `foreign_keys`, macOS `fullfsync`) did not read back |
| `busy` | the busy timeout elapsed; retryable |
| `payload_too_large` | an event, detail or fact exceeds its size cap |
| `sqlite_unsupported` | the linked SQLite is older than 3.51.3; refused before any file is created |
| `store_tracked` | the store file is tracked by git (the fallback directory is not self-excluding) |
| `store_relocated` | a database exists at the earlier location `<git-common-dir>/wellforge/runstate.sqlite3` (or its `-wal`, `-shm`, `-journal`); nothing is created or migrated |
| `trace_invalid` | an imported trace is not a readable v1-v3 trace (`detail.reason` names why, e.g. `too_deep`, `not_json`) |
| `resource_obligation_open` | schema v2 (WF-008, ADR managed-resource obligations): a claim, completion, administrative end, lease release, `ready` or run close refused because the task or run holds a blocking (or, for claim and `ready`, retired) resource obligation; `detail.obligations` is the bounded list with the exact `total` |
| `observation_stale` | schema v2: an inspector observation no longer applies at commit (revision, binding, identity, authority, seal or retirement changed); journaled as `obligation.rejected`, no state changes |
| `inspector_unregistered` | schema v2: an obligation observation was requested but no inspector is registered in this process; nothing changes |
| `attempt_sealed` | schema v2: a non-tombstone obligation was opened on an attempt that is sealed |
| `approval_stale` | schema v3 (WF-009, `specs/20261211-headless-runner` plan 3): an approval decision names a revision that is not the run's current head; a pending approval behind the head is recorded `stale` first, then refused |
| `approval_conflict` | schema v3: a second decision on an approval that already left `pending` (a decision is immutable); `detail.replay` says whether it repeats the recorded one |
| `approval_mismatch` | schema v3: a decision's binding (request digest, gate, scope digest) differs from the open approval's; `detail.fields` names which |
| `request_conflict` | schema v3: an approval decision reuses a `request_id` with a different binding |
| `dependency_cycle` | schema v3: a task edge would close a cycle in the run's dependency graph |
| `authorization_mismatch` | schema v4 (WF-008C A1): the attempt authorization record is bound to another run, attempt, request, procedure, attempt sequence, policy, image or grant set |
| `authorization_expired` | schema v4: the attempt authorization record's expiry has passed; nothing is consumed |
| `authorization_consumed` | schema v4: the record, or this attempt's authorization, is already bound (one record per credential-bearing attempt; the first committed binding wins, a replay is refused) |

`forge-run.py` exits 3 for the codes that mean the store itself is unavailable (`store_inaccessible`, `store_corrupted`, `schema_unsupported`, `settings_unverified`, `sqlite_unsupported`, `store_tracked`, `store_relocated`), 1 for any other refusal, 2 for a usage error.

### Fallback exclusion is approved

The `.gitignore` containing `*` written into the fallback directory is the approved wording of AC-2.8 (spec amendment 1, approved by the maintainer 2026-12-06, applied to `spec.md`): generated projects are git repositories and never reach the fallback. It is tested, and `store_tracked` refuses a store file git tracks. A pre-existing fallback `.gitignore` is never overwritten; git decides whether it excludes the store, and a non-excluding one is `store_inaccessible`.

### Replayable requests

`requests` is rebuilt from a `request.recorded` journal event written by every recorded request, so every materialized table can be replayed from the journal (AC-7.1). A store created before this event existed does not verify as identical to its replay; nothing was released with that shape.

### Tested configurations

The suites run on the repository's `.venv` (SQLite 3.54.1) and, in CI, on a uv-managed Python 3.13. Concurrency uses a FIFO barrier, so those tests are POSIX-only; no Windows claim is made.

**Amended 2026-12-06 (fix round 1).** "Outside git" is decided from the tree as well as from git's answer: if any `.git` entry (file or directory, even a broken one) exists from the start directory up to the filesystem root, git failing is `store_inaccessible`, never a fallback; git's wording for a broken `.git` file differs by version (2.47 says "not a git repository"). `GIT_CEILING_DIRECTORIES` and `GIT_DISCOVERY_ACROSS_FILESYSTEM` are removed from git's environment, and the fallback refuses a `.forge` or `.forge/state` that resolves outside the project directory. Exports are created `0600`.

**Amended 2026-12-06 (fix round 2, maintainer decision): the store moves to `wellforge/run-state/`.** Reason: `<git-common-dir>/wellforge/` is not the store's alone. `stop-verify.sh` creates it (`mkdir -p`, 0755) in the same common directory, so a store that insisted on a 0700 `wellforge/` either narrowed a directory another component owns or, as built, left `doctor` reporting `permissions_loose` forever after the Stop hook had run first (found by the official eval; reproduced). The private boundary is now `run-state/` (0700, files 0600, owner and symlink checked); `wellforge/` keeps the mode it has; `doctor` judges the boundary only. A database at the earlier location is refused with `store_relocated` and never shadowed by a second store; no migration code exists because nothing was released with the earlier path. Tests: `forgerun-location.test.py` (existing 0755 parent, loose `run-state/`, symlinks, ownership, earlier location, concurrent worktrees), `forgerun-cli.test.py` (exit 3), `forgerun-adr.test.py` (this table).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
