# Decisions — Durable run state and recovery (WF-007)

Choices the agents made that the spec, plan and tasks did not dictate. Disagree with one?
It is drift: amend the spec/plan and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-06
- default: the migration reads `user_version` first and only takes `BEGIN IMMEDIATE` when it must migrate; an up-to-date store gets no write transaction, and a newer one is refused with no write — why: opens do not contend for the write lock; AC-2.4 asks for "no write" on a newer store — where: `forgerun/migrations.py`
- scope: a SQLite file with `user_version` 0 that already has non-SQLite-internal tables is refused as `store_corrupted`, not migrated — why: otherwise we would add our schema to someone else's database — where: `migrations.py`
- scope: extra triggers beyond the plan's list — `plan_required` on native insert, `immutable` for changing `plan_sha256` or `kind`, `historical_readonly` on DELETE as well as UPDATE — why: same intent as the plan's trigger rules — where: `migrations.py`
- scope: three indexes added (`journal(run_id,id)`, `effects(attempt_id,state)`, `tasks(run_id)`) — why: later tasks read by these keys — where: `migrations.py`
- assumption: `info()["permissions"]` is `{"ok","loose":[{path,mode}],"checked":[...]}`; `doctor` reports `permissions_loose`; `info()` also returns `worktree`, `common_dir`, `created_by` — why: the plan names the code, not its shape — where: `location.py`, `store.py`
- assumption: for the fallback store, `meta.common_dir` holds the fallback directory — why: the plan defines `common_dir` only for git — where: `store.py`
- default: git subprocesses run with `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_INDEX_FILE` and similar removed, and `LC_ALL=C` — why: location must follow `start_dir`, and the "not a git repository" match must not depend on locale — where: `location.py`
- reinterpretation: the fallback's `check-ignore`/`ls-files` checks run only when git can answer (inside a work tree); since `resolve()` returns the fallback only outside git, the order and `store_tracked` are tested by calling `location.prepare()` on a fallback location placed inside a repo — `Store.open` cannot reach that case — why: git cannot answer outside a repo — where: `location.py`, `forgerun-location.test.py`
- default: an existing fallback `.gitignore` is never overwritten; git decides whether it excludes the store (non-excluding → `store_inaccessible`) — why: no clobbering of user files — where: `location.py`
- default: `db._enter_wal` retries on lock until the busy timeout with `time.sleep(0.005)` (the only sleep in the package) — why: SQLite's switch to WAL does not call the busy handler; two concurrent first-openers failed with `busy` (race found by its test) — where: `db.py`
- default: `check-all.sh` runs `forgerun-*.test.py` with its own runner (`python3` if its SQLite ≥ 3.51.3, else uv-managed 3.13), excluded from the generic loop; CI runs them with `uv run --managed-python --python 3.13` — why: the generic runner may pick a system Python the suites correctly refuse — where: `scripts/check-all.sh`, `.github/workflows/ci.yml`
- default: the ADR's Linux row uses native arm64 Docker numbers (FULL median 0.244 ms, NORMAL 0.009 ms), amd64-emulated noted; stated indicative, not bare metal — where: storage ADR
- assumption: crash-driver commands live in `forgerun_testlib.py` until T9 creates `forgerun_driver.py` — why: T1's touch list excludes the driver — where: `forgerun_testlib.py`
- default: hook points `mid_migration`, `fallback_before_database`; `busy_timeout_ms` outside 100–60000 raises `ValueError` (usage error, not a store failure) — where: `migrations.py`, `location.py`, `store.py`

## T2 · backend-dev · 2026-12-06
- default: schema v1 amended in place (two triggers appended to the `V1` step) instead of a v2 step — why: nothing is released; a store created by T1 code on a developer machine would lack the triggers — where: `forgerun/migrations.py`
- default: a trigger blocks every UPDATE of a terminal attempt (`succeeded|failed|cancelled|abandoned|lost`) and another blocks every DELETE of any attempt; the terminal list is frozen SQL pinned by a test to `lifecycle.TERMINAL["attempt"]` — why: AC-3.5 — where: `migrations.py`, `forgerun-store.test.py`
- reinterpretation: `close_run` with unfinished tasks raises `invalid_transition` with `detail.open_tasks` — the closed code set has no better fit; `run_open` stays the export refusal — where: `store.py`
- scope: `close_run` only from `open`; the `needs_human → closed` exit belongs to `resolve` (T5) — where: `store.py`
- assumption: an unknown plan step ref raises `not_found` with `run_id`, `ref`, `plan_sha256` in the detail — where: `store.py`
- assumption: `add_task` only on an `open` run, `record_fact` on any non-closed run (else `invalid_transition`); repeat (run, ref) is `conflict` — where: `store.py`
- assumption: closed reason sets where the plan was silent: run `recovery_required`/`needs_human` reuse the task sets; attempt `abandoned`: `session_ended_without_outcome`; attempt `lost`: `session_not_found`, `execution_unobservable` (T5 may extend) — where: `lifecycle.py`
- default: plan validation also runs workflow.py's schema validator against `config/workflows/plan-0.1.schema.json`; a missing schema file raises `RuntimeError` (broken install, not a bad plan) — where: `store.py`
- default: stored plan provenance is `{"source": plan_path or null, "definition": plan["definition"]}` — where: `store.py`
- default: usage errors raise `ValueError` (empty ids, both/neither plan inputs, unknown ref_kind/fact kind/result, non-canonical fact data) — where: `store.py`
- default: task ids `task-<uuid4 hex>`; run ids append `secrets.token_hex(4)` with a collision recheck inside the write transaction; `command`/`feature` sanitized for the id, originals kept in the row — where: `store.py`
- default: `Store._write/_read` translate sqlite errors: unique/PK → `conflict`, `historical_readonly` trigger → `historical_readonly`, `terminal_immutable` trigger → `invalid_transition`, else `db.map_error` — where: `store.py`
- default: `get_run` and `get_plan` added to the API (not in plan.md) for T8 `run show` and tests; `__init__` re-exports `lifecycle` — where: `store.py`, `__init__.py`
- default: hook points `mid_txn_after_state`, `mid_txn_after_event` — where: `store.py`
- scope (unresolved, by design): repeat `request_id` not yet deduplicated — the requests table is T4; a test asserts it stays empty — where: `store.py`
- note: `fact.recorded` facts have no table (journal only), capped at 64 KiB; `close_run`/`add_task` tested with tasks forced terminal by raw SQL until T3

## T3 · backend-dev · 2026-12-06
- reinterpretation: `holder` added as a required keyword on `bind_execution` and `complete` (plan listed only `token`) — why: AC-4.2 says every holder mutation checks holder, token and expiry — where: `store.py`; handled as drift: plan.md amended (holder on every holder mutation, T4 effect methods included), tasks.md re-synced
- reinterpretation: AC-4.2's "lease_expired, with no change" read as "the lease is not extended and the mutation not applied"; the `recovery_required(lease_expired)` move IS committed, as AC-4.3/AC-10.11 require — why: the detection must be recorded or the next reader still sees a live lease — where: `store.py` (`_CommitThenRaise`)
- default: expired means `now >= lease_expires_at` (the instant itself is expired); fixed-width timestamp strings compared; a test pins the microsecond boundary — where: `store.py`
- default: a repeat renew/bind/complete by the matching holder+token on a task already `recovery_required(lease_expired)` raises `lease_expired` again with no write; once the task is `ready`, `needs_human` or terminal the old holder gets `stale_lease` — where: `store.py` (`_holder_check`)
- default: the lease columns are kept when expiry is detected (recovery compares them for races); `complete` clears them and keeps `fence_counter`; the journal keeps the worktree — where: `store.py`
- default: `claim` requires the run to be `open` (else `invalid_transition`) — why: a run in recovery should not hand out work — where: `store.py`
- default: `claim` on a still-`claimed`/`running` task is `invalid_transition` with `detail.lease_expired`; a non-holder never records the expiry (no authority to write) — where: `store.py`
- default: `renew` with `duration_s=None` reuses the claim's duration, read from that attempt's `task.claimed` event (no schema change) — where: `store.py`
- default: `duration_s` integer 1–86400 (`lifecycle.MAX_LEASE_S`) else `ValueError`; tokens int not bool; `session_id` optional on bind; `complete` detail canonical JSON ≤ 64 KiB else `payload_too_large` — where: `store.py`, `lifecycle.py`
- default: `bind_execution` only from `claimed`; second bind `invalid_transition`; reused `execution_id` `conflict`; `complete` from `claimed` (no execution) `invalid_transition` — where: `store.py`
- default: events `task.claimed`, `task.renewed`, `task.lease_expired`, `execution.bound`, `task.completed`, each with from/to, ids and timestamps for T6 replay — where: `store.py`
- scope: expiry does not move the run to `recovery_required` — that is recovery's (T5) — where: `store.py`
- note: an expired lease is only detected by the holder's own call or by recovery; `bind_execution` only from `claimed`, so a T5 "rebind" race needs no new operation (rebind is impossible)
