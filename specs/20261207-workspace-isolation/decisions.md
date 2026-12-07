# Decisions — Workspace and worker isolation (WF-008)

Choices the agents made that the spec, plan and tasks did not dictate. Disagree with one?
It is drift: amend the spec/plan and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-07 (4ae3a9c)
- reinterpretation: macOS `node_boot_session` = `kern.bootsessionuuid` only (plan §8.9 says boottime + session UUID) — why: boottime moves when the wall clock is stepped; a false reboot would create a false barrier (§8.7 a) — where: `forgeworker/procid.py`
- reinterpretation: `Timeouts.validate()` raises `TimeoutsInvalid(ValueError)`, not a `WorkerError` — why: the closed §5.4 set has no suitable code — where: `forgeworker/clock.py`
- default: `Timeouts.lease` default = the plan's lower bound 3 × (T_boot + T_op) = 180 s — where: `clock.py`
- scope: all `fs` violations use `fs_unsafe_path` with `detail.reason` (symlink, not_directory, not_regular, not_socket, owner, mode, missing, not_normalized, too_large, fullfsync_failed) — where: `forgeworker/fs.py`
- default: path chains refuse a sticky world-writable ancestor unless `allow_sticky=True` (explicit opt-in for /tmp in tests/containers) — where: `fs.py`
- scope: ACLs/xattrs not inspected by `fs` (T3 closure checks own it) — where: `fs.py`
- assumption: paths handed to fs helpers are normalized and symlink-free; any symlink in the chain (incl. macOS /var) is refused, not resolved; callers resolve realpath first — where: `fs.py`
- default: `signal_verified`/`signal_group_verified` return a `SignalResult` (sent, reason, method, race_detected) for mismatches and raise `unverifiable` only when a fact cannot be read; T5 maps results to fence codes — where: `forgeworker/procid.py`
- scope: allowed signals SIGTERM, SIGKILL, SIGINT, SIGHUP, SIGSTOP, SIGCONT; pid ≤ 1 and own pid never signalled — where: `procid.py`
- default: process start time is an opaque string compared for equality (macOS "sec.usec", Linux clock ticks) — where: `procid.py`
- scope: check-all gets its own forgeworker runner (python3 ≥ 3.9 else managed uv 3.13), bytecode writing on; the generic loop skips `forgeworker-*` — where: `scripts/check-all.sh`
- note: sleep inclusion of `CLOCK_MONOTONIC` (macOS) / `CLOCK_BOOTTIME` (Linux) is UNVERIFIED at runtime (documentation only); macOS `kinfo_proc` offsets verified on this host (arm64, 26.3), Intel macOS unverified; Linux readers use `pidfd`; unknown platforms fail closed (`unverifiable`); `F_FULLFSYNC` failure fails closed. Results: host 243/0 (also /usr/bin/python3 3.9.6), container 241/0 (root and uid 1000), 13 mutants killed.

## T2 drift · main loop · 2026-12-07
- AC-13.7 as written ("the full WF-007 suite passes on v2 unmodified") cannot hold: any real schema v2 fails 18 assertions in 6 suites that hard-code schema version 1 or use WF-007's synthetic-v2 migration scaffolding (measured by the T2 agent with a probe, reverted). None asserts obligation, lease, recovery, replay or historical-run semantics. Handled as drift: plan AC-13.7 amended to allow only version-literal edits and replacement of the synthetic-v2 scaffolding by the real v2 (v1-only-client role → released `plugin-v2.80.0` client); every edited assertion is listed in T2's decisions. Flagged to the maintainer in the checkpoint-1 report.
- extension (second stop): `forgerun-lifecycle.test.py` pins the reason sets exactly; plan §7.1 adds `resource_unreconciled` to `RECOVERY_REASONS` and `NEEDS_HUMAN_REASONS` → 4 assertions. AC-13.7 amendment extended to plan-mandated closed-set additions in exact-set pins (reason sets, error codes, the error table of docs/adr/20261206-run-state-store-sqlite.md pinned by `forgerun-adr.test.py`). No semantic assertion changes.

## T2 · backend-dev · 2026-12-07 (dcee60f)
- edited WF-007 assertions (within the AC-13.7 amendment): forgerun-lifecycle 4 reason-set pins (+`resource_unreconciled`); forgerun-db "info() schema version and kind" (1,'git')→(2,'git'); forgerun-leases "default clock" 1→2; forgerun-location "refusal names both versions" (99,1)→(99,2); forgerun-store "v1 schema carries the new trigger…" (1,1)→(2,2); forgerun-import and forgerun-export JSONL header `schema_version` 1→2; forgerun-migrations synthetic-v2 scaffolding → real v2 + released v1 client (new store at 2; meta gains `schema_contract`); forgerun-crash migration block uses the released client and the real v2; `install_synthetic_v2()` and the driver's `v2` prefix removed. No effect/lease/recovery/replay-semantics/historical-run assertion changed.
- reinterpretation: recover sends a task to `recovery_required(resource_unreconciled)` when only blocking obligations remain (self-heals on the next pass) and to `needs_human(resource_unreconciled)` when a retired obligation is present (plan §7.5 said "needs_human … or stays recovery_required") — where: `recovery._decide`
- reinterpretation: the `schema_contract` hash covers only the v2 tables, indexes and triggers — why: the existing WF-007 recovery suite drops WF-007's own `plans` triggers on a live store — where: `migrations.contract`/`verify_contract`
- reinterpretation: replay `MATERIALIZED` includes the 5 new tables but an empty v2 table is omitted from the result; v2 handlers in `V2_HANDLERS` beside `HANDLERS` — why: keeps the v1 replay shape and the existing handler-set assertion — where: `replay.py`
- default: replay's in-memory DB gets tables and indexes, not triggers — why: replay rebuilds validated history; run-scoped replay lacks the store-wide `runtime.retired` event — where: `migrations.Guard`, `replay._empty`
- default: `obligations.open` adds `daemon_id`, `endpoint`, optional `request_id`, `guards`, `authority` (Verifier required for tombstones); `bind_attempt`, `seal_attempt`, `retire_runtime`, `record_credential_exposure` are module functions — where: `obligations.py`
- default: findings are `(name, argument)` tuples in an `Observation`; `removed` on a tombstone needs `barrier_ref`; `removed` from `quarantined` needs no create citation; a controller may report only created/present/removed/inconclusive — where: `obligations.py`
- default: exactly 36 named triggers (one per rule), adding beyond plan §7.3: `held` requires `ever_held=1`; `barrier_ref` set only by the move to `never_created`/`released`; `ob_insert_live` checks task/run match; attempt delete = existing v1 `attempts_no_delete` — where: `migrations.py`
- default: trigger refusals are `<code>/<rule>`, mapped by `store._map_sql` to `invalid_transition`/`resource_obligation_open`/`attempt_sealed` with `detail.rule` — where: `migrations._trigger`, `store._map_sql`
- default: `observe` records stale observations as a rejected report entry + `obligation.rejected` journal event instead of raising; an inspector that raises/times out/answers badly changes nothing and is not recorded as a request — where: `obligations.observe`
- default: the inspector runs in `recovery._guarded`'s worker thread (must not reuse the Store's connection); `deadline` is a monotonic float; `current_node_binding_digest` optional — where: `obligations.observe`
- scope: store-side `retire_runtime` and `record_credential_exposure` implemented for tests; control-plane evidence verification in later tasks — where: `obligations.py`
- scope: recovery with `reconcile_resources=True` skips an attempt whose task lease is live (`lease_live`) and takes the seal itself (`sealed_by` = authorizer); `Store.recover`/`recovery.reconcile` gain `reconcile_resources=False`, `authorized_by=None`; report gains `obligations` (additive) — where: `recovery.py`, `store.py`
- scope: 4 new error codes added to the ADR error table; committed Codex copy of forgerun regenerated — where: `docs/adr/20261206-run-state-store-sqlite.md`, `wellforge-codex-plugin/**`
- scope: mutation harness `forgerun-obligations-mutants.py` not wired in sweeps (minutes per run); the v1 fixture (verbatim `git archive` of `plugin-v2.80.0`) is committed because CI checkouts are shallow with no tags — where: `tests/`
- assumption: the v1 suite opens obligations through the v2 API and builds the "finished task, blocking obligation" state with a trigger dropped once on a throwaway store — where: `forgerun-v1client.test.py`
- results: host all forgerun suites green (obligations 261, obligations-api 282, v1client 51, migrations 41, lifecycle 113, …); container root + uid 1000 green; crash/concurrency 20/20 both; 232 mutants: 222 killed, 10 documented equivalents; gaps: `doctor --obligations` CLI not wired (library `list_obligations`), reconcile_attempt store half only (lock/seal file/Docker settlement in T5–T7), no CLI for retire/bind/seal yet.

## T4 · backend-dev · 2026-12-07 (c57b76f)
- default: a mutating call needs a `before_send` hook or an explicit `allow_unfenced`; otherwise `UnfencedMutation` before any I/O (T5 cannot forget `may_execute`) — where: `forgeworker/dockerapi.py`
- reinterpretation: `DockerApiError` (status outside the expected set, `outcome=error`) is a plain Exception; transport failures are `WorkerError` subclasses (`backend_unavailable`/`timeout`) with distinct `.reason`, `.outcome=unknown`, `.sent` — why: no §5.4 code for a daemon status; callers settle by context (§8.6) — where: `dockerapi.py`
- reinterpretation: `ping`/`version`/`negotiate` wrap every failure as `backend_unavailable` (cause in `detail.cause_*`), so a timeout there is not code `timeout` — why: plan §6 — where: `dockerapi.py`
- default: negotiation cached per client instance; any response with `Api-Version` < 1.43 refused — where: `dockerapi.py`
- default: the duplicate-network-name 409 probe is opt-in (`negotiate(probe_network_name=)`) and goes through the mutation hook (it creates/removes networks) — where: `dockerapi.py`
- default: containers/networks addressed by 64-hex id only, images by `sha256:<Id>` only (create refuses non-sha256 → never pulls); kill signals regex-validated; archive paths must be the exact normalized absolute mount point — where: `dockerapi.py`
- default: strict status/content expectations (e.g. `start` only 204; 304/redirect/wrong content type → error/malformed) — where: `dockerapi.py`
- assumption: error bodies read to ≤ 4 KiB; message = JSON `message` or text — where: `dockerapi.py`
- default: attach reads unbounded in time by default, bounded in bytes (64 MiB output, 1 MiB frame, 64 KiB cumulative stdin); writes use the T_boot deadline — where: `dockerapi.py`
- default: `SOCK_CLOEXEC` on Linux; on macOS the socket is made non-inheritable (PEP 446), asserted by a test — where: `dockerapi.py`
- scope: real-daemon calls limited to `/_ping`, `/version`, `/info` (local Docker Desktop socket, read-only); CI step sets `WF_DOCKER_SMOKE_SOCKET=/var/run/docker.sock` so the smoke is mandatory there (not yet run in CI) — where: test, `ci.yml`
- default: fake daemon `restart("kill")` aborts held requests, `restart("graceful")` lets them finish (E12 T5) — where: `tests/fakedocker.py`
- results: 272/0 on host (3.14, bytecode on), all passed on /usr/bin/python3 3.9.6 (263 at that point), Linux containers 3.12 root + uid 1000 272/0; 30-run stress clean; 40 mutants: 38 killed, 2 equivalent; strict-parsing/cap code test-after (validated by mutation, no prior red claimed).

## T5 · backend-dev · 2026-12-07 (1d24b2f)
- reinterpretation: a verifier mutates only after sealing, and only under its own seal id (an adopted seal counts). `capability_unavailable` when it has not sealed, `attempt_sealed` for another verifier's seal — why: plan §8.2 says "no seal (or caller is the sealing verifier)"; the literal reading would let a verifier mutate before sealing — where: `fence._checks`
- reinterpretation: a controller `seal()`, an inspector/scheduler/admin `acquire`, or a second controller is `role_conflict` with `detail.reason` (`role_may_not_lock`, `controller_exists`) — why: no better code in the closed §5.4 set — where: `fence.acquire`, `become_controller`
- reinterpretation: an identified controller holder that does not release within T_v gives `timeout`; an identified verifier gives `verifier_busy` — why: §8.1 names `verifier_busy` for a hung verifier only — where: `fence._expire_wait`
- reinterpretation: a lock file is never replaced or re-created by the fence; its first-seen (dev, ino) is remembered per fence and a later mismatch is `fs_unsafe_path/replaced` after retrying within T_v — why: strengthens §8.1 "mismatch → retry, never proceed" — where: `fence._file_matches`
- scope: the lease, binding and seal sources are injected callables (`LeaseStatus`); the forgerun adapters (`store_lease_reader`, `store_binding_reader`, `store_seal_recorder`) are lazy and the lease reader never writes — why: the fence stays importable without SQLite — where: `fence.py`
- scope: the store-bound test section is mandatory only with `WF_REQUIRE_STORE=1` (CI sets it) and prints "SKIPPED: not a verification" otherwise — why: `check-all.sh`'s `forgeworker_py` may pick a system Python with SQLite < 3.51.3 — where: `forgeworker-fence.test.py`, `ci.yml`
- scope: the mutation harness is not committed (not in the `touch:` list) — where: n/a
- scope: T5 is ticked in `tasks.md` in this feature worktree because the caller said to — where: `specs/.../tasks.md`
- default: lease read errors propagate unchanged (the read's own exception), and a negative result is a forgerun `StoreError` (`stale_lease` / `lease_expired`) — why: plan §8.2 "the read's error" — where: `fence._lease_check`
- default: lease margin is T_op for operations and T_boot + T_op for the bootstrap hold; a remaining time ≤ 0 is also `lease_expired` — where: `fence.guarded_call`, `bootstrap_hold`
- default: node check needs a `binding_reader` and a `node_digest` (else `unverifiable`); unbound or different gives `wrong_node` — why: fail closed; T3 supplies the node digest — where: `fence._check_node`
- default: the journal `seq` of a lock acquisition is the journal byte offset at registration — where: `fence._tail_prefix`
- default: a torn journal tail is closed with a leading newline by the next lock holder before its registration line; the torn bytes remain one `{"ev":"corrupt"}` entry — where: `fence._register_holder`
- default: the seal file is created with temp file plus `link` (atomic, exclusive, never torn) and any entry named `seal` counts as sealed — where: `fence._write_seal`, `_read_seal`
- default: the WF-007 seal request id is `fence-seal:<seal_id>`, and an adopting verifier records the first sealer's `sealed_by` — where: `fence.seal`
- default: a hold allows only the declared mutating ops in order (one for `guarded_call`; attach then start for the bootstrap). Anything else is `FenceViolation` (a RuntimeError, not a worker code) — where: `fence._before_send`
- default: `verify_identity` runs after the checks and again in `before_send`, so a swap after the checks is refused before byte 1 — where: `fence`
- default: `terminate_controller` signals the controller's process group by default (`group=True`), refuses a verifier in the same group, and verifies exit by identity gone/other plus an acquirable `ctl.lock` — where: `fence.terminate_controller`
- default: the node-wide registry cross-check scans every attempt journal under the runs root (cap 20000 attempts) and answers `lock_owner_unidentified` if it cannot read them all; injectable via `registry=` — where: `fence.JournalRegistry`
- default: after `fork` a child drops the fence's descriptors without unlocking and resets the role registry (`os.register_at_fork`); any use is `role_conflict` (`forked_child`) — where: `fence`
- results: fence 326/0 host (3.13.18, SQLite 3.54.1), 20× clean; Linux root + uid 1000 326/0 and 20/20; quick check rc=0; 66 mutants, 2 equivalent survivors. Interfaces left: T6 continuity/daemon_epoch callables; T7 tombstones/settlement/barriers; T13 controller must setsid; holds not interrupted mid-body; torn tail + unlocked `process.registered` can lose that line (safe direction).

## T6 · backend-dev · 2026-12-07 (5100294)
- reinterpretation: the ledger is `<state>/runtimes/<id>/{runtime.json, rt.lock, rt.journal}` plus `<state>/node.lock`; the identity record lives in `runtime.json`, not `node.json` — why: `node.json` and its "registered runtimes" are T3's; T3 can reference these records — where: `runtime.py`
- reinterpretation: a graceful restart and a kill with the same identity both give `continuous` with `epoch_changed=True`; the canary exit code is only reported — why: plan 8.9 ("not a barrier"); the barrier rule is T7's — where: `check_continuity`
- reinterpretation: `attested_loss` is refused only when the endpoint answers with the recorded daemon ID and sentinel nonce (the plan's exact condition) or when the answer cannot be judged; "no" is only connect-refused, a missing socket, another daemon ID, or a missing or different sentinel; timeouts, 5xx and a non-socket file at the path fail closed — why: closed-set plan text plus fail-closed for the unjudgeable — where: `_endpoint_answers`
- scope: the T6 box is ticked in `tasks.md` in this feature worktree because the caller said so — where: `tasks.md`
- scope: `forgeworker/__init__.py` is not updated with `runtime` in `__all__` (outside T6 touch) — where: `forgeworker/__init__.py`
- scope: the mutation harness is not committed; 2 surviving mutants (node.lock TOCTOU guard unreachable deterministically; `evidence_class` in digest equivalent) — where: n/a
- scope: `forge-worker runtime register|retire|cleanup` CLI not wired (outside touch); real data-root readers are T3's; real-daemon canary/255 mapping UNVERIFIED (fake only) — where: n/a
- assumption: a half-registered runtime (`state: registering`) cannot be opened, retired or cleaned up — where: `Runtime.open`, `retire`
- default: endpoint identity is the exact socket path (`unix://<path>`), not the inode — why: a daemon restart recreates the socket file — where: `runtime.py`
- default: data-root evidence is an injected reader returning a non-empty string, mandatory at registration (`unverifiable` otherwise) and compared at every continuity check; an unreadable reader gives `unknown` — where: `Runtime.register`, `_data_root_reasons`
- default: sentinel volume is `wf-sentinel-<nonce32>` with labels `wf.role=sentinel`, `wf.runtime`, `wf.nonce`, driver `local`; the post-create check covers labels, name, driver and `CreatedAt` — where: `runtime.py`
- default: label scheme `wf.role`, `wf.run`, `wf.attempt`, `wf.nonce`, `wf.runtime`, exported as `LABEL_*` — where: `runtime.py`
- default: the epoch canary is `wf-canary-<runtime>-<seq>`, `Cmd ["sleep","1000000"]`, `RestartPolicy no`, with its name and nonce persisted before the create so a lost answer is adopted, never doubled — where: `_start_canary`
- default: `daemon_epoch` is the running canary's container id, or `None`; `creation_epoch` raises `epoch_changed` when none runs; `guard_start` also refuses a missing creation epoch — why: `None == None` must never allow a start — where: `current_epoch`, `creation_epoch`, `guard_start`
- default: unknown-reason set `endpoint_changed`, `daemon_unavailable`, `daemon_id_changed`, `sentinel_missing|changed|unverified`, `data_root_changed|unverifiable`; the fence sees them as `continuity_lost` with `detail.reasons`; endpoint checked first — where: `check_continuity`, `require_continuity`
- default: `rotate_epoch` requires continuity and keeps the old canary (T7 reads its exit code); history keeps last 16 epochs, journal keeps all — where: `rotate_epoch`
- default: a daemon that answers with the recorded ID but without its sentinel allows `attested_loss` — why: the plan's literal condition (surprising edge) — where: `_endpoint_answers`
- default: classes 1 and 2 need injected `Observers` (processes, persistent_state; plus decommission for class 1); evidence digest is SHA-256 of runtime id, daemon id, class, reference and observations — where: `Observers`, `_observe`, `_verified_retirement`
- default: a retired runtime's daemon ID can never be registered again under another runtime id (`ownership_mismatch`, `daemon_already_registered`) — where: `_check_unique`
- default: retirement marks the ledger first, then applies the store retirement with request id `retire:<retirement_id>`; tries every store, raises the first error; a rerun with identical authority/class/reference resumes, any other is refused — where: `retire`, `_apply_retirement`
- default: cleanup considers only `retired` obligations of this runtime; objects re-verified by run/attempt/nonce labels before removal and verified gone after; any non-removed outcome raises `cleanup_incomplete` — where: `cleanup`, `_clean_one`
- default: ledger holds bounded to T_op, journal `may_execute` before the first byte; `rt.lock`/`node.lock` waits time out as `timeout`, never `lock_owner_unidentified` — where: `_hold`
- default: `runtime.py` imports `forgerun` lazily — where: `runtime.py`
- default: CI step sets `WF_REQUIRE_STORE=1`; check-all prints SKIPPED on old SQLite — where: `ci.yml`, `check-all.sh`
- results: host 3.13.18/SQLite 3.54.1 295/0 (9× stable); Linux root + uid 1000 295/0; /usr/bin/python3 3.9.6 238/0 (store SKIPPED); quick check passed; 123 mutants, 121 killed.
