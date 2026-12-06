---
spec: 20261206
generated: 2026-12-06
synced: 2026-12-06  # re-synced after the T3 amendment, the withdrawn T5 amendment, the location amendment and the third-round amendment (AC-6.7, AC-6.8); no task changed
---

# Tasks: Durable run state and recovery (WF-007)

Derived from plan.md "Implementation order" (T1–T11) plus the closing task. All engineering
tasks touch the same package (`wellforge-plugin/scripts/forgerun/`), `ci.yml` and
`scripts/check-all.sh`, so they run **sequentially** (touch overlap = an edge on every pair).
Each task that adds a test suite also wires it into `scripts/check-all.sh` (quick tier) and a
CI step that runs it under a **managed** Python (`uv run --managed-python --python 3.13`, plan
"Supported runtime"), because `check-docs.py` fails while a suite is not run by CI and every
task must end green on `mise run check -- --quick`. Tests run with the repo `.venv` (SQLite
3.54.1) locally.

- [x] T1: Foundation — `errors`, `canonical`, `clock`, `hooks` (no-op crash-point registry), `location` (common-dir resolution, repository/worktree identity, fallback with self-excluding `.gitignore` verified first, `store_tracked`, permissions), `db` (`check_runtime` SQLite ≥ 3.51.3 before any file, pragmas applied + read back incl. macOS fullfsync, bounded busy timeout, `BEGIN IMMEDIATE` write / snapshot read helpers, `quick_check` on open), `migrations` + schema v1 (all tables, append-only and immutability triggers), `Store.open()` / `info()` / `doctor()`; Linux durability benchmark recorded in the storage ADR — refs: AC-2.1, AC-2.2, AC-2.3, AC-2.4, AC-2.5, AC-2.6, AC-2.7, AC-2.8, AC-2.9, AC-2.11, AC-2.12, AC-3.1, AC-4.5, AC-10.8, AC-10.9, AC-10.13 — deps: none
  - touch: `wellforge-plugin/scripts/forgerun/__init__.py`, `wellforge-plugin/scripts/forgerun/errors.py`, `wellforge-plugin/scripts/forgerun/canonical.py`, `wellforge-plugin/scripts/forgerun/clock.py`, `wellforge-plugin/scripts/forgerun/hooks.py`, `wellforge-plugin/scripts/forgerun/location.py`, `wellforge-plugin/scripts/forgerun/db.py`, `wellforge-plugin/scripts/forgerun/migrations.py`, `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/tests/forgerun-db.test.py`, `wellforge-plugin/scripts/tests/forgerun-location.test.py`, `wellforge-plugin/scripts/tests/forgerun-migrations.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`, `docs/adr/20261206-run-state-store-sqlite.md`
  - done when: the three suites pass on the venv; a simulated SQLite 3.51.2 is refused before any file exists; worktree/subdirectory resolution, cross-repository isolation, no-silent-fallback (inaccessible, corrupted, newer schema, git missing), permissions and the fallback `.gitignore`-before-database order are tested; a crash mid-migration (crash hook installed by the test driver) leaves the old version and the next open migrates; two concurrent openers migrate once; UPDATE/DELETE on journal, plans and runtime_events abort; the Linux benchmark (Docker, managed Python) is in the ADR; `mise run check -- --quick` green

- [x] T2: Lifecycle tables and core store — `lifecycle` (run/task/attempt transition tables and closed reason sets as data), `store`: `create_run` (plan bytes stored by content, `plan_hash()` loaded from `workflow.py` by path, run id format + random suffix), `add_task` (step refs checked against the stored plan), `record_fact`, `close_run`, terminal-attempt immutability trigger — refs: AC-1.1, AC-1.3, AC-1.4, AC-2.1, AC-2.3, AC-3.2, AC-3.3, AC-3.4, AC-3.5 — deps: T1
  - touch: `wellforge-plugin/scripts/forgerun/lifecycle.py`, `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/migrations.py`, `wellforge-plugin/scripts/forgerun/__init__.py`, `wellforge-plugin/scripts/tests/forgerun-lifecycle.test.py`, `wellforge-plugin/scripts/tests/forgerun-store.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the lifecycle suite enumerates every (from, to) pair per entity and asserts allowed/refused; an invalid or hash-mismatched plan is `plan_invalid`; an unknown step ref is refused; every state change writes its journal event in the same transaction; a terminal attempt cannot be modified; `mise run check -- --quick` green

- [x] T3: Leases and fencing — `claim` (pending|ready only, new attempt, token = fence_counter + 1), `renew` (holder + token + unexpired, atomically; expired → `lease_expired` and `recovery_required`), `bind_execution`, `complete`; wrong holder or stale token → `stale_lease` — refs: AC-4.1, AC-4.2, AC-4.3, AC-4.5, AC-10.11 — deps: T2
  - touch: `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/lifecycle.py`, `wellforge-plugin/scripts/tests/forgerun-leases.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: with a FakeClock (no sleeps), tokens strictly increase per task; every holder mutation, renewal included, checks holder/token/expiry in its own transaction; an expired lease cannot be renewed by its previous owner; expiry never yields a new attempt; `mise run check -- --quick` green

- [x] T4: Idempotency — request table (`request_id` + canonical fingerprint + recorded result; repeat → recorded result, different payload → `conflict`) on every mutating method; `ingest_event` (WF-005 (`execution_id`, `seq`), strictly increasing, first terminal wins, `harness_state` only from `session_ended`, size cap); effects (`record_effect_intent` before, `confirm_effect` after; `complete` refused with an unresolved intent) — refs: AC-5.1, AC-5.2, AC-5.3, AC-5.4, AC-2.10, AC-10.6 — deps: T3
  - touch: `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/canonical.py`, `wellforge-plugin/scripts/tests/forgerun-idempotency.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: duplicate ingestion of the WF-005 fake scenarios (incl. `duplicate_terminal`, `cancel_race`) records each event once; conflicting reuse of a request id, an event key or an effect id is `conflict`; two same-kind effects in one attempt stay distinct; no write transaction spans the caller's effect (another process writes meanwhile); `mise run check -- --quick` green

- [x] T5: Recovery — `recovery.reconcile` (scan → probe/verify outside transactions with timeout → compare-and-set record per task; `raced` reported), session-probe answers (`active|ended|not_found` vs `unknown|unsupported|inconclusive`, exception/timeout → `inconclusive`), verifier outcomes, stored-plan re-verification (`plan_missing|plan_corrupted|plan_unsupported|plan_mismatch`), `needs_human` reasons, `resolve` (explicit human exit with `resolved_by`), `apply=False` dry run — refs: AC-6.1, AC-6.2, AC-6.3, AC-6.4, AC-6.5, AC-6.6, AC-1.2, AC-10.7, AC-10.13 — deps: T4
  - touch: `wellforge-plugin/scripts/forgerun/recovery.py`, `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/lifecycle.py`, `wellforge-plugin/scripts/forgerun/__init__.py`, `wellforge-plugin/scripts/tests/forgerun-recovery.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: a probe built on the WF-005 fake adapter covers every answer; raising, timing out (injected timer), `unknown`, `unsupported` and `inconclusive` never make a task `ready`; `not_found` makes the attempt `lost` but leaves intents to their own resolution; renew/complete/rebind between probe and record → `raced`, nothing stale written; recovery after the compiled plans on disk change uses the stored plan; a running second pass changes nothing; recovery never claims, resumes, cancels or creates attempts (asserted on the fake's call log); `mise run check -- --quick` green

- [x] T6: Replay and exports — `replay.rebuild/verify`, `export_jsonl` (one read snapshot, canonical, header, no timestamps/host), `export_trace` (v3 from recorded facts, `run_open` refused, absent stays absent), atomic publish (temp in target dir, fsync, rename, dir fsync) — refs: AC-7.1, AC-7.2, AC-7.3, AC-7.4 — deps: T5
  - touch: `wellforge-plugin/scripts/forgerun/replay.py`, `wellforge-plugin/scripts/forgerun/export.py`, `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/__init__.py`, `wellforge-plugin/scripts/tests/forgerun-replay.test.py`, `wellforge-plugin/scripts/tests/forgerun-export.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: corrupted materialized rows are restored exactly by replay; two exports of one state are byte-identical; a v3 export is accepted by `run-report.load_runs` and gives `forge-state.py --json` the same verdicts and done gate as an equivalent hand-written trace; an open run is refused; `mise run check -- --quick` green

- [x] T7: Historical import and the WF-006 fixture — `importer.import_trace` (size cap, RecursionError/ValueError handled, schema via run-report's `ACCEPTED_SCHEMAS`, shape via its rules, original bytes + sha256 + provenance, read-only historical run, repeat no-op, same run id different bytes `conflict`), historical export of the original bytes; fixture from the WF-006 run trace with local paths scrubbed — refs: AC-8.1, AC-8.2, AC-8.3, AC-8.4, AC-8.5, AC-8.6, AC-7.5 — deps: T6
  - touch: `wellforge-plugin/scripts/forgerun/importer.py`, `wellforge-plugin/scripts/forgerun/export.py`, `wellforge-plugin/scripts/forgerun/store.py`, `wellforge-plugin/scripts/forgerun/__init__.py`, `wellforge-plugin/scripts/tests/forgerun-import.test.py`, `wellforge-plugin/scripts/tests/fixtures/forgerun/**`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the existing v1/v2/v3 fixtures import as historical, refuse every mutation and leave their sources unchanged; malformed (incl. deeply nested, tested on Linux with a large stack as the WF-006 lesson requires) and unknown-schema traces are refused with nothing written; the WF-006 fixture (5 rounds vs cap 2, extensions, FAIL 72.7 → PASS 84.5 → 88.2 → 86.4, reopen by revert) round-trips without normalization, and a native run recording the same facts exports all of them; existing `run-report.test.py` and `forge-state.test.py` untouched and green; `mise run check -- --quick` green

- [x] T8: Thin CLI `forge-run.py` — every verb in plan "API contracts", JSON on stdout, exit codes 0/1/2/3, package located by path — refs: AC-9.1, AC-9.2 — deps: T7
  - touch: `wellforge-plugin/scripts/forge-run.py`, `wellforge-plugin/scripts/tests/forgerun-cli.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every verb driven through CLI and API gives the same result; the CLI holds no logic of its own (argument parsing and printing only); an import scan finds only stdlib modules in the package and CLI; `mise run check -- --quick` green

- [x] T9: Crash and concurrency suites — `tests/forgerun_driver.py` (installs named crash hooks, file barriers, file-backed shared FakeClock); crash points at dispatch, completion, handoff, mid-transaction, mid-migration, mid-export; N-process claims, concurrent run creation, live stale worker, export during writes — refs: AC-10.1, AC-10.2, AC-10.3, AC-10.4, AC-10.5, AC-10.6, AC-10.9, AC-10.10, AC-10.12, AC-1.4, AC-2.1, AC-4.4 — deps: T8
  - touch: `wellforge-plugin/scripts/tests/forgerun_driver.py`, `wellforge-plugin/scripts/tests/forgerun-crash.test.py`, `wellforge-plugin/scripts/tests/forgerun-concurrency.test.py`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `wellforge-plugin/scripts/forgerun/hooks.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: each boundary crash leaves state and journal consistent and recovery resolves it without a duplicate attempt or effect record; 8 concurrent claimers yield exactly one lease; 8 concurrent creators yield distinct run ids; a live worker whose lease expired is refused after ownership changes; an export taken during writes equals replay of its prefix; no `time.sleep` in the suites; both suites pass 20 consecutive runs; no environment variable can trigger a crash point (grep + test); `mise run check -- --quick` green

- [x] T10: Distribution — `adapters/deterministic.py` ships the `forgerun` package directory and `forge-run.py`; Codex package regenerated with the generator (never by hand); install test imports `forgerun` from the generated layout — refs: AC-9.4, AC-9.3 — deps: T9
  - touch: `adapters/deterministic.py`, `wellforge-codex-plugin/**`, `scripts/tests/codex-plugin.test.py`, `scripts/tests/forgerun-install.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `adapters/codex/generate.py` regenerates the package with no hand edit; `codex-plugin.test.py` (drift) passes; the install test runs `forge-run.py doctor` from the generated tree; `mise run check -- --quick` green

- [x] T11: Documentation, pins and architecture map — AGENTS.md (commands, open work, prerequisite), docs/FEATURES.md, README, site/index.html, docs/plans/PLAN.md (Phase 55), PLUGIN-MIGRATIONS.md (next version entry: additive library + CLI, SQLite ≥ 3.51.3 prerequisite, nothing existing changes), the observability skill pointing at the store as the durable form, ADR-pin test (each required ADR topic present), Groma mapping via the tool — refs: AC-9.3, AC-9.5, AC-9.6, AC-2.11, AC-4.6, AC-5.5 — deps: T10
  - touch: `AGENTS.md`, `README.md`, `docs/FEATURES.md`, `docs/plans/PLAN.md`, `site/index.html`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `wellforge-plugin/skills/observability/SKILL.md`, `wellforge-codex-plugin/**`, `scripts/tests/forgerun-adr.test.py`, `groma/**`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `check-docs.py` green; the ADR-pin test passes; the Codex package is regenerated after the skill edit; `mise run groma` maps the new components with no unmapped forgerun path; full `mise run check` (alone, copier on PATH) green

- [x] T12: All gates green, spec status → done — refs: all ACs — deps: T1, T2, T3, T4, T5, T6, T7, T8, T9, T10, T11
  - touch: `specs/20261206-durable-run-state/*`
  - done when: the relevant full checks pass; QE verdict PASS; eval PASS ≥ 80; `/wellforge:done` passes its gate and sets `status: done`

## Coverage

| AC | Tasks |
|---|---|
| AC-1.1, AC-1.3 | T2 |
| AC-1.2 | T5 |
| AC-1.4 | T2, T9 |
| AC-2.1 | T1, T2, T9 |
| AC-2.2–AC-2.9, AC-2.12 | T1 |
| AC-2.10 | T4 |
| AC-2.11 | T1, T11 |
| AC-3.1 | T1 |
| AC-3.2–AC-3.5 | T2 |
| AC-4.1–AC-4.3 | T3 |
| AC-4.4 | T9 |
| AC-4.5 | T1, T3 |
| AC-4.6 | T11 |
| AC-5.1–AC-5.4 | T4 |
| AC-5.5 | T11 |
| AC-6.1–AC-6.6 | T5 |
| AC-7.1–AC-7.4 | T6 |
| AC-7.5 | T7 |
| AC-8.1–AC-8.6 | T7 |
| AC-9.1, AC-9.2 | T8 |
| AC-9.3 | T10, T11 |
| AC-9.4 | T10 |
| AC-9.5, AC-9.6 | T11 |
| AC-10.1–AC-10.5, AC-10.10, AC-10.12 | T9 |
| AC-10.6 | T4, T9 |
| AC-10.7 | T5 |
| AC-10.8 | T1 |
| AC-10.9 | T1, T9 |
| AC-10.11 | T3 |
| AC-10.13 | T1, T5 |
