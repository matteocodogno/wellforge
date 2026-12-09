---
spec: 20261207
generated: 2026-12-07
synced: 2026-12-08
---

# Tasks: Workspace and worker isolation (WF-008)

Derived from plan.md §16 (approved 2026-12-07, maintainer: "approvo", including the four
interpretations — `quarantined` non-blocking; tombstones and exposure records non-blocking; a
`retired` obligation never lets its task become `ready` again; `attested_loss` refused while the
runtime answers — and the checkpoint order). All tasks share the `forgeworker`/`forgerun`
packages, `ci.yml` and `scripts/check-all.sh`, so they run **sequentially**.

**Checkpoint 1** (the fourth review's sequencing advice, approved): T1, T2, T4, T5, T6, T7 — the
WF-007 v2 amendment with its released-v1-client and direct-SQL suites, the Engine API client, the
fence, the runtime and the quiescence layer, all verified against the fake Engine API server.
After T7 the main loop runs QE and the owasp-reviewer on that slice and reports to the maintainer
before T3 and T8–T17 start.

**Checkpoint 1 remediation round 1 (2026-12-08, plan §19):** fixes the security findings and approved amendments A1–A4, B1, C1–C3 in the already-ticked T1, T2, T4–T7 files (their touch lists; `forgeworker/__init__.py` and `forgeworker/fs.py`/`procid.py` included), then re-runs QE + security on a new candidate. T3, T8–T17 stay blocked until the maintainer reviews it. B2 (mandatory duplicate-name probe at worker-backend initialization) is owned by T8/T13.

Every suite that adds tests is wired into `scripts/check-all.sh` and a CI step on a managed Python
(as WF-007 did) and must pass with `PYTHONDONTWRITEBYTECODE` unset (CI parity, WF-007 lesson).

- [x] T1: Base modules — `forgeworker/errors.py` (closed code set §5.4), `clock.py` (sleep-inclusive deadlines; injectable), `fs.py` (owner-only dirs, `O_NOFOLLOW`/`dir_fd`, ownership/symlink checks, `F_FULLFSYNC`), `procid.py` (process identity = pid + start time + `node_boot_session`; process-group handling) — refs: AC-8.1, AC-8.2, AC-14.4 — deps: none
  - touch: `wellforge-plugin/scripts/forgeworker/__init__.py`, `wellforge-plugin/scripts/forgeworker/errors.py`, `wellforge-plugin/scripts/forgeworker/clock.py`, `wellforge-plugin/scripts/forgeworker/fs.py`, `wellforge-plugin/scripts/forgeworker/procid.py`, `wellforge-plugin/scripts/tests/forgeworker-base.test.py`, `wellforge-plugin/scripts/tests/forgeworker_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the base suite passes on host and in the Linux container (bytecode on); symlink/ownership violations, PID-reuse and clock-injection cases are covered; `mise run check -- --quick` green

- [x] T2: WF-007 v2 — migration (forward-only, transactional, concurrent-safe), §7.1 tables, triggers and constraints (transition graph, immutables, revision, gates G1–G5, `attempt_seals` check, volume `never_created` needs `barrier_ref`), per-write-transaction schema revalidation, obligations API + inspector registry + commit protocol, reasons, replay handlers, recovery obligation phase over every native run, `credential_exposures` table; released-v1-client (`plugin-v2.80.0`) and direct-SQL suites — refs: AC-13.1, AC-13.2, AC-13.3, AC-13.4, AC-13.5, AC-13.6, AC-13.7, AC-2.6, AC-2.7, AC-7.1, AC-14.7, AC-17.1 — deps: T1
  - touch: `wellforge-plugin/scripts/forgerun/**`, `wellforge-plugin/scripts/tests/forgerun-*.test.py`, `wellforge-plugin/scripts/tests/forgerun-obligations.test.py`, `wellforge-plugin/scripts/tests/forgerun-v1client.test.py`, `wellforge-plugin/scripts/tests/fixtures/forgerun-v1/**`, `wellforge-plugin/scripts/tests/forgerun_testlib.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every existing WF-007 suite passes unmodified on a v2 store (AC-13.7); the v1 client from `plugin-v2.80.0` (connection opened before migration, prepared statements, concurrent transactions, interrupted migration) and direct SQL cannot violate any obligation invariant; human `resolve`/admin end/`close_run` cannot discharge an obligation; recovery scans waiting and closed native runs; mutants of each trigger and gate are killed

- [x] T3: First-stage check, `node.py` identity layers (`node.json` incl. `profile`, `service_uid`, `operator_uid`), `closure.py` static Mach-O/ELF parser, `doctor` (read-only) incl. store-rollback detection — verify the UNVERIFIED macOS sources (§8.9), the macOS clocks and the first-stage module set first — refs: AC-15.1, AC-16.1, AC-16.3, AC-1.2 — deps: T2
  - touch: `wellforge-plugin/scripts/forgeworker/node.py`, `wellforge-plugin/scripts/forgeworker/closure.py`, `wellforge-plugin/scripts/forgeworker/doctor.py`, `wellforge-plugin/scripts/forge-worker.py`, `wellforge-plugin/scripts/tests/forgeworker-node.test.py`, `wellforge-plugin/scripts/tests/forgeworker-closure.test.py`, `wellforge-plugin/scripts/tests/fixtures/forgeworker-closure/**`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: planted writable components (dylib dir, `.pth`, `__pycache__`, symlink parent, loader env) yield `closure_unverified`; identity mismatches and admin/console/operator service uids yield `identity_mismatch`; no inspected binary is executed (exec spy); rollback detection refuses; results recorded for each UNVERIFIED source

- [x] T4: `dockerapi.py` (stdlib Engine API client over the validated unix socket: version negotiation, bounded responses, strict errors, only §6 endpoints incl. archive/networks/volumes/df) + the fake Engine API server for tests (scripted delays, withheld responses, resets, name conflicts, 404-after-removal) — refs: AC-2.8, AC-5.4, AC-14.1 — deps: T1
  - touch: `wellforge-plugin/scripts/forgeworker/dockerapi.py`, `wellforge-plugin/scripts/tests/forgeworker-dockerapi.test.py`, `wellforge-plugin/scripts/tests/fakedocker.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every §6 endpoint is exercised against the fake server; oversize/malformed/unsupported-version responses are refused with distinct errors; no environment, context, config or plugin is consulted; a real-daemon smoke (Docker Desktop or Lima locally, Linux CI) passes for the read-only endpoints

- [x] T5: `fence.py` — per-attempt `ops.lock` (identity checks), immediate owner registration (gap handled), `seal`, `ops.journal` with `may_execute` before the first request byte, roles (one role and one attempt per process, `role_conflict`), refusing lease read, bounded holds and timeout ordering — refs: AC-14.1, AC-14.2, AC-14.3, AC-14.4 — deps: T2, T4
  - touch: `wellforge-plugin/scripts/forgeworker/fence.py`, `wellforge-plugin/scripts/tests/forgeworker-fence.test.py`, `wellforge-plugin/scripts/tests/forgeworker_driver.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: deterministic suites (driver processes, barriers, no sleeps) prove: no mutating request or credential byte after the seal; lock-file replacement detected; registration gap → explicit uncertainty; a verifier never targets another verifier, a scheduler or a multi-role process; a failed lease read refuses with zero requests sent

- [x] T6: `runtime.py` — runtime registration, sentinel volume, canary `daemon_epoch`, continuity checks, `epoch_changed` start refusal, retirement (evidence classes, `attested_loss` refused while the runtime answers, `runtime cleanup` of a retired-but-answering runtime) — refs: AC-15.2, AC-15.3, AC-7.6 — deps: T5
  - touch: `wellforge-plugin/scripts/forgeworker/runtime.py`, `wellforge-plugin/scripts/tests/forgeworker-runtime.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: replacement, missing sentinel, changed endpoint and restored/cloned data root yield `unknown`; graceful restart is not a barrier; retirement never authorizes a new attempt nor discharges exposures; cleanup acts only on recorded obligations' objects

- [x] T7: `quiesce.py` (nonce adoption, container/network tombstones, removal by id, volume quarantine, barriers (a)/(b) with the barrier canary observed after the controller's death, `tombstone_lost`) + `inspector.py` + `reconcile.py` (`reconcile_attempt` vs read-only inspection) — refs: AC-14.5, AC-14.7, AC-13.4, AC-13.5, AC-10.8, AC-10.9, AC-10.11 — deps: T6
  - touch: `wellforge-plugin/scripts/forgeworker/quiesce.py`, `wellforge-plugin/scripts/forgeworker/inspector.py`, `wellforge-plugin/scripts/forgeworker/reconcile.py`, `wellforge-plugin/scripts/tests/forgeworker-quiesce.test.py`, `wellforge-plugin/scripts/tests/forgeworker-reconcile.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: against the fake server, delayed create/start, withheld responses, crash after 201 before confirm (ends `released`), daemon restart between check and send, sleep/wake (injected clock), foreign and look-alike objects, and 0/1/20/21/100+ resources all converge without reassignment while anything may still act; a tombstone is retained until a proven barrier; no `never_created` from timeout or absence

- [x] T8: `policy.py` (guarantee matrix as data, negotiation) + `authz.py` (autonomous capability gate in code; scheduler refused on trusted-development nodes) — refs: AC-1.1, AC-1.2, AC-1.3, AC-4.1, AC-4.4, AC-4.5, AC-4.6, AC-16.2 — deps: T3, T7
  - touch: `wellforge-plugin/scripts/forgeworker/policy.py`, `wellforge-plugin/scripts/forgeworker/authz.py`, `wellforge-plugin/scripts/tests/forgeworker-policy.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every U cell is refused with zero mutating requests; `unrestricted` and grants refused on autonomous nodes; a registered verifier alone does not enable them; synthetic-credential tests have no production bypass
  - also (plan §19 B2): the duplicate-network-name 409 capability check is mandatory at worker-backend initialization — tracked temporary resources, fenced, verified cleanup, refused when unsupported

- [x] T9: `credentials.py` (grants allowlist/denylist, name regex, resolver env/fd with injected failure modes), `bootstrap.py` (image-side, `-I -S`, bounded stdin), best-effort redaction, credential exposure records, image definition + `images.py` verification (no build command) — refs: AC-3.1, AC-3.2, AC-3.3, AC-3.4, AC-3.7, AC-3.8, AC-3.9, AC-12.1, AC-12.2, AC-12.3, AC-12.4, AC-5.3, AC-14.6, AC-17.1 — deps: T8
  - touch: `wellforge-plugin/scripts/forgeworker/credentials.py`, `wellforge-plugin/scripts/forgeworker/images.py`, `adapters/worker-image/**`, `wellforge-plugin/scripts/tests/forgeworker-credentials.test.py`, `wellforge-plugin/scripts/tests/forgeworker-images.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: synthetic values never appear in argv, inspect output, logs, store, exports or errors; every resolver failure mode yields its distinct code with no fallback; bootstrap refuses reserved names; image verification refuses mismatched Id/RepoDigests/provenance

- [x] T10: `workspace.py` (source acquisition from the control-plane-owned common dir, hardened git env, alternates refused, `revision_unreachable`, depth 1 default), `tarpolicy.py`, provisioning helper, disk monitoring — refs: AC-6.1, AC-6.4, AC-6.6, AC-3.5, AC-3.6, AC-11.4 — deps: T9
  - touch: `wellforge-plugin/scripts/forgeworker/workspace.py`, `wellforge-plugin/scripts/forgeworker/tarpolicy.py`, `wellforge-plugin/scripts/forgeworker/helpers/**`, `wellforge-plugin/scripts/tests/forgeworker-workspace.test.py`, `wellforge-plugin/scripts/tests/forgeworker-tarpolicy.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: planted source hooks/fsmonitor/filters never run; the tar policy refuses links, devices, `..`, oversize and excess entries both ways; archive transfers use the HEAD-checked exact mount point; the disk threshold cancels

- [x] T11: `handoff.py` (byte-copy git objects, bundle + patch + reports built in the helper, host collection with `O_NOFOLLOW|O_NONBLOCK`) + quarantine seeded from the source + accepted-refs registry — refs: AC-6.2, AC-6.3, AC-6.5, AC-10.10 — deps: T10
  - touch: `wellforge-plugin/scripts/forgeworker/handoff.py`, `wellforge-plugin/scripts/forgeworker/quarantine.py`, `wellforge-plugin/scripts/tests/forgeworker-handoff.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every E2/E11-A2 adversarial scenario is refused with canaries silent; required outputs collected before cleanup or cleanup refuses; quarantine refs deleted on rejection

- [x] T12: Backends — `backends/base.py` (LaunchSpec, ExecutionBackend, handle rule), `backends/host.py` (trusted development only), `backends/container.py` (worker profile, pod network, services, `unrestricted` bridge, empty PortBindings) — refs: AC-1.4, AC-2.1, AC-2.2, AC-2.3, AC-2.4, AC-2.5, AC-4.2, AC-4.3, AC-4.7, AC-5.1, AC-5.2, AC-5.5, AC-5.6, AC-5.7, AC-5.8, AC-9.1, AC-9.2, AC-9.3 — deps: T11
  - touch: `wellforge-plugin/scripts/forgeworker/backends/**`, `wellforge-plugin/scripts/tests/forgeworker-backends.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the profile is verified from inside the container (not from arguments); pod reachability tests pass (positive controls, forbidden destinations fail); the adapter tripwire test passes

- [x] T13: Cancellation, cleanup, `run.py` (dedicated controller process per attempt), CLI `forge-worker.py` (thin) — refs: AC-7.1, AC-7.2, AC-7.3, AC-7.4, AC-7.5, AC-10.7, AC-10.12 — deps: T12
  - touch: `wellforge-plugin/scripts/forgeworker/cancel.py`, `wellforge-plugin/scripts/forgeworker/cleanup.py`, `wellforge-plugin/scripts/forgeworker/run.py`, `wellforge-plugin/scripts/forge-worker.py`, `wellforge-plugin/scripts/tests/forgeworker-run.test.py`, `wellforge-plugin/scripts/tests/forgeworker-cli.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: staged cancellation verified; termination uncertainty blocks release; cleanup idempotent and owned-only; CLI ≡ library
  - also (plan §19 B2): the duplicate-network-name 409 capability check is mandatory at worker-backend initialization — tracked temporary resources, fenced, verified cleanup, refused when unsupported

- [x] T13a: Host backend end to end — wire `HostBackend` into `run.py` (trusted development, `unrestricted` only), open a `host_process_group` obligation before the leader starts, confirm it, cancel per §8.4 (`killpg` of the identity-verified leader, (pid, start time) pairs; macOS unverified remainder → `unknown`, blocks release), and settle `host_process_group` obligations in the verifier per §8.10 (inspector finding from process identity; never from absence alone) — refs: AC-7.2, AC-2.5, AC-9.1, AC-1.4 — deps: T13
  - touch: `wellforge-plugin/scripts/forgeworker/run.py`, `wellforge-plugin/scripts/forgeworker/cancel.py`, `wellforge-plugin/scripts/forgeworker/backends/host.py`, `wellforge-plugin/scripts/forgeworker/inspector.py`, `wellforge-plugin/scripts/forgeworker/quiesce.py`, `wellforge-plugin/scripts/forgeworker/reconcile.py`, `wellforge-plugin/scripts/tests/forgeworker-run.test.py`, `wellforge-plugin/scripts/tests/forgeworker-reconcile.test.py`, `wellforge-plugin/scripts/tests/forgeworker-quiesce.test.py`
  - done when: a trusted-development host run completes through `run.py` and its `host_process_group` obligation ends `released` only on a verified-gone process group; a surviving child or macOS remainder keeps it `unknown` and blocks release; a controller crash converges through `reconcile_attempt`; no `released` from absence alone

- [x] T14: Real-Docker CI (Linux rootless + rootful, mandatory, never skipped) and the macOS Lima rootless verification checklist with provenance — refs: AC-10.1, AC-10.2, AC-10.3, AC-10.4, AC-10.5, AC-10.6, AC-10.13, AC-10.14, AC-12.5, AC-12.6 — deps: T13
  - touch: `.github/workflows/ci.yml`, `wellforge-plugin/scripts/tests/forgeworker-docker.test.py`, `docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`, `scripts/check-all.sh`
  - done when: the Docker suite passes on both Linux modes in CI with provenance recorded; missing Docker fails the job; the Lima checklist is executed locally and recorded

- [x] T15: Documentation and ADRs — rewrite the seven ADRs to the final code, add the plan §18 ADRs, AGENTS.md, docs/FEATURES.md, README, docs/plans/PLAN.md, site, PLUGIN-MIGRATIONS (next version: WF-007 v2 migration, new library/CLI, nothing existing changes), worktree-isolation skill (interactive vs unattended guarantees) — refs: AC-11.1, AC-11.2, AC-4.8 — deps: T14
  - touch: `docs/adr/**`, `AGENTS.md`, `README.md`, `docs/FEATURES.md`, `docs/plans/PLAN.md`, `site/index.html`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `wellforge-plugin/skills/worktree-isolation/SKILL.md`, `wellforge-codex-plugin/**`, `scripts/tests/forgeworker-adr.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `check-docs.py` green; ADR-pin test passes; no doc claims a guarantee the matrix marks N or U

- [x] T16: Distribution and architecture map — deterministic layer ships `forgeworker` + `forge-worker.py`, Codex regenerated by the generator, install test; Groma `worker-isolation` container via the tool — refs: AC-11.3 — deps: T15
  - touch: `adapters/deterministic.py`, `wellforge-codex-plugin/**`, `scripts/tests/forgeworker-install.test.py`, `groma/**`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `codex-plugin.test.py` and the install test pass; `mise run groma -- view` maps every forgeworker path

- [ ] T17: All gates green, spec status → done — refs: all ACs — deps: T1, T2, T3, T4, T5, T6, T7, T8, T9, T10, T11, T12, T13, T13a, T14, T15, T16
  - touch: `specs/20261207-workspace-isolation/*`
  - done when: the relevant full checks pass; QE verdict PASS; eval PASS ≥ 80; `/wellforge:done` passes its gate and sets `status: done`

## Coverage

Every WF-008 AC in plan §12 is served by at least one task above; ACs whose deliverable column
names WF-008B/008C/009/010 are served here only for WF-008's verifiable part (e.g. AC-3.9 stand-in
harness in T9, AC-12.5/12.6 fail-closed checks in T14). Remaining ACs not named explicitly in a
task line (AC-3.6 named in T10; AC-4.8 in T15) are covered as listed; QE checks the mapping
against plan §12 at checkpoint 1 and at T17.
