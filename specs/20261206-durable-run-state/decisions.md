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
