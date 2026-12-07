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
