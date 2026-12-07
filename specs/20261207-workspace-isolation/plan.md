---
spec: 20261207
status: draft
---

# Plan: Workspace and Worker Isolation (WF-008) — consolidated, normative

This plan replaces every earlier plan text. History, superseded designs and review responses are in `plan-history.md`;
reviews in `design-review.md` (DR1), `design-rereview.md` (DR2), `design-review-3.md` (DR3); evidence in
`feasibility.md` (FE, E1–E12) and `auth-research.md` (AR). Baseline: `main` at plugin 2.80.0 (`plugin-v2.80.0`, the
first and only released WF-007 v1 client).

**Citation keys.** spec §TM (Threat model), §DP (Deployment profiles and platforms), §GM (Guarantee matrix), §I1–I10
(invariants), §S-D1…S-D9 (spec "Decomposition and amendments after the second review"), §ACam (spec "Acceptance-criteria
amendments"). **M1–M9** are the maintainer's binding decisions after the third review (given to the architect as D1–D9;
renamed here because DR3 flagged the D-label collision): M1 SQLite enforcement, M2 TCB/inspector, M3 runtime retirement,
M4 node identity, M5 process model and quiescence, M6 closure, M7 autonomous capability gate, M8 credentials, M9
non-open runs. ADRs: ADR-ws (`20261207-private-checkout-workspace`), ADR-cred (`…-credential-delivery-and-resolver`),
ADR-cb (`…-container-backend-profile`), ADR-eb (`…-execution-backend-abstraction`), ADR-fence
(`…-external-operation-fencing`), ADR-ob (`…-managed-resource-obligations`), ADR-dep (`…-reference-deployment`). WF7 =
`wellforge-plugin/scripts/forgerun/`. Words: **must/never** are requirements; **UNVERIFIED** marks a claim no
experiment has established yet (it becomes a test, never an assumption).

---

## 1. Scope and deliverable boundaries

**WF-008 delivers** (S-D1…S-D9, M1–M9): the `forgeworker` library + thin `forge-worker.py` CLI; the `host` backend
(trusted development only) and the `container` backend over a stdlib Docker Engine API client; the run-owned volume
workspace with trusted provisioning/handoff helpers and the source-seeded quarantine; credential grants, the `env`/`fd`
resolver and the stdin bootstrap; the `none` and `run-local` (pod) network policies and the refusal paths; the
per-attempt fence (lock, seal, `may_execute` journal), tombstone quiescence, barriers and quarantine; node and runtime
identity, runtime retirement; the WF-007 contract amendment v1→v2 (obligations, triggers, inspector protocol, recovery
integration); the `doctor` closure and capability checks; the autonomous capability gate in code; the reference worker
image + build/provenance tooling; Linux CI (rootless + rootful) and the macOS Lima verification checklist; ADR rewrites
and docs.

**Not WF-008** (scope freeze, M-scope): no distributed coordination, custom hypervisor or runtime, general Docker SDK,
centralized attestation/TPM, secret-management platform, or controlled egress.

| Feature | Owns | Consumes from WF-008 |
|---|---|---|
| WF-008B Autonomous Deployment | service identity; protected install incl. standalone Python (M6); Lima/rootless runtime install + boot autostart; node provisioning (identity files, DMI copy on Linux); non-interactive machine credentials; boot recovery; real unattended harness auth (AC-3.9 gate) | `doctor` checks, node/runtime registration commands, error codes |
| WF-008C Controlled Egress | an enforced outbound policy (new policy name), IPv4/IPv6/DNS, metadata/host/daemon/cross-run denial, verified non-bypassable | policy registry, capability gate (M7) |
| WF-009 | scheduler; operator→service request channel (authn, caller authz, transport); automatic `reconcile_attempt`; credential renewal/revocation orchestration (M8); service installation | library API, obligations API, authorization-verifier registry |
| WF-010 | policy/approval enforcement; credential governance (M8) | authorization-verifier registry, exposure records |
| WF-016 | cross-node migration, fleet coordination (M4: never done by WF-008) | node bindings |

**Production enablement gates** (spec §S-D "Release gate"; §DP). A capability is enabled in code only when its gate is
met; until then it is `capability_unavailable` (§3):

| Profile | Gate (all required) |
|---|---|
| Autonomous isolated, offline (no grants; `none`/`run-local`) | WF-008 ACs pass (Linux CI rootless+rootful, macOS Lima checklist); node provisioned by WF-008B; `doctor` closure pass on the node |
| Autonomous isolated with grants | the above + a registered authorization verifier (WF-009/WF-010) approving each grant (M7) |
| Autonomous cloud-connected (model API egress) | the above + WF-008C enforced egress policy verified; `unrestricted` never qualifies (M7, §DP "Controlled egress") |
| macOS autonomous declared production-ready | the above + WF-009 service installation, unattended boot recovery, real-harness verification (§DP) |

## 2. Threat model (single, normative)

**Assets** (§TM): granted credentials; the operator's/host's credentials and configuration; the original repository and
its git metadata; the WF-007 store; the node and runtime state (node identity files, runs root, ops journals,
quarantine); other runs' workspaces, processes, services, artifacts; host resources (disk, daemon); integrity of
accepted artifacts.

**Untrusted:** the worker and all it runs; repository content (code, hooks, `.gitattributes`, config); worker output and
artifacts (incl. tar streams and git objects it produced); services in a run's pod (worker-equivalent, FE E11-A3); other
workers; any process not running as the control-plane identity; adapters' `LaunchSpec`s (data, validated) (ADR-eb).

**Trusted computing base (M2, §TM, S-D4):** the **control-plane identity** (dedicated service user or equivalent OS
separation, §DP) and every process running as it — the WF-008 library/CLI, WF-007, the registered inspector and
authorization verifier, the credential resolver, WF-009 when it runs as that identity; the files in the verified closure
(§5.3); the host administrator; the kernel; the Docker daemon behind the validated endpoint; the trusted operator for
administrative decisions (retirement, reprovisioning). A compromised control-plane identity can write the store, the
journals and the inspector directly: **no claim is made against it** (M2); SQLite triggers are not protection against a
principal with unrestricted DB/schema access (M1).

**Out of scope** (§TM): malicious host administrator, daemon or kernel; container escape via kernel/runtime bugs; side
channels; disclosure of an intentionally granted credential; exfiltration over a network the policy allows; faithful
block-level clones of a node or runtime (§8.9 limits); revocation of credentials or reversal of external operations
(M8).

**Unattended (I9, §TM):** no TTY, no GUI, possibly a locked keychain; a hang, a fallback or a value in an error message
is a violation. Provisioning and governance may involve a human; routine execution, reconciliation and retirement
commands never require interaction (M3, M6).

## 3. Capability and guarantee matrix (single, normative)

**Profile is a node property** read from the protected node configuration (`node.json`, §8.9), never a request parameter
(M7). Cells: **E** enforced and tested by behaviour; **N** not enforced (stated, never claimed); **U** unavailable
(refused before any side effect, nothing launched, I5).

| Backend × policy | Trusted-development node | Autonomous isolated node | Code-level gate (`policy.negotiate`) |
|---|---|---|---|
| `host` × `unrestricted` | available; guarantees: env construction only; needs `trusted_host=True` + caller authorization | **U** | `capability_unavailable` (profile), `host_not_trusted`, `unrestricted_not_authorized` |
| `host` × `none`/`run-local`/`allowlist` | **U** | **U** | `network_policy_unsupported` (AC-4.6) |
| `container` × `none` | available; container properties E against the worker, N against same-uid host processes (labelled `trusted_development`) | **E** when closure (§5.3), endpoint/continuity (§8.9) and runtime self-test pass | `backend_unavailable`, `closure_unverified`, `continuity_lost` |
| `container` × `run-local` (pod) | as above | **E** when the pod self-test also passes, else **U** | `network_policy_unsupported` (AC-4.3) |
| `container` × `unrestricted` | available, reduced; caller authorization + preflight refusal (§11) | **U** until WF-008C (M7: authorization never substitutes for an isolation mechanism) | `capability_unavailable`, `unrestricted_not_authorized`, `unrestricted_unsafe_host` |
| `container` × `allowlist` | **U** | **U** (WF-008C) | `network_policy_unsupported` (AC-4.4) |
| credential grants | allowed: declared names + caller authorization record (recorded, not proof) | allowed only if registered authorization verifier approves AND prerequisites verified AND policy ∈ {`none`,`run-local`} enforced; otherwise **U** (M7) | `grant_not_declared`, `grant_reserved`, `grant_not_authorized`, `capability_unavailable` |

**Guarantee matrix** (§GM, corrected per DR1 F1/F2; container columns hold only on autonomous nodes):

| Property | `host` (dev) | container `none` | container `run-local` | container `unrestricted` (dev only) |
|---|---|---|---|---|
| explicit env, no inherited credentials (I1/I2 delivery) | env vars only; worker reads every file/socket of the operator uid (N) | E | E | env only; ambient network credentials (metadata, host services) N |
| filesystem isolation from host HOME, git metadata, WF-007 store, other runs (I3) | N | E | E | E |
| process isolation from other runs (I3) | N | E | E | E |
| no access to other runs' services (I3) | N | E | E (own pod only) | N |
| no outbound network / exfiltration path | N | E | E (no external route) | N |
| resource limits CPU/memory/PIDs | N | E | E | E |
| disk: hard caps for tmpfs, logs, read-only root; volumes monitored only (AC-11.4) | N | E/monitored | E/monitored | E/monitored |
| verified termination on cancel (I6) | process group; macOS remainder unverified → blocks release | E | E | E |

## 4. Deployment responsibility matrix

Mac Studio and Mac mini (Apple Silicon) are first-class autonomous targets (§DP, S-D3). WF-008 **checks and fails
closed**; WF-008B **provisions**. A check that cannot run without interaction or root reports
`unverifiable` and fails the autonomous gate (M6).

| Item | macOS Lima rootless (autonomous reference) | Linux rootless (autonomous reference) | Linux rootful, dedicated host (accepted, root-equivalent) | Docker Desktop (dev only) | `host` backend (dev only) |
|---|---|---|---|---|---|
| Control-plane identity | 008B: `_wellforge`, non-admin, no GUI; 008: euid == configured uid, refuses root | 008B: system user + linger; 008: same | 008B: user in `docker` group; 008: same + "root-equivalent" label | none (operator) | none (operator) |
| Protected install + standalone Python | 008B installs (root- or service-owned); 008: closure check §5.3 | same | same | not required | not required |
| Runtime install + profile | 008B: Lima ≥ 2.2, `vz`, `--mount-none`, socket-only forward; 008: static read of instance config + self-test (AC-5.8) | 008B: rootless dockerd, cgroup delegation; 008: self-test (limits from cgroup files) | 008B: dockerd; 008: self-test | 008: endpoint + ID check only | n/a |
| Boot start | 008B: Lima `autostart --condition=boot --user` (UNVERIFIED, FE B1) | 008B: systemd user unit + linger | 008B: systemd | not before login (FE B7) | n/a |
| Node identity files | 008B creates `node.json`; 008 verifies layers §8.9 | 008B also copies DMI uuid to a root-owned readable file | same | 008 creates (dev) | 008 creates (dev) |
| Runtime registration (sentinel, canary) | 008: `forge-worker runtime register` (non-interactive) | same | same | same | n/a |
| Closure / capability `doctor` | 008 | 008 | 008 | 008 (reported, not gating) | 008 (reported) |
| Machine credentials | 008B (no Keychain unlock); 008: `env`/`fd` only | 008B; 008 same | same | operator env/fd | operator env/fd |
| Authorization verifier | WF-009/010 registers; 008: registry + gate | same | same | not required | not required |
| Controlled egress | WF-008C | WF-008C | WF-008C | n/a | n/a |

## 5. Architecture and module layout

Groma (as-built, `run-state-store` container): this feature changes components `store`, `recovery`, `replay`,
`storage-engine` (migrations) and `forge-run`; it adds a container `worker-isolation` that groma does not yet have
(finding for the groma update in T16).

```
wellforge-plugin/scripts/forge-worker.py   thin CLI → forgeworker API; JSON out; exit 0 ok/1 refused/2 usage/3 unavailable
wellforge-plugin/scripts/forgeworker/
  errors.py (§5.4) · clock.py (wall + sleep-inclusive, §8.5) · procid.py (identity, roles, pidfd, §5.2)
  node.py (node.json, identity layers, profile, §8.9) · closure.py (static Mach-O/ELF parser, path chains, §5.3)
  fs.py (owner-only, O_NOFOLLOW/dir_fd, AC-8.1) · tarpolicy.py (§9.3) · dockerapi.py (§6)
  fence.py (ctl/ops locks, seal, journal, registration, §8.1) · runtime.py (ledger, sentinel, canary epochs,
  continuity, retirement, §7.7/§8.9) · quiesce.py (tombstones, barriers, quarantine, §8.6-8.8)
  inspector.py (registered WF-007 inspector, §7.4) · authz.py (verifier registry + gate, §10.4)
  policy.py (matrix §3 as data, negotiation) · credentials.py (grants, resolver, exposures, §10)
  workspace.py, handoff.py (§9) · backends/{base,host,container}.py (LaunchSpec, ExecutionBackend, ADR-eb)
  cancel.py, cleanup.py · reconcile.py (reconcile_attempt, inspect_attempt, doctor --obligations)
  run.py (negotiate → resolve → prepare → launch → wait/cancel → handoff → cleanup)
wellforge-plugin/scripts/forgerun/  migrations.py (V2) · obligations.py (API, inspector registry, commit)
  store.py (gates, per-transaction schema check) · recovery.py (obligation phase) · lifecycle.py · replay.py · errors.py
adapters/worker-image/  Dockerfile (pinned base, git, uid 10001, no VOLUME), bootstrap.py, provision.sh, handoff.sh
```

### 5.1 Trusted invocation boundary (S-D4, M2, M7)

The trusted caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0,
and on autonomous nodes refuse unless euid == the configured service uid (`host_not_trusted`). No listening socket,
spool or privileged interface is exposed. Caller-side authorization records (`authorized_by`, scope, time) are recorded
as evidence, never as proof. The interpreter runs `-I -S` from the protected installation with `PYTHON*`, `DYLD_*`,
`LD_*` absent from its environment (refused at start, §5.3).

### 5.2 Process-role model (M5)

| Role | Count | May take `ops.lock` | May terminate |
|---|---|---|---|
| `controller` | exactly one per attempt per node, enforced by `ctl.lock` (flock held for the process lifetime, registered as below) | yes, bounded holds only | nothing but its own children |
| `verifier` (`reconcile_attempt`, recovery inspector in reconcile mode) | any number; one holds the lock at a time | yes, bounded per step | only a registered `controller` of the **same attempt** whose identity is verified (below) |
| `inspector` (read-only: `inspect_attempt`, `doctor`) | any | **no** | nothing |
| `scheduler` (WF-009) | — | no | nothing via WF-008 |
| `admin` (retire, reprovision, runtime register) | one per node at a time (`node.lock`) | runtime lock only | nothing |

**Process identity** = (pid, kernel process start time, node boot epoch, pgid, random per-process token) recorded at
registration. Linux start time from `/proc/<pid>/stat` field 22 + boot_id; macOS from `kinfo_proc.p_starttime` via
`sysctl` (ctypes) + boot session (UNVERIFIED API detail, T3 test). **Termination rule:** a verifier signals a controller
only if its registration record names role `controller` and this attempt, the boot epoch is current, the live process's
start time equals the record, and pgid == pid (group leader). Linux: `pidfd_open` → re-verify → `pidfd_send_signal`;
macOS: verify → `kill`, then re-verify; the residual pid-reuse race on macOS is stated (§15). Group kill (`killpg`) only
while the verified leader is alive (a live leader keeps its pgid from reuse). A verifier never signals another verifier,
the scheduler, an admin, an unregistered or unidentifiable process, or anything after its own deadline. Exit is verified
by successful lock acquisition plus start-time mismatch/absence of the pid.

### 5.3 Closure verification (M6, S-D2; DR2 F1, DR3 F1)

`doctor` and every autonomous negotiation verify, read-only and without executing anything not yet verified: (1)
`realpath` and the full parent chain of every trusted path is root- or service-owned and not group/other-writable (ACLs
refused); (2) the interpreter, `sys.prefix`, stdlib, `lib-dynload`, every module file in `sys.modules` after import of
forgeworker/forgerun, no `pyvenv.cfg` redirection, no `.pth` processing (`-S`); (3) **native libraries by static
load-command inspection** (own stdlib parser: Mach-O `LC_LOAD_DYLIB`/`LC_LOAD_WEAK_DYLIB`/`LC_REEXPORT_DYLIB`/
`LC_RPATH` with `@rpath/@loader_path/@executable_path`; ELF `DT_NEEDED`/`DT_RUNPATH`/`DT_RPATH` and the loader's default
dirs), every resolved library and **every directory earlier in its search order**; libraries in the macOS dyld shared
cache / sealed system volume are accepted as OS; (4) git binary, `git --exec-path` tree (executed only after the binary
and its libraries passed), `git-upload-pack`; (5) dynamic-loader paths and environment, runtime configuration (absence
of `DYLD_*`, `LD_*`, `PYTHON*`, `GIT_*` system config honoured only as `GIT_CONFIG_NOSYSTEM=1`); (6) virtualization
dependencies: `limactl`, `share/lima`, instance config (`mounts: []`, port-forwards = socket only), Lima home chain;
Linux rootless dockerd/rootlesskit binaries and unit files where readable; (7) Docker socket path and parents; runs
root, node state dir, repository `.git` incl. the WF-007 store. Static inspection is **not complete proof** (no dlopen
tracing, no code-signature validation): stated (§15). WF-008 ships requirements + checks + `doctor`; making them pass is
WF-008B.

### 5.4 Error codes (closed set)

`backend_unavailable`, `closure_unverified`, `capability_unavailable`, `host_not_trusted`, `network_policy_unsupported`,
`unrestricted_not_authorized`, `unrestricted_unsafe_host`, `image_unverified`, `continuity_lost`,
`node_identity_mismatch`, `wrong_node`, `runtime_retired`, `epoch_changed`, `credential_unavailable`,
`credential_locked`, `credential_timeout`, `credential_source_unsupported`, `grant_reserved`, `grant_not_declared`,
`grant_not_authorized`, `workspace_secret_file`, `workspace_symlink_escape`, `revision_unauthorized`,
`archive_rejected`, `handoff_rejected`, `required_output_missing`, `termination_unverified`, `ownership_mismatch`,
`tombstone_not_established`, `lock_owner_unidentified`, `verifier_busy`, `attempt_sealed`, `cleanup_incomplete`,
`fs_unsafe_path`, `disk_quota_exceeded`, `timeout`; plus WF-007 codes (new in v2: `resource_obligation_open`,
`observation_stale`, `inspector_unregistered`).

## 6. Docker Engine API operation coverage (complete)

Client: `http.client` over `AF_UNIX`, `SOCK_CLOEXEC`, explicit socket path (closure-checked), no
contexts/env/config/CLI/plugins/redirects; one request per connection for mutating calls; strict JSON (`json.loads` with
size cap and depth limit 64); status outside the expected set → `DockerApiError(status, message≤4 KiB)`. **Version
negotiation:** `GET /_ping`, `GET /version`; requests use the pinned prefix `/v1.43/`; require daemon `ApiVersion ≥
1.43` and `MinAPIVersion ≤ 1.43` (FE E12 T3: 29.10.1 min 1.40) and a start-up probe that a duplicate network name
returns 409; else `backend_unavailable`. **Journal:** every row marked mutating appends `may_execute` (fsync) before the
first request byte and an outcome (`ok` | `error` | `unknown`) after; only a 2xx with a parsed id/body is a conclusive
positive; **no response, error or disconnect is ever a conclusive negative** (S-D1). Default timeouts: connect 2 s; T_op
30 s; T_boot 30 s; T_v 90 s (§8.5).

| Endpoint | Purpose | Mutating / fenced | Timeout | Response cap | Error handling |
|---|---|---|---|---|---|
| `GET /_ping`, `GET /version` | reachability, API negotiation | no | 2 s | 4 KiB | any failure → `backend_unavailable` |
| `GET /info` | daemon ID, rootless, cgroup, driver | no | T_op | 1 MiB | ID ≠ record → `continuity_lost` |
| `GET /images/{id}/json` | image identity (Id, RepoDigests, Config.Volumes/Env/User, platform) | no | T_op | 1 MiB | mismatch → `image_unverified` |
| `POST /containers/create?name=` | sandbox, service, worker, helpers, tombstone, canary | yes, `ops.lock` (runtime lock for canary) | T_op | 64 KiB | 201 → id, then post-create inspect assertions; 409/404/other → `error` (settled by §8.6, never "not created") |
| `GET /containers/{id}/json` | profile assertions, state, termination evidence | no | T_op | 1 MiB | 404 by **id** on verified continuity = removal evidence; inspect **by name** is never an existence check (FE E12 T1) |
| `GET /containers/json?all=1&filters=` | nonce adoption, census | no | T_op | 8 MiB | oversize/parse failure → result not authoritative (`unknown`) (AC-7.4) |
| `POST /containers/{id}/attach?stream=1&stdin=1&stdout=1&stderr=1` | bootstrap stdin + output stream (hijacked) | yes (opening stdin), inside the bootstrap hold | T_boot for setup; reads unbounded in time, capped in bytes | output: run-owned file cap (default 64 MiB) | write side closed in the hold; read side outside the lock |
| `POST /containers/{id}/start` | start | yes | T_op / inside T_boot | 4 KiB | refused unless creation epoch == current epoch (§8.9) |
| `POST /containers/{id}/wait?condition=not-running` | exit notification | no | caller deadline | 4 KiB | never evidence alone; confirmed by inspect |
| `POST /containers/{id}/kill` | cancellation | yes (short) | T_op | 4 KiB | outcome `unknown` → settled by removal by id |
| `DELETE /containers/{id}?force=1&v=1` | removal (incl. anonymous volumes) | yes | T_op | 4 KiB | verified by `GET …/json` 404 by id |
| `HEAD /containers/{id}/archive?path=` | stat of the exact mount point | no | T_op | stat header 4 KiB | `linkTarget` non-empty, not a dir, or path ≠ recorded mount point → `archive_rejected` |
| `PUT /containers/{id}/archive?path=` | upload provisioning input into a created, never-started helper | yes | T_op | 4 KiB | client-built tar only; non-2xx = **partial** (not atomic, FE E12 T6) → discard volume, reprovision with fresh names |
| `GET /containers/{id}/archive?path=` | collect handoff outputs from an exited helper | no (read), host import fenced | T_op | tar caps §9.3 | own tar reader; any violation → `handoff_rejected` |
| `POST /volumes/create` | ws/in/out volumes, runtime sentinel | yes | T_op | 64 KiB | idempotent on name (FE E11-A4): verify labels + `CreatedAt` + driver opts after; mismatch → `ownership_mismatch` |
| `GET /volumes/{name}` | inspection | no | T_op | 64 KiB | 404 is never `never_created` (M5) |
| `DELETE /volumes/{name}` | removal | yes | T_op | 4 KiB | 409 in use → remove consumers by id first |
| `POST /networks/create`, `GET /networks/{id}`, `DELETE /networks/{id}` | run bridge for `unrestricted` (trusted-dev only) | create/delete yes | T_op | 64 KiB | names unique (FE E12 T3), tombstone-able |

Not used anywhere: exec, build, pull, logs, commit, events, plugins, swarm, the Docker CLI. Containers are created from
`sha256:<recorded Id>` (the API never pulls); image build/pull is a provisioning command (`forge-worker image
build|verify`) outside the run path (PH Q1).

## 7. Managed-resource lifecycle — WF-007 schema v2 (single, authoritative)

### 7.1 Schema v2 (forward-only, `user_version` 1→2; ADR-ob, M1, M2, M3, M8)

New tables (no existing row rewritten; v1 stores gain empty tables):

- `resource_obligations(obligation_id PK, run_id, task_id, attempt_id NOT NULL REFERENCES …, node_id, runtime_id,
  daemon_id, endpoint, kind CHECK IN ('volume','container','network', 'tombstone','host_process_group'), role, name,
  nonce, guards NULL REFERENCES resource_obligations, object_id NULL, ever_held INTEGER CHECK IN (0,1), state CHECK IN
  ('open', 'held','unknown','quarantined','released','never_created','retired'), barrier_ref NULL, revision INTEGER,
  evidence TEXT, opened_at, updated_at)` (`object_id`: container/network id; volume = name + `CreatedAt` recorded at
  post-create verification); `UNIQUE(runtime_id, name) WHERE kind <> 'tombstone'`; `UNIQUE(guards) WHERE kind =
  'tombstone'`.
- `attempt_bindings(attempt_id PK, node_id, node_binding_digest, runtime_id, bound_at)` — written once, before the
  attempt's first obligation.
- `attempt_seals(attempt_id PK, seal_id, sealed_at, sealed_by, request_id)` — insert-only.
- `runtime_retirements(runtime_id PK, retirement_id, evidence_class, authorized_by, record, at)` — insert-only (§7.7).
- `credential_exposures(exposure_id PK, attempt_id, worker_obligation_id, grant_name, source_kind, declared_lifetime,
  declared_revocation, recorded_at)` — insert-only (§10.5).
- Journal events: `obligation.opened|observed|rejected`, `attempt.bound`, `attempt.sealed`, `runtime.retired`,
  `credential.exposed`; each with a replay handler; replay's `MATERIALIZED` includes the new tables.

New lifecycle reasons: `resource_unreconciled` in both `RECOVERY_REASONS` and `NEEDS_HUMAN_REASONS` (WF7
`lifecycle.py`).

### 7.2 States and the complete transition table

**Blocking** states: `open`, `held`, `unknown` (kind ≠ `tombstone`). **Non-blocking, non-terminal:** `quarantined`; any
`tombstone` obligation. **Terminal:** `released`, `never_created`, `retired`.

- `quarantined` (new, minimal): existence cannot be decided yet, but the resource is contained — the attempt is sealed,
  no controller can act, every consumer name is tombstoned or its object removed by id, so nothing can run in or mount
  it; only a volume whose create outcome is unconcluded can be here (§8.8). Justification: without it, an unsettleable
  volume create would block its task forever although nothing can use the volume (M5 "must not block … where safe").
- `tombstone` obligations need no extra state: `held` while the tombstone exists; `released` only with a barrier (§8.7).

| From \ to | held | unknown | quarantined | released | never_created | retired |
|---|---|---|---|---|---|---|
| (insert) → `open` | controller (holder check), before the first `may_execute`; verifier for `tombstone` (attempt sealed) | | | | | |
| `open` | finding `created`/`present` (id observed) | `inconclusive` | `contained` (volume only, §8.8) | — | `never_sent` (no `may_execute` + seal), `tombstone_established`, `absent_after_barrier` (volume) | runtime retired |
| `held` | — | `inconclusive` / continuity lost | — | `removed` (404 by id; volume: 404 by name after its single create concluded) | — (ever held) | runtime retired |
| `unknown` | `present` | — | `contained` (if never held) | `removed` (requires object id) | as from `open` (only if never held) | runtime retired |
| `quarantined` | — | `inconclusive` | — | `present`+`removed` in one observation (object id recorded) | `absent_after_barrier` | runtime retired |
| terminal | — | — | — | — | — | — |

Every other pair, and every same-state update, is `invalid_transition` (app) and aborted (trigger).

### 7.3 Database-level enforcement (M1)

Triggers created by the v2 migration (`RAISE(ABORT, '<code>')`, mapped by `_map_sql`):

1. **Obligation graph:** `BEFORE UPDATE ON resource_obligations` aborts unless `(OLD.state, NEW.state)` is a row of
   §7.2; `NEW.revision = OLD.revision + 1`; identity columns (ids, node, runtime, daemon, endpoint, kind, role, name,
   nonce, guards) unchanged; `object_id` only NULL → value, never changed; `ever_held` never decreases and is 1 whenever
   `object_id` is set; `released` requires `object_id`; `never_created` and `quarantined` require `ever_held = 0` (`quarantined` also `kind = 'volume'`); `retired` requires a
   `runtime_retirements` row; tombstone `released` and `quarantined → never_created` require `barrier_ref`.
2. **Insert:** state `open`, revision 0, no object id; an `attempt_bindings` row with the same node and runtime;
   non-tombstone: attempt `claimed`/`running`, task `claimed`/`running`, run `open`; tombstone: an `attempt_seals` row
   and `guards` in the same attempt.
3. **No deletes** on the five new tables; `BEFORE DELETE ON tasks/runs/attempts` aborts when any obligation references
   them (independent of `PRAGMA foreign_keys`).
4. **Gates** (all alternative transitions, any writer):
   - G1 claim: `BEFORE INSERT ON attempts` and `tasks.state → 'claimed'` abort if the task has a blocking **or retired**
     obligation (retirement never authorizes a new attempt, M3);
   - G2 complete: `attempts.state → succeeded|failed|cancelled` aborts on blocking obligations of the attempt;
     `tasks.state → succeeded|failed|cancelled` aborts on blocking obligations of the task (covers `complete` and
     administrative end);
   - G3 lease release: `tasks.lease_holder`/`lease_token` change aborts on blocking obligations;
   - G4 ready: `tasks.state → 'ready'` aborts on blocking or retired obligations (covers `recover` and human
     `resolve(ready)`);
   - G5 run close: `runs.state → 'closed'` aborts on blocking obligations in the run (covers `close_run` and
     `resolve(run, closed)`);
   - G6 attempt resolution by recovery (`abandoned`/`lost`) stays allowed — it is an observation about the session, not
     about resources.
5. **Append-only** journal unchanged; historical-run triggers unchanged.

The API checks the same gates first to return `resource_obligation_open` with the obligation ids; the triggers are the
backstop for every other writer (released v1 client, direct SQL). They are not protection against a principal with
unrestricted DB/schema access (M1): `doctor` verifies the trigger set by name and SQL hash and reports `store_corrupted`
if any is missing.

**Schema compatibility per write transaction (M1):** v2's `_write` reads `PRAGMA user_version` after `BEGIN IMMEDIATE`
(≠ 2 → rollback, `schema_unsupported`) and `PRAGMA schema_version`; if the latter changed since the last verification,
it re-verifies the trigger/table set in the same transaction before writing.

### 7.4 Inspector-callback verification protocol (M2)

There is **no API that accepts a caller-supplied outcome** (the earlier `verify(…, inspection result)` is withdrawn, DR3
F4).

```
forgerun.obligations.register_inspector(inspector)       # once per process; later calls refused
forgerun.obligations.open(store, *, holder, token, attempt_id, kind, role, name, nonce, runtime_id)
forgerun.obligations.observe(store, attempt_id, *, mode, authority, request_id)  # → per-obligation report
inspector.observe(snapshot, *, mode, authority, deadline) -> [Observation]
  snapshot  : obligation rows (with revision), attempt binding, seal row, task fence_counter, holder
  mode      : "confirm" (controller, read-only Docker calls) | "reconcile" (verifier, may seal/settle/remove)
  authority : Controller(holder, token) | Verifier(seal_id, authorized_by)
Observation: obligation_id, based_on_revision, node_binding_digest, runtime_id, daemon_id,
  endpoint, epoch, finding ∈ {created(id), present(id), removed(id), never_sent(journal_pos),
  tombstone_established(tombstone_obligation_id), contained(consumers), absent_after_barrier(ref),
  inconclusive(reason)}, journal_pos
```

1. **Read** (read transaction): snapshot. 2. **Inspect** (no SQLite transaction; `_guarded` with the verifier deadline):
   the inspector observes the daemon and, in `reconcile` mode, settles (§8.10).
3. **Commit** (one write transaction): re-read rows; reject with `observation_stale` (journaled as
   `obligation.rejected`, no state change) if: revision ≠ `based_on_revision`; node binding ≠ current and ≠ the attempt
   binding; daemon ID/endpoint/runtime ≠ the obligation's; `Controller` authority fails `_holder_check` or the attempt
   is sealed; `Verifier` authority's `seal_id` ≠ the `attempt_seals` row; a `created/present/removed` id ≠ a recorded
   id; or the runtime is retired.
4. The **store** maps finding → target state via §7.2 (the inspector never names a state); the trigger re-validates. No
   registered inspector → `inspector_unregistered`, nothing changes.

### 7.5 Gates, recovery scanning, `reconcile_attempt` vs inspection (S-D5, M9)

- `recover` gains an **obligation phase** before its task phases: one read scans every non-terminal obligation in
  **every** run state (`open`, `recovery_required`, `needs_human`, `closed`) and every task state (incl. `needs_human`
  and terminal tasks); for each attempt it calls `obligations.observe(mode="reconcile")` **only** when the caller passed
  resource authorization (`recover(…, reconcile_resources=True, authorized_by=…)`, WF-009 or an operator); otherwise it
  reports them. It never reopens a run, never changes a run's state or `result`, never touches a historical run, never
  resumes or dispatches.
- Task phases: `_decide` treats a blocking obligation like an unresolved effect — target
  `needs_human(resource_unreconciled)` or stays `recovery_required(resource_unreconciled)`; a task is `ready` only when
  the G4 trigger agrees.
- `reconcile_attempt(run_id, attempt_id, *, authorized_by, request_id)` — explicit, authorized, mutating (verifier
  role): lock → seal → settle (§8.10) → commit observations. Works for attempts of open, waiting and closed runs without
  reopening them (M9).
- `inspect_attempt(...)`, `doctor`, `doctor --obligations` — read-only everywhere: no store write, no lock, no seal, no
  tombstone, no Docker mutation (M9). `doctor --obligations` lists non-terminal obligations across all runs (incl.
  closed) and a daemon census of WellForge-labelled objects not in any known store (`untracked`, never deleted).

### 7.6 Lifecycle of one attempt (normal path)

bind (`attempt_bindings`) → open obligation → fenced create (`may_execute`) → `confirm` observation (`open → held`) → …
→ cancel/exit → termination verified → handoff → removal by id under the lock → `confirm` observation (`held →
released`) → `complete` (G2 passes). Any failure leaves obligations blocking until `reconcile_attempt`.

### 7.7 Runtime retirement (M3)

`forge-worker runtime retire <runtime_id> --authorized-by <who> --evidence-class <c> --evidence-ref <ref>
--confirm-runtime <runtime_id>` — non-interactive, runnable over SSH by the control-plane identity (remote
administrative recovery; no GUI/TTY/sudo).

| Evidence class (closed set) | What the control plane verifies itself |
|---|---|
| `decommissioned_by_control_plane` | it performed the decommission (Lima: delete of the instance it owns; Linux rootless: stop + removal of the data root) and observed: no runtime process (process table by uid + executable realpath), recorded persistent-state identity (VM disk / data-root dev+inode from registration) absent |
| `state_destroyed_observed` | the same two observations, decommission performed by someone else |
| `attested_loss` | nothing observable (lost/destroyed hardware); administrator attestation with reference; recorded as the weakest class |

**Insufficient alone** (refused): daemon unreachable, socket missing, changed daemon ID, missing sentinel, elapsed time,
a human statement without a class. Effects: node ledger marks the runtime `retired` (no further operations; endpoints
refusing `runtime_retired`); each known store gets a `runtime_retirements` row (audit: uid, node binding, authorized_by,
class, evidence digest, request_id) and every non-terminal obligation bound to the runtime → `retired`. **Discharges
only** the "may still exist" release obligation for G2/G5 (administrative task end and run close). **Does not:**
authorize a new attempt (G1/G4 refuse retired obligations; the work is re-planned in a new run); resolve ordinary
effects; erase credential exposures (§10.5); count as observed termination. **Remaining uncertainties**, printed in the
retirement report and `doctor`: copies of the runtime (clones, backups, snapshots) may still run resources; workers'
external operations with granted credentials may continue or have happened; credentials remain valid until revoked
(WF-009/010).

## 8. Fencing and reconciliation protocol (single, normative)

### 8.1 Files, lock identity, owner registration (ADR-fence; M5)

Per attempt, under the service-owned runs root (0700 chain, local filesystem checked by `doctor`): `ctl.lock`
(controller lifetime), `ops.lock` (bounded mutation holds), `seal`, `ops.journal` (append-only; each line fsynced,
`F_FULLFSYNC` on macOS). Per runtime, under the node state dir: `rt.lock` + `rt.journal` (sentinel, canaries, epochs).
None is ever unlinked or replaced while the attempt has a non-terminal obligation.

- **Identity:** open with `O_NOFOLLOW|O_CLOEXEC`; after `flock`, `fstat(fd)` must equal `stat(path)` and the parent
  directory's recorded (dev, ino); mismatch → release and retry within the deadline, never proceed.
- **Registration immediately after acquisition:** with SIGTERM/SIGINT/SIGHUP blocked (`pthread_sigmask`) across
  acquire→register, the holder appends `lock.acquired {seq, role, attempt, process identity §5.2}` (fsync) before any
  other action, and `lock.released {seq}` before unlock.
- **Registration gap:** SIGKILL during the gap kills the process and the kernel releases the lock (no stale holder). A
  live holder with no matching unreleased `lock.acquired` (stopped in the gap) is **unidentified**: waiters wait ≤ T_v,
  then report `lock_owner_unidentified` — never terminate, never replace the lock file, never reassign (M5). On Linux
  `/proc/locks` is supporting evidence only.
- **Bounded verifier ownership:** a verifier holds `ops.lock` for one bounded step (≤ T_op) at a time, releasing between
  steps (the seal persists). A hung verifier is never terminated or bypassed; other verifiers report `verifier_busy`
  after T_v (explicit uncertainty).

### 8.2 Per-operation rule

Every mutating row of §6 runs: (no SQLite transaction open) take `ops.lock` (≤ T_v) → check: no `seal` (or caller is the
sealing verifier); node binding == attempt binding; runtime active, daemon ID + endpoint + sentinel continuity, epoch
rule (§8.9); for controllers, a **read** of the lease with margin ≥ T_op (liveness aid only — the fence is the seal) →
append `may_execute {op, name, nonce, object id, runtime, daemon, endpoint, epoch, issuer identity}` (fsync) → request →
append outcome → release. Host-side quarantine import takes the same lock (no Docker call). Reads (inspect, list, wait,
archive GET, output streaming) take no lock.

### 8.3 Credential bootstrap hold (ADR-cred; S-D6)

One bounded hold ≤ T_boot under `ops.lock`: checks of §8.2 + container's creation epoch == current epoch + lease margin
≥ T_boot + T_op → `credential_exposures` rows were written **before** the hold (short holder-checked transaction, names
only) → `may_execute(attach)` → attach (hijacked) → `may_execute(start)` → start → write one JSON object (≤ 64 KiB) →
`shutdown(SHUT_WR)` → journal `grants_written {names}` → release. Output streaming continues on the read side outside
the lock. No credential byte is ever sent after the hold; any failure inside it → kill by id within the hold if time
remains, else under a new hold; the obligation stays `held` for cleanup.

### 8.4 Cancellation (AC-7.1)

`cancel_requested` → (lock) `kill` by id → `termination_verified` (inspect: not running, by id, on verified continuity)
→ worker removed by id (§9.3) → handoff → helpers/volumes removed → `released`. Host backend: `killpg` of the recorded leader (identity verified) → verification
by (pid, start time) pairs + canary; on macOS unverified remainder → obligation `unknown` (blocks release; AC-7.2).
After lease expiry only `reconcile_attempt` acts.

### 8.5 Timeouts and clocks (M5)

- Wall clock: WF-007 leases only; a clock step affects liveness, never safety (ADR-fence).
- **Sleep-inclusive monotonic clock** for every deadline (T_v waits, T_op/T_boot budgets, verifier deadline D_v): Linux
  `CLOCK_BOOTTIME`; macOS `CLOCK_MONOTONIC_RAW` (continues during sleep; UNVERIFIED until the T3 sleep test). A deadline
  crossed during sleep is expired on wake: the verifier re-checks D_v before sealing, before every mutation and before
  acting on any response.
- Defaults (validated at start-up, refused otherwise): connect 2 s < T_op 30 s ≤ T_boot 30 s < T_v 90 s < D_v = WF-007
  `probe_timeout_s` 300 s ≤ 3600 s; lease duration ≥ 3 × (T_boot + T_op).
- **No elapsed-time window on any clock establishes that an earlier Docker mutation completed or cannot execute** (M5;
  the former `T_settle` is withdrawn). A successful probe, a disconnect or a missing object proves neither.
- Clocks are injectable (`clock.py`); tests drive sleep/wake jumps deterministically.

### 8.6 Settlement of operations (quiescence; FE E12; M5)

A name is used by exactly one create request ever (a retry uses a fresh nonce); the journal-before- send discipline plus
the seal makes "no `may_execute` line" proof that the request was never sent.

| Recorded state of the create | Kind | Settlement by the verifier (sealed attempt) | Finding |
|---|---|---|---|
| no `may_execute` | any | none needed | `never_sent` → `never_created` |
| 201 with id | container / network | `DELETE` by id, verify 404 by id (delayed start/kill/attach/archive on a removed id → 404, FE E12 T4) | `removed` → `released` |
| 201 | volume | consumers removed by id; `DELETE` by name; verify 404 | `removed` → `released` |
| unknown or error | container / network | open a `tombstone` obligation; create a tombstone with the **same name** (`Cmd [true]`, network none, no mounts, no caps, labels `wf.role=tombstone`, from the pinned image inspected just before — FE E12 "image must be local"): **201** → original can never be created while the tombstone exists; **409** → inspect the id from the 409 body: our tombstone label → (earlier tombstone) same as 201; original → `present`, remove by id → `released`; anything else (404 image, daemon unavailable, other status) → `tombstone_not_established`, stays `unknown` | `tombstone_established` → `never_created`; tombstone `held` |
| unknown or error | volume (cannot be tombstoned, FE E12 T2) | first settle every consumer container (removed by id, tombstoned, or never sent); then inspect by name: present with our nonce labels → `DELETE` → `released`; absent → `contained` | `quarantined` (never `never_created` from absence) |
| start / attach / kill / archive PUT unknown | container-scoped | remove the container by id, verify 404 by id | `released` |
| delete unknown | any | re-inspect by id (container) / name (volume, its single create concluded); present → delete again | `released` when 404 |

### 8.7 Barriers and tombstone retention (M5; FE E12 T5)

A **barrier** for a runtime and an issuing controller holds only when both: (1) the issuing controller is verified dead
— its recorded (pid, start time, boot epoch) is not alive, or the node boot epoch changed since; and (2) a **hard daemon
epoch change** happened after its last unconcluded `may_execute`: the epoch canary current at that time has exited with
the hard-stop evidence observed in FE E12 T5 (`ExitCode 255`: daemon SIGKILL, VM stop), as seen from the new daemon
process, or the node rebooted. A graceful daemon stop (canary `137/143`) is a soft epoch change: it blocks starts (§8.9)
but is **not** a barrier (requests completed in the drain window, FE E12 T5). The exit-code mapping is verified per
runtime in CI and the macOS checklist; a runtime where it is not observed never yields barriers. Tombstones are retained
(never timed out) until a barrier; then removed by id → tombstone `released` (with `barrier_ref`). Quarantined volumes:
after a barrier, present → remove → `released`; absent → `never_created` (justified by the barrier, not by absence).
**Residuals:** a frozen (stopped, debugged, suspended) controller is not dead, so its tombstones and quarantined volumes
are retained indefinitely (liveness cost); request bytes held by an untracked process (a leaked fd) or by a
snapshot-restored host/VM could arrive after a barrier — mitigated by `SOCK_CLOEXEC`, no fork with an open Docker
connection, `close_fds` on every subprocess; snapshot restore is a clone (§8.9 limits).

### 8.8 Quarantine (M5)

When completion cannot be demonstrated, the verifier never invents an outcome: the unresolved `may_execute` line stays
in the journal (never rewritten), the attempt stays sealed, consumers are fenced, and the obligation is `quarantined`
(volumes) or stays `unknown` (anything else, blocking). Uncertainty stays scoped: gates are per task (G1–G4) and per run
(G5); `quarantined` and tombstone obligations block nothing; an `unknown` on runtime X blocks only tasks/runs holding
obligations on X.

### 8.9 Node, runtime and daemon continuity (M4, S-D7; FE E11-B4, E12 T5)

| Layer | macOS (native control plane) | Linux | Copyable? |
|---|---|---|---|
| node UUID | random, `node.json` in the protected state dir | same | yes (file) |
| state-file identity | (dev, ino, birthtime) of `node.json` recorded at provisioning — detects file-level copies (Migration Assistant, Time Machine, rsync) | (dev, ino) | survives block-level clones |
| physical host | IOPlatformUUID (`ioreg`, read-only) | DMI `product_uuid` copied by 008B into a root-owned readable file; absent → `unverifiable` | VM-assigned on Linux VMs |
| OS installation | APFS volume UUID of `/` (read-only query; UNVERIFIED tool choice, T3) | `/etc/machine-id` (copyable, stated) | yes on Linux |
| boot epoch | `kern.boottime` + boot session UUID (sysctl; UNVERIFIED name, T3) | `/proc/sys/kernel/random/boot_id` | no |
| VM (Lima) | instance disk identity (dev, ino of the instance disk under `LIMA_HOME`) bound to the host layer | n/a | block clone keeps it |
| daemon | daemon ID + endpoint + sentinel volume nonce (per runtime) | same | data-root clone keeps all three |
| daemon epoch | id of the running epoch canary (started, `sleep`, no restart policy, runtime-ledger object) | same | — |

- **Binding check** before every operation and every recovery: node UUID, state-file identity, physical host and OS
  installation must match `node.json` and the attempt binding; mismatch → `node_identity_mismatch` (all WF-008
  operations refused; `wrong_node` for attempts bound to another node UUID). Boot-epoch change is not a mismatch: it is
  barrier input (all node processes ended).
- **Reprovisioning** (`forge-worker node reprovision --authorized-by`, non-interactive) creates a new node UUID and
  binding; it **never transfers** attempts or obligations: those bound to the old binding can only be retired (§7.7),
  never reconciled from the new node.
- **Continuity:** same daemon ID + endpoint + sentinel nonce → continuity; recorded canary running → same epoch; canary
  exited → epoch change (soft or hard, §8.7): no container created in an earlier epoch is ever started (removed
  instead), containers observed not running are verified terminated and then removed by id; sentinel missing/different,
  ID or endpoint changed, daemon unavailable → `continuity_lost`: every affected obligation becomes/stays `unknown`,
  never released; ways out: continuity restored, or retirement. The canary and sentinel are runtime-ledger objects with
  the same journal discipline under `rt.lock` (DR3 "helper container with no obligation" resolved: no boot_id helper
  exists any more).
- **Limits (stated, M4):** a faithful block-level clone of a Linux node or VM, or of a daemon data root after the
  sentinel existed, is not distinguishable; a store rolled back from a backup forgets newer obligations (their objects
  appear as `untracked` in the census, never deleted). No central identity service, TPM or distributed lease is used.

### 8.10 `reconcile_attempt` algorithm (verifier)

1. Check node binding, runtime not retired, verifier deadline D_v (sleep-inclusive).
2. Take `ops.lock` (≤ T_v); identified holder that is the attempt's verified `controller` → may be terminated (§5.2) and
   re-acquired; unidentified or other role → `lock_owner_unidentified` / `verifier_busy`, stop (explicit uncertainty).
3. Write `seal` (file + dir fsync) if absent; record `attempt_seals` (short transaction).
4. For each obligation, settle per §8.6 in bounded steps (lock released between steps, D_v checked before each
   mutation); reconcile host process groups per §8.4.
5. Commit observations (§7.4); retire tombstones/quarantine only on barriers (§8.7).
6. Report per obligation: finding, new state, remaining uncertainty.

## 9. Workspace provisioning and artifact handoff (ADR-ws revised; FE E1, E2, E11-A1/A2, E12 T6)

### 9.1 Names, ownership, profile

Volumes `wf-ws|in|out-<run8>-<nonce32>`; containers `wf-prov|chown|hand|sbx|svc|wrk-<run8>-<nonce32>` (128-bit nonce).
Provisioner, worker and handoff helper run as fixed uid:gid `10001:10001`; a one-shot root step with `CapAdd=[CHOWN]`
only, no network, read-only root, runs `chmod 0700` then `chown 10001:10001` (order fixed, FE E11-A1), or a tmpfs-backed
volume with `uid=` for small repositories (FE E11-A5). Every image's `Config.Volumes` is shadowed by `--tmpfs` or the
image is refused. Helpers: pinned reference image, no network, no grants, E5 profile.

### 9.2 Provisioning (AC-6.1, AC-6.4, AC-3.4–3.6)

1. Host scratch (controller-owned bare repo, hardened env: `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`,
   `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=/bin/false`, `HOME=/nonexistent`, `-c core.fsmonitor=false -c
   core.hooksPath=/dev/null -c protocol.file.allow=always -c transfer.fsckObjects=true`): `fetch -- file://<realpath>
   <sha>` (sha `^[0-9a-f]{40}$|^[0-9a-f]{64}$`, absolute source) → `refs/wf/base` → `bundle create`. No git command
   reads the source worktree (no dirty check, no snapshot).
2. Tree scan of the authorized commit in the scratch repo (names/modes only): forbidden secret-file patterns
   (`.env.example`-style placeholders allowed) → `workspace_secret_file`; symlink entries whose target is absolute or
   escapes → `workspace_symlink_escape`; gitlinks and `.git*` components refused; documented as not proof of absence of
   secrets.
3. Fenced creates: volumes (post-create verification), chown step (start → wait → exit 0 → remove).
4. Provisioning helper created (never started) with `in:/in` and `ws:/ws`; `HEAD …/archive?path=/in` (exact recorded
   mount point, directory, empty `linkTarget`) → `PUT` a client-built tar (`base.bundle`, `base.sha`, `declared.txt`;
   regular files, mode 0644, uid/gid 10001). Non-2xx → partial: remove helper and volumes, reprovision with fresh names.
5. Start helper: `git init --template=<empty>`, `bundle verify`, fetch `refs/wf/base:refs/heads/wf/run`, tip == sha,
   `core.hooksPath=/dev/null`, `core.fsmonitor=false`; exit 0 required; remove by id.

### 9.3 Handoff and the client tar policy (AC-6.2, AC-6.3, AC-6.5, AC-6.6)

1. Worker termination verified and the worker container **removed by id** (no delayed start can reach it); then the
   handoff helper (ws read-only, in read-only, out rw) copies objects **as bytes** (hex-name regex, 8 MiB cap), reads
   the tip as text, never runs git in the worker repository, builds `commits.bundle` (`refs/wf/tip ^BASE`),
   `uncommitted.patch` (`--no-ext-diff --no-textconv`, 4 MiB), declared reports after plain-file checks,
   `MANIFEST.sha256` (FE E11-A2).
2. `HEAD` then `GET …/archive?path=/out` from the exited helper. **Client tar policy** (both directions,
   `tarpolicy.py`): only regular files and directories; names `[A-Za-z0-9._@+=,-/]`, no absolute, empty or `..`
   components, depth ≤ 3; no symlinks, hardlinks, devices, FIFOs; no setuid/setgid/sticky; owner 10001 only; caps:
   bundle 8 MiB, patch 4 MiB, each report 1 MiB, total 16 MiB, ≤ 256 entries; streamed via `openat(O_NOFOLLOW|O_EXCL)`
   into the owner-only handoff dir; any violation or truncated stream → whole handoff `handoff_rejected` (a read-only
   GET may be retried). Never a naive extractor (FE E12 T6).
3. Quarantine: bare repo under the runs root seeded from the **source's authorized base** (never the worker volume);
   `bundle verify`, `list-heads` == `refs/wf/tip`, fetch into `refs/wf-quarantine/<run>/<attempt>/out` with
   `transfer.fsckObjects`; ancestry, commit cap, no merges, `fsck --connectivity-only`, per-path `diff-tree` (modes
   100644/100755, symlink targets, gitlinks, `.git*`, `.gitattributes`, `.gitmodules`, blob caps); any failure deletes
   the quarantine ref in the same step. Fenced host-side import (§8.2). Residual: git's pack parser runs on
   worker-derived objects as the service uid after the helper's fsck (DR2 F1).
4. Accepted refs go to a repository-scoped **quarantine registry** (append-only, fsynced, under the runs root) with
   retention independent of the attempt; attempt cleanup never touches it; it does not block `complete` (PH revision 3
   closure; supersedes ADR-ws "accepted refs as effects"). Nothing is merged, pushed or checked out by WF-008.
5. Cleanup refuses (`required_output_missing`) until required outputs are collected or explicitly declared absent with a
   reason; nothing is collected after a destructive cleanup.

## 10. Credential delivery and resolver (ADR-cred; I1, I2, I9; M7, M8)

1. **Grants** come only from the trusted caller's API/CLI (`--grant NAME=env:VAR|fd:N`); name ∈
   `LaunchSpec.required_credential_names` (`grant_not_declared`); denylist as defence in depth (`grant_reserved`:
   `PATH`, `LD_*`, `DYLD_*`, `PYTHON*`, proxy vars any case, `DOCKER_*`, `GIT_*`, `SSH_*`, `HOME`, `TMPDIR`,
   `*_BASE_URL`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `NODE_OPTIONS`, `BASH_ENV`, `ENV`, CA-bundle vars, `OTEL_*`,
   package-index URLs, `JAVA_TOOL_OPTIONS`, `PERL5OPT`, `RUBYOPT`, `ANTHROPIC_CUSTOM_HEADERS`, `ZDOTDIR`).
2. **Resolver** (`env` from the caller-supplied mapping, never `os.environ`; `fd` bounded, deadline, refuses a TTY);
   all-or-nothing; errors `credential_unavailable|timeout|locked| source_unsupported` naming grant and source, never the
   value; no fallback to another source, the host environment, interaction, a weaker backend or policy. Keychain/command
   sources: `credential_source_unsupported`. `credential_locked` is reachable only via injected resolvers.
3. **Bootstrap** `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py` from the image: bounded stdin read with
   deadline, name regex, denylist, closes stdin, env = AC-3.1 allowlist (run-owned tmpfs `HOME`, `CLAUDE_CONFIG_DIR`,
   `CODEX_HOME`, 0700) + grants, `exec`; `RLIMIT_CORE=0`; delivery only inside the §8.3 hold. Host backend: explicit env
   construction only (trusted-dev).
4. **Autonomous capability gate (M7, code-level):** on an autonomous node a grant is accepted only if all hold: (a) an
   authorization verifier is registered (`authz.register`, once per process, in-process, by WF-009/WF-010) and approves
   this grant for this run/attempt; (b) deployment prerequisites verified now (closure, identity, runtime continuity,
   self-test); (c) the run's policy is `none` or `run-local` and its enforcement self-test passed. A registered verifier
   is necessary, not sufficient. `unrestricted` is refused regardless of authorization. There is **no bypass** (no flag,
   env var or config key); synthetic-credential integration tests register a test verifier through the same API inside
   the test process (scoped: synthetic values only). Trusted-development nodes keep today's behaviour (caller
   authorization record, recorded).
5. **Contracts and limitations (M8):** WF-008 records, per delivered grant, a `credential_exposures` row (before
   delivery; names, source kind, the caller-declared lifetime class `static|expiring`, declared revocation path, scope
   note) and the `grants_written` journal line. Container termination does **not** revoke a credential or reverse any
   external operation the worker performed; WF-008 performs no renewal or revocation (WF-008B/WF-009, governance
   WF-010). Short-lived, scoped credentials are recommended where the provider supports them. Self-refreshing file
   credentials are refused (AC-12.4). Exposure records and ordinary WF-007 effects are never resolved, erased or
   reassigned by cancellation, cleanup, retirement or reassignment; exposure records are non-blocking (they describe
   delivery, not an uncertain outcome); unresolved ordinary effects keep blocking `claim` exactly as in WF-007.
6. **Supported harness credentials** (AR; AC-12.4): Claude Code `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
   `CLAUDE_CODE_OAUTH_TOKEN` (one-year, expiry = explicit failure); Codex `CODEX_API_KEY`. `apiKeyHelper` not permitted.
7. **I9:** every resolution and every Docker/git/limactl call has a bounded timeout, stdin `/dev/null` (except the
   bootstrap pipe), no TTY; no plaintext credential is persisted by WellForge.

## 11. Network policies (FE E4, E9, E10, E11-B2; AC-4.x)

| Policy | Mechanism | Evidence | Status |
|---|---|---|---|
| `none` | `NetworkMode=none`; reachability tests with positive controls | E4, E9-4, E11-B2 | enforced |
| `run-local` | pod: sandbox (`none`, E5 profile, `--init`, pids 16, never restarted) + services and worker join `container:<recorded sandbox id>`; loopback only; daemon refuses `-p/-P/--expose/--dns/--add-host`; joiner target must equal the recorded sandbox id; sandbox not running → run failed (cancel + cleanup) | E10 (Desktop, dind), E11-A3, E11-B2 (Lima rootless/rootful) | enforced if the start-up pod self-test passes, else refused |
| `unrestricted` | run-owned bridge (never the default bridge); trusted-dev only; explicit authorization; preflight probes of gateway `:2375/:2376`, daemon TCP listeners, `host.docker.internal`, `host.lima.internal`, `192.168.5.2` (Lima host = Mac loopback), `169.254.169.254`, `fd00:ec2::254` — any answer refuses (`unrestricted_unsafe_host`); absence is never isolation (non-exhaustive denylist) | E9-4, E10 controls, E11-B2 item 3, DR2 F2 | reduced; refused on autonomous nodes (M7) |
| `allowlist` | — | — | refused (WF-008C) |

`--internal` networks are never used (E9-4: gateway reaches daemon-host listeners). Every container asserts empty
`PortBindings` (E11-B2: rootless Lima forwards published ports to macOS loopback). Services (AC-4.7, PH R5):
caller-selected digest-pinned catalogue, image's non-root user (PostgreSQL `--user 70:70`, no caps), loopback in the
pod, anonymous volumes recorded and removed with `v=1`; `trust` auth only for disposable synthetic data — the worker is
a DB superuser with code execution in the service (E11-A3), so services hold no secrets/grants and are never shared.

## 12. Acceptance criteria (complete, exact)

Deliverable `8` = WF-008; `8B`, `8C`, `9`, `10` = gate owned elsewhere (WF-008 verifies its part). Verification: `U`
unit/integration (no Docker), `F` fake-daemon adversarial suite, `D` real Docker Linux CI (rootless + rootful), `L`
macOS Lima checklist, `Doc` document review. "(rev)" = amended text approved in plan-history (revision 2/3), adapted to
M1–M9; no invariant is weakened.

| AC | Text | Del. | Verification |
|---|---|---|---|
| 1.1 | Exactly two backends `host`, `container`; each declares enforced properties as data (§3); `host` declares none. | 8 | U (matrix data), Doc |
| 1.2 (rev) | An isolated request selects `container` only on an autonomous node with closure verified, an explicit validated endpoint with recorded daemon ID and continuity, and every capability; otherwise a distinct error and nothing launched; never a fallback to `host`. | 8 | U, F (zero mutating requests on refusal), D |
| 1.3 (rev) | `host` requires `trusted_host=True`, exists only on trusted-development nodes, is labelled in every record, applies explicit env construction only, and is refused on autonomous nodes. | 8 | U |
| 1.4 | Library and CLI expose the same operations; WF-009 needs no CLI. | 8 | U (parity) |
| 2.1 | Each resource kind has a declared scope and unique identity; the repository store holds only run-bound records; daemon objects are reserved by unique-name create; runtime objects live in the node ledger. | 8 | U, Doc (ADR-cb table) |
| 2.2 | Acquisition is the native reservation (2xx create + post-create check), never a preflight. | 8 | F, D |
| 2.3 | No host port is published; `PortBindings` asserted empty for every container. | 8 | D, L |
| 2.4 (rev) | The host backend manages no project databases or ports and makes no I4 claim for them (documented). | 8 | Doc |
| 2.5 | One active attempt per workspace; one controller per attempt (`ctl.lock`); per-attempt temp/socket dirs. | 8 | U |
| 2.6 (rev) | Every managed resource is a resource obligation opened before its first `may_execute` and made terminal only by a registered-inspector observation; never an ordinary effect. | 8 | U, F |
| 2.7 (rev) | An expired lease never permits reassignment until the attempt is sealed and no blocking obligation remains; enforced by DB triggers (13.3). | 8 | U, F |
| 2.8 (rev) | Daemon objects carry ≥128-bit nonce names, one create request per name, post-create verification of labels/`CreatedAt`/config; a pre-existing object is `ownership_mismatch`. | 8 | F, D |
| 3.1 | Worker env = allowlist (`PATH` from trusted locations, `LANG`, `TZ`, run-owned `HOME`, run temp) + grants; nothing else. | 8 | D (inside) |
| 3.2 | Grants only from the trusted caller's API/CLI, declared names only, one source each; reserved names refused. | 8 | U |
| 3.3 | No SSH agent, credential helper, git credential config, MCP/cloud config, secret-manager session or host `HOME` content reaches the worker. | 8 | D, L |
| 3.4 | `.worktreeinclude` secrets are never copied (provisioning from a commit only). | 8 | U |
| 3.5 | Secret-bearing file names in the authorized commit are refused, placeholders allowed; docs: filename checks are not proof. | 8 | U, Doc |
| 3.6 | Escaping symlinks refused in preparation and handoff. | 8 | U, D |
| 3.7 | Credential values never appear in argv, logs, traces, the store, exports, container config, daemon metadata, files or diagnostics; stdin bootstrap delivery. | 8 | D (grep inspect, fs, store, journal, outputs) |
| 3.8 | Limits documented (administrators read anything; granted = exfiltratable; same-user host processes read a host worker's env). | 8 | Doc |
| 3.9 (rev) | Bootstrap + env-only auth verified with a stand-in harness; real unattended Claude Code/Codex auth in a project image verified before WF-009 rollout. | 8 / 8B | D; 8B gate |
| 4.1 | Policies `none`, `run-local`, `allowlist`, `unrestricted` represented and recorded per run. | 8 | U |
| 4.2 (rev) | `none` and `run-local` verified by effective reachability with positive controls; interface listing is supporting only. | 8 | D, L |
| 4.3 (rev) | `run-local` = pod namespace, refused if the self-test fails; never replaced by `unrestricted`. | 8 | D, L, F |
| 4.4 | `allowlist` refused. | 8 / 8C | U |
| 4.5 (rev) | `unrestricted` only on trusted-development nodes, with explicit authorization, preflight refusal on any positive probe, absence never isolation; refused on autonomous nodes regardless of authorization until WF-008C. | 8 / 8C | U, D |
| 4.6 | `host` accepts only `unrestricted` (authorized). | 8 | U |
| 4.7 | No run's services reachable from another run's worker; ADR states where not enforced. | 8 | D, Doc |
| 4.8 | Docs cover cloud-connected harnesses and dependency installation. | 8 | Doc |
| 5.1 | Non-root, unprivileged, `no-new-privileges`, caps empty, no host namespaces, CPU/memory/PID limits, explicit mounts only. | 8 | D, L |
| 5.2 | No Docker socket/API, host `HOME`, git common dir or WF-007 store reachable inside. | 8 | D, L |
| 5.3 (rev) | Image identity = recorded `Id` + build provenance; pulled images also need the pinned digest in `RepoDigests`; container `.Image` == recorded `Id`; `Config.Volumes` shadowed or refused; `Config.Env` checked; no credentials in the image. | 8 | D |
| 5.4 (rev) | Daemon trust = explicit endpoint + closure-checked chain + daemon ID/sentinel continuity; no contexts, `DOCKER_*` or CLI. | 8 | U, F |
| 5.5 | No Docker option from worker/task/agent content. | 8 | U |
| 5.6 | Behavioural checks from inside + inspect assertions + cgroup files. | 8 | D, L |
| 5.7 | Project-image contract documented. | 8 | Doc |
| 5.8 (rev) | Lima runtimes have no host mounts and forward only the socket (static config read + self-test). | 8 | L |
| 6.1 (rev) | Workspace = run-owned volume provisioned by a trusted helper; no common dir, no bind mount. | 8 | D |
| 6.2 | Handoff contract: bundle + patch + reports, provenance/path/symlink/git-metadata validation, quarantine, nothing after destructive cleanup. | 8 | D, U |
| 6.3 (rev) | Required outputs produced without git reading worker configuration and collected before cleanup; otherwise cleanup refuses. | 8 | D |
| 6.4 (rev) | Provisioning from an authorized committed revision only; uncommitted source content excluded; no dirty check or snapshot. | 8 | U |
| 6.5 | No worker hooks/scripts/filters/config executed; no merge or push. | 8 | D (canaries) |
| 6.6 (new) | Archive transfers use the exact recorded mount point after a `HEAD` with empty `linkTarget`, the client tar policy both ways, caps; a failed PUT discards the volume. | 8 | F, D |
| 7.1 (rev) | Cancellation states recorded through the fenced journal and obligations; after lease expiry only `reconcile_attempt`/recovery acts. | 8 | U, F |
| 7.2 (rev) | Host workers in their own session/group; (pid, start time) pairs + canary; macOS unverified remainder blocks cleanup and reassignment. | 8 | U |
| 7.3 | Cleanup acts only on recorded ids with continuity; foreign/look-alike objects untouched and reported. | 8 | F, D |
| 7.4 | Cleanup idempotent, complete for any count, never on a truncated list; per-resource outcomes. | 8 | F, D |
| 7.5 | Crashes during acquisition and cleanup converge (deterministic injection). | 8 | U, F |
| 7.6 (rev) | No restart policy; no container started in an epoch other than its creation epoch; unavailable/changed daemon → `unknown`, never verified termination. | 8 | F, D |
| 8.1 | Owner-only run dirs; descriptor-based ownership/symlink checks; platform limits documented. | 8 | U |
| 8.2 | WF-007's deferred hardening addressed for WF-008 paths only. | 8 | Doc |
| 9.1 | Per-property control analysis (launch, env, fs, network, cancel); `LaunchSpec`/`ExecutionBackend` beside unchanged WF-005. | 8 | Doc (ADR-eb) |
| 9.2 | WF-009 contracts documented; no scheduler built. | 8 | Doc |
| 9.3 (rev) | Adapter-never-launches test is a tripwire (detection); prevention rests on backend-owned launch. | 8 | U |
| 10.1–10.12, 10.14 | 10.1 cross-run fs/credential/process/service access fails; 10.2 no read/modify of the WF-007 store or original common dir; 10.3 no Docker socket/API or host metadata inside; 10.4 forced collisions (one repo, two repos) refused; 10.5 missing Docker and every unsupported policy refused distinctly, nothing launched, never reported as verification; 10.6 network verified by connection attempts; 10.7 termination uncertainty and surviving children block release; 10.8 crash convergence without leaks or foreign deletion; 10.9 foreign/look-alike objects untouched; 10.10 required artifacts collected first, else refusal; 10.11 completeness for 0/1/20/21/100+; 10.12 symlink/ownership violations refused; 10.14 explicit tests for unsupported capabilities, ambiguous ownership, interrupted provisioning, handoff failures, cancellation uncertainty. | 8 | F, D, L |
| 10.13 (rev) | Real-Docker suite mandatory in Linux CI (rootless and rootful), fails (never skips) without Docker; macOS Lima checklist per release; provenance recorded; bytecode writing on. | 8 | D, L |
| 11.1–11.3 | 11.1 skill/docs distinguish interactive worktrees (unchanged) from unattended isolation; 11.2 guarantees, limits and unsupported capabilities in ADRs, AGENTS, FEATURES, README, PLAN, site, PLUGIN-MIGRATIONS; 11.3 library + CLI shipped, Codex regenerated, Groma mapped, production rigor. | 8 | Doc, CI |
| 11.4 (rev) | Disk: hard limits (read-only root, tmpfs sizes, tmpfs volumes, log driver `none`) distinguished from monitoring (disk volumes); no prevention claimed where only monitoring exists. | 8 | D, Doc |
| 12.1 | Whole path runs with no TTY, stdin `/dev/null`, no GUI on Linux CI; every external call bounded. | 8 | U, D |
| 12.2 | Non-interactive resolver semantics and distinct errors; no fallback. | 8 | U |
| 12.3 (rev) | Unavailable, locked, expired, interactive-only and hanging sources tested via injected resolvers; no fallback, no launch, no value in output. | 8 | U |
| 12.4 | Supported harness credentials; self-refreshing file credentials refused. | 8 | U, Doc |
| 12.5 (rev) | Isolated backend never depends on Docker Desktop before login; unreachable daemon fails closed; `doctor` reports; boot-started runtime provisioned by WF-008B. | 8 / 8B | U, L |
| 12.6 | Service execution, restart recovery, remote approval gates recorded for WF-009. | 9 | Doc |
| 13.1 (new) | WF-007 schema v2: forward-only transactional migration adding §7.1 tables, events, replay handlers, triggers; schema compatibility revalidated inside every write transaction. | 8 | U |
| 13.2 (new) | The §7.2 transition table is enforced by the API and by triggers (graph, immutables, revision, `released` needs an object id, `never_created` never after held, `retired` needs a retirement row, no deletes). | 8 | U (every pair, direct SQL) |
| 13.3 (new) | Gates G1–G5 hold for every writer and alternative transition (claim, attempt insert, complete, administrative end, lease release, recover→ready, resolve(ready), close_run, resolve(run, closed), row deletes). | 8 | U (API, direct SQL, v1 client) |
| 13.4 (new) | Obligation states change only through a registered inspector's observation, inspected outside write transactions and revalidated at commit (identity, binding, revision, lease or seal); stale → `observation_stale`, no change; no caller-supplied outcome API exists. | 8 | U, F |
| 13.5 (new) | Recovery discovers obligations in every run/task state incl. `needs_human`, non-open and closed runs; reconciles only when authorized; never reopens a run or changes a historical outcome; `inspect_attempt`/`doctor` never mutate. | 8 | U, F |
| 13.6 (new) | Migration verified with the released v1 client (`plugin-v2.80.0`) per §13. | 8 | U |
| 13.7 (new) | Historical runs and ordinary-effect semantics unchanged: the full WF-007 suite passes on v2 unmodified. | 8 | U |
| 14.1 (new) | Per-attempt lock/seal/journal; `may_execute` before the first request byte; outcomes never read as proof of the far side. | 8 | F |
| 14.2 (new) | Lock identity checks; registration immediately after acquisition; unidentified owner → explicit uncertainty, never replacement, termination or reassignment. | 8 | U |
| 14.3 (new) | Role model: a verifier terminates only a verified controller of the same attempt; never a verifier, scheduler or unrelated process; PID/pgid reuse defended. | 8 | U |
| 14.4 (new) | Bounded holds; deadlines on a sleep-inclusive clock; timeout ordering validated; no elapsed time concludes a Docker mutation. | 8 | U (injected clocks) |
| 14.5 (new) | Settlement per §8.6: tombstones for containers/networks, removal by id for container-scoped ops, volumes never `never_created` from absence, quarantine, tombstones retained until a barrier (§8.7). | 8 | F, D, L |
| 14.6 (new) | Credentials only inside the bootstrap hold; output streaming outside the lock; no credential byte after release or after a seal. | 8 | F |
| 14.7 (new) | Uncertainty is scoped: an `unknown` blocks only its task/run; `quarantined` and tombstones block nothing. | 8 | U |
| 15.1 (new) | Node identity layers recorded and checked; mismatch refused; reprovisioning never transfers ownership; clone limits documented. | 8 | U |
| 15.2 (new) | Continuity = daemon ID + endpoint + sentinel + canary epoch; replacement/loss → `unknown`. | 8 | F, D, L |
| 15.3 (new) | Runtime retirement per §7.7: administrative authorization, evidence class, durable audit; never authorizes a new attempt, resolves effects or erases exposures; non-interactive remote command. | 8 | U, F |
| 16.1 (new) | `doctor` closure checks §5.3 with static library inspection; planted writable components are detected and refuse autonomous runs naming the path. | 8 / 8B | U (planted fixtures), L |
| 16.2 (new) | Autonomous capability gate in code (§3, §10.4); no production bypass; scoped synthetic-credential tests. | 8 / 9 / 10 | U, D |
| 16.3 (new) | Trusted invocation boundary: euid ≠ 0, autonomous euid == service uid, no listening interface. | 8 | U |
| 17.1 (new) | Credential exposure records written before delivery, append-only, discoverable, never discharged by cancellation, retirement or reassignment; no revocation claimed (contracts documented). | 8 / 9 / 10 | U, Doc |

## 13. WF-007 migration and compatibility (M1)

- **Migration:** `MIGRATIONS = [(1, …), (2, V2)]`, `SCHEMA_VERSION = 2`; one `BEGIN IMMEDIATE`; DDL + triggers +
  `user_version = 2` + `meta.schema_contract` hash; `mid_migration` crash hook rolls back entirely. A v2 client refuses
  a v3 store (`schema_unsupported`).
- **Released v1 client tests** (the `forgerun` tree of `plugin-v2.80.0` checked out into a temp dir, run as a subprocess
  with `python3 -I`):
  1. v1 opens a v1 store and keeps its connection (and its cached prepared statements) open; v2 migrates; v1 then
     attempts claim, complete, `resolve(ready)`, administrative end, `close_run`, `resolve(run, closed)`, `recover` on
     tasks with blocking obligations → each fails closed (any error, zero state change verified by v2 replay), because
     SQLite re-prepares and applies the triggers;
  2. v1 and v2 concurrent transactions around the migration (barriers, no sleeps): the migration waits on the write
     lock; v1 read snapshots stay consistent;
  3. interrupted migration (crash injection) → store still v1 and fully usable by v1;
  4. v1 reopening a v2 store → `schema_unsupported`;
  5. v1 operations that do not touch obligations (ordinary effects, facts, renew) still succeed on a v2 store with no
     obligations (compatibility).
- **Direct SQL** (a raw `sqlite3` connection, `foreign_keys` off) attempting every gate and graph violation of §7.3 →
  aborted.
- **Historical runs and ordinary effects:** imported historical runs (read-only triggers) and every existing WF-007 test
  pass unchanged on v2; replay rebuilds v2 stores including obligations.
- **Legacy:** v1 stores have no obligations; `doctor --obligations` works on any store.
- **Operational rule:** every node upgrades its plugin before a v2 store is written; nodes share no store (§8.9).

## 14. Test strategy

Suites: **U** `forgeworker-*.test.py` + extended WF-007 suites (no Docker); **F** adversarial suite against a **stdlib
fake Docker Engine API server on a Unix socket** with scripted behaviours (execute-then-withhold response, late
response, reset mid-response, execute twice, stall body, 404/409 injection, daemon restart with configurable exit codes,
epoch change, ID/sentinel change), barriers instead of sleeps, injectable clocks; **D** real Docker in Linux CI, two
mandatory jobs (rootless dockerd as an unprivileged user; rootful), failing if Docker is missing; **L** macOS Lima
rootless checklist (Apple Silicon, `--mount-none`) per release; provenance recorded (OS, kernel, Docker/API version,
rootless, storage driver, image Id/digests, Python, SQLite, `PYTHONDONTWRITEBYTECODE` off).

| Invariant | Positive | Negative | Adversarial (deterministic) |
|---|---|---|---|
| I1 | granted name visible in child | ungranted synthetic host vars, HOME, SSH agent, helpers, `~/.docker` absent | grant of reserved/undeclared names; grant from task content; autonomous grant without verifier / with verifier but `unrestricted` |
| I2 | — | synthetic value absent from argv, inspect, fs, logs, store, journal, exports, errors | resolver failure/timeout/crash mid-delivery; seal during bootstrap; second bootstrap attempt |
| I3 | worker uses its volume | other runs, common dir, store, host HOME unreachable | `/proc`, mounts, socket, `host.docker.internal`, planted symlinks; Lima home bind attempt (L) |
| I4 | concurrent runs isolated | forced name collision, squatted volume → `ownership_mismatch` | two repositories on one daemon; look-alike labels |
| I5 | supported cells launch | every U cell of §3 refused with zero mutating requests (F) | `DOCKER_HOST` env, image swap, planted closure components (U fixtures: writable dir in a library search path, symlinked binary into writable tree, `.pth`, `DYLD_*`) |
| I6 | verified termination releases | unverified termination, macOS host remainder block release | killed client, daemon timeout, `setsid` escapes, delayed start after removal → 404 |
| I7 | cleanup 0/1/20/21/100+ | foreign objects untouched; refuses before outputs | crash mid-cleanup; oversize list → not authoritative |
| I8 | — | every uncertain path reports `unknown`/`termination_unverified`/`cleanup_incomplete` | — |
| I9 | no-TTY runs | missing/locked/hanging sources | resolver never returns → `credential_timeout` |
| I10 | normal fenced path | ops after seal refused before any byte | stale controller: delayed create/start/credential write after seal; withheld/late/reset/duplicate responses keep `unknown` until settlement; daemon replacement (ID, sentinel, endpoint) → `unknown`; epoch change → no start |

**Decision suites (all deterministic):**

| Suite | Level | Cases |
|---|---|---|
| Tombstone races | F, D, L | withheld create + tombstone 201/409; concurrent original vs tombstone; stalled body completed after tombstone → 409; image missing → `tombstone_not_established`; earlier-tombstone 409 disambiguation; delayed ops on a removed id → 404 |
| Volumes | F, D | unknown create + absent → `quarantined`; late appearance → removed → `released`; never `never_created` without a barrier |
| Barriers | F; D (dind SIGKILL vs graceful); L (VM stop) | soft epoch never a barrier; hard epoch + dead controller → tombstone release; SIGSTOPped controller → retained |
| Sleep/wake, clocks | U | injected sleep-inclusive jumps across T_v/D_v → verifier stops before sealing/mutating; wall-clock steps change liveness only |
| Lock registration gap | U | holder stopped between flock and registration → `lock_owner_unidentified`, never terminated; SIGKILL in the gap → lock free |
| Process identity reuse | U | recorded pid reused by an unrelated process (injected `procid`) → never signalled; verifier/scheduler never signalled; macOS and pidfd paths |
| Interruption | U, F | crash after `may_execute`, after seal file before `attempt_seals`, mid-settlement → next verifier converges |
| Lock-file replacement | U | unlink/replace `ops.lock` or its directory while held → refusal |
| Human bypass | U | `resolve(ready)`, admin end, `close_run`, `resolve(run, closed)`, direct SQL, v1 client → refused; no API accepts an outcome |
| Inspector protocol | U | stale revision, wrong node/daemon, controller authority on a sealed attempt, foreign seal id, unregistered or re-registered inspector |
| Non-open runs | U, F | obligations in `needs_human`, `recovery_required`, `closed` runs reconciled without reopening; DR3 F4 `plan_corrupted` counterexample |
| Retirement | U, F | each insufficient evidence refused; each class audited; claim/ready still refused; exposures and effects untouched |
| Node identity | U (injected layers) | copied `node.json` (new inode), other host UUID, other OS install → refused; reprovision leaves old attempts bound |
| Archive escapes | F, D, L | `path` through a symlink refused at HEAD; hostile tar entries both ways (links, devices, setuid, `..`, absolute, oversize, entry flood); partial PUT → new volume |
| Closure | U fixtures, L | planted writable component per §5.3 item; static parser on real Mach-O/ELF fixtures; exec spy proves nothing is executed |
| v1 client | U | §13 list |

## 15. Risks, residual limitations, capabilities that stay unavailable

**Residual limitations (stated in ADRs and docs, never claimed away):** (1) a compromised control-plane identity can
forge everything; triggers do not stop unrestricted DB access (M1, M2); (2) static closure inspection is not complete
proof — no dlopen tracing, no code-signature check (M6); (3) faithful block-level clones of a Linux node/VM or daemon
data root, and store rollbacks, are undetected; macOS hardware binding detects clones onto other Macs only (M4); (4) a
frozen controller keeps tombstones/quarantine indefinitely; bytes in an untracked fd or a snapshot-restored host can
arrive after a barrier (§8.7); (5) barriers depend on the runtime's hard-stop exit mapping (FE E12 T5, Docker 29.10.1
only); (6) macOS pid-reuse race between verification and `kill`; (7) a delayed volume create can leave an empty,
unusable orphan with our nonce name (FE E12 T2); (8) WF-008 revokes no credential; external operations outlive
containers (M8); (9) host git pack parsing of worker-derived objects after helper fsck (DR2 F1); pod members share
loopback; services are worker-controlled (E11-A3); (10) volumes and daemon storage are monitored, not capped (E11-A5);
(11) Podman, userns-remap, gVisor, Docker < 29 untested; (12) macOS boot-before-login, service identity under
Virtualization.framework, FileVault: UNVERIFIED until WF-008B (§DP); (13) §8.9 UNVERIFIED identity sources: an
unavailable layer reports `unverifiable` and the autonomous gate fails closed.

**Risks to this plan (early checks):** trigger performance on large stores (T2 benchmark on 100k rows);
`CLOCK_MONOTONIC_RAW` sleep semantics on macOS (T3 first); hard-stop exit mapping on Lima rootless (T10 L-check before
relying on barriers); Lima `share/lima` closure on a service-owned install (8B, reported by `doctor`).

**Unavailable capabilities and enablement conditions:**

| Capability | Unavailable until |
|---|---|
| `unrestricted` on autonomous nodes; cloud-connected autonomous workers | WF-008C enforced egress verified + production gate (§1) |
| `allowlist` | WF-008C |
| grants on autonomous nodes | WF-009/WF-010 register an authorization verifier + §1 gate |
| keychain / command credential sources; self-refreshing file credentials | a trusted resolver owning refresh (WF-008B/009) |
| autonomous profile declared production-ready on macOS | WF-008B provisioning + WF-009 service install, boot recovery, real-harness verification |
| barrier-based tombstone/quarantine retirement on a runtime | its hard-stop exit mapping verified (CI / Lima checklist) |
| cross-node migration of attempts | WF-016 |
| amd64-only images on Apple Silicon | Rosetta path verified (not planned) |

## 16. Implementation order (outline for `/wellforge:tasks`)

T1 errors, `clock.py` (sleep-inclusive), `fs.py`, `procid.py` → T2 WF-007 v2: migration, triggers, per-transaction
revalidation, obligations API + inspector registry + commit protocol, gates, reasons, replay, recovery obligation phase;
released-v1-client and direct-SQL suites → T3 `node.py` identity layers + `closure.py` static parser + `doctor` (planted
fixtures; verify §8.9 UNVERIFIED sources and macOS clock first) → T4 `dockerapi.py` + fake Engine API server → T5
`fence.py` (locks, registration, seal, journal, roles) → T6 `runtime.py` (registration, sentinel, canary epochs,
continuity, retirement) → T7 `quiesce.py` + `inspector.py` + `reconcile.py` → T8 `policy.py` + `authz.py` gate → T9
`credentials.py` + bootstrap + image (Dockerfile, provenance, build/verify) → T10 `workspace.py`, `tarpolicy.py`,
helpers → T11 `handoff.py` + quarantine registry → T12 backends (base, host, container: profile, pod, services) → T13
cancel, cleanup, `run.py`, CLI → T14 Linux CI jobs (rootless, rootful) + Lima checklist → T15 ADR rewrites (7 +
candidates below), docs (AGENTS, FEATURES, README, PLAN, site, PLUGIN-MIGRATIONS, worktree-isolation skill) → T16
distribution (Codex generator), Groma `worker-isolation` container → T17 closing (QE, owasp-reviewer, provenance).

## 17. Security

**Security-sensitive: YES** — the feature is a security boundary (credentials, isolation, external calls to the Docker
daemon, artifact ingestion, a DB-contract change). The orchestrator schedules an `owasp-reviewer` pass in parallel with
QE, escalated to the frontier tier. Surfaces: `dockerapi.py` (request construction, response parsing), `tarpolicy.py` +
`handoff.py` (untrusted tar and git data), `credentials.py` + `bootstrap.py` (delivery, redaction, errors), `closure.py`
(path and loader resolution), `fence.py`/`procid.py` (signals, lock identity), WF-007 v2 triggers and the inspector
commit protocol, `authz.py` gate, CLI argument handling.

## 18. ADR candidates

Rewrite the bodies of all seven existing ADRs to this plan (ADR-ob: `quarantined`/`retired`, triggers, inspector;
ADR-fence: registration gap, roles, clocks, tombstones, canary epochs instead of `boot_id`, no `T_settle`; ADR-cb:
archive/network endpoints, autonomous refusal of `unrestricted`; ADR-ws: archive transfer, tar policy, quarantine
registry; ADR-cred: gate, exposures; ADR-dep: identity layers, standalone Python; ADR-eb: citations only). New ADRs
(`adr-writer`, one each):

| Path | Decision | Rejected alternative |
|---|---|---|
| `docs/adr/20261207-obligation-gates-in-sqlite.md` | gates + lifecycle as triggers, per-transaction schema check | API-only gates (bypassed by a pre-migration v1 client, DR3 F4 PROVEN) |
| `docs/adr/20261207-inspector-callback-verification.md` | registered in-process inspector, commit revalidation | caller-supplied outcomes (forgeable data, DR3 F4) |
| `docs/adr/20261207-tombstone-quiescence-and-barriers.md` | tombstones, removal by id, quarantine, barrier = dead controller + hard epoch | elapsed-time settle window `T_settle` (false `never_created` after sleep, DR3 F3) |
| `docs/adr/20261207-runtime-retirement.md` | `retired` with evidence classes and audit | human/time-based release; unavailability read as decommissioning |
| `docs/adr/20261207-node-identity-layers.md` | layered binding, reprovision never transfers | machine-id-only identity (copyable); central identity service/TPM (scope freeze) |
| `docs/adr/20261207-autonomous-capability-gate.md` | profile from node config; verifier necessary not sufficient; `unrestricted` refused | caller authorization flag as sufficient (S-D4; DR3 F2) |
| `docs/adr/20261207-protected-standalone-python.md` | standalone interpreter + static closure inspection | Homebrew Python in an operator-writable prefix (DR3 F1 PROVEN); running `otool`/`ldd` on unverified binaries |

Glossary candidates (no `.claude/context/glossary.md` exists): resource obligation, blocking obligation, seal,
`may_execute`, tombstone, barrier, daemon epoch, quarantine (resource), runtime retirement, node binding, control-plane
identity, autonomous/trusted-development node.
