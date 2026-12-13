---
spec: 20261207
status: approved
approved: 2026-12-07
approved_by: maintainer
---

# Plan: Workspace and Worker Isolation (WF-008) — consolidated, normative

Single normative plan. Non-normative background: `plan-history.md`; reviews DR1–DR4 (`design-review*.md`,
`design-rereview.md`; DR4's six local amendments applied); evidence `feasibility.md` (FE, E1–E12), `auth-research.md`
(AR). Baseline: `main` at plugin 2.80.0 (`plugin-v2.80.0`, the only released WF-007 v1 client).

**Citation keys.** spec §TM (Threat model), §DP (Deployment profiles and platforms), §GM (Guarantee matrix), §I1–I10,
§S-D1–S-D7 and §S-D9 (spec "Decomposition and amendments after the second review", which has no D8), §S-D-gate (its
"Release gate"), §ACam ("Acceptance-criteria amendments"), §NG ("Non-goals"). **M1–M9** = spec "Decisions after the
third review" (M1 SQLite enforcement, M2 TCB/inspector, M3 runtime retirement, M4 node identity, M5 process model and
quiescence, M6 closure, M7 autonomous capability gate, M8 credentials, M9 non-open runs; the "M scope freeze" is
recorded there). ADRs `docs/adr/20261207-…`: ADR-ws (`private-checkout-workspace`), ADR-cred
(`credential-delivery-and-resolver`), ADR-cb (`container-backend-profile`), ADR-eb (`execution-backend-abstraction`),
ADR-fence (`external-operation-fencing`), ADR-ob (`managed-resource-obligations`), ADR-dep (`reference-deployment`).
WF7 = `wellforge-plugin/scripts/forgerun/`. **must/never** are requirements; **UNVERIFIED** marks a claim no experiment
has established (it becomes a test, never an assumption).

**Terms.** `node_boot_session`: the node's OS boot instance (Linux `boot_id`, macOS boot session UUID), changed only by a
reboot. `daemon_epoch`: the container id of the runtime's running epoch canary (§8.9), changed when the daemon process or
its VM stops. `creation_daemon_epoch`: the `daemon_epoch` recorded with a container at its create. Runs: **waiting** =
`recovery_required | needs_human`; **historical** = imported read-only runs only (`historical_readonly`); all others are
**native** (`open`, waiting, `closed`).

---

## 1. Scope and deliverable boundaries

**WF-008 delivers** (S-D1–S-D7, S-D9, M1–M9): the `forgeworker` library + thin `forge-worker.py` CLI; the `host`
backend (trusted development only) and the `container` backend over a stdlib Docker Engine API client; the run-owned
volume workspace with trusted provisioning/handoff helpers and the source-seeded quarantine; credential grants, the
`env`/`fd` resolver and the stdin bootstrap; the `none` and `run-local` (pod) network policies and the refusal paths;
the per-attempt fence (lock, seal, `may_execute` journal), tombstone quiescence, barriers and quarantine; node and
runtime identity, runtime retirement; the WF-007 contract amendment v1→v2 (obligations, triggers, inspector protocol,
recovery integration); the first-stage and `doctor` closure checks and capability checks; the autonomous capability
gate in code; the reference worker image definition (Dockerfile, bootstrap, helper scripts) and image **verification**
(§6.1); Linux CI (rootless + rootful) and the macOS Lima verification checklist; ADR rewrites and docs.

**Not WF-008** (M scope freeze; §NG): no distributed coordination, custom hypervisor or runtime, general Docker SDK,
centralized attestation/TPM, secret-management platform, controlled egress, or image build/pull.

| Feature | Owns | Consumes from WF-008 |
|---|---|---|
| WF-008B Autonomous Deployment | service identity; protected install incl. standalone Python and the service definition (M6, §5.3); Lima/rootless runtime install + boot autostart; node provisioning (`node.json`, DMI copy on Linux); worker-image build/pull + provenance record (any tool, administrator, §6.1); non-interactive machine credentials; boot recovery; real unattended harness auth (AC-3.9 gate) | `doctor` checks, node/runtime registration commands, `image verify`, error codes |
| WF-008C Controlled Egress | an enforced outbound policy (new policy value), IPv4/IPv6/DNS, metadata/host/daemon/cross-run denial, verified non-bypassable; the gate extension allowing grants under it (§10.4) | policy registry, capability gate (M7) |
| WF-009 | scheduler; operator→service request channel (authn, caller authz, transport); automatic `reconcile_attempt`; credential renewal/revocation orchestration (M8); service installation; consuming accepted refs with the hardened git environment (§9.3) | library API, obligations API, authorization-verifier registry |
| WF-010 | policy/approval enforcement; credential governance (M8) | authorization-verifier registry, exposure records |
| WF-016 | cross-node migration, fleet coordination (M4: never done by WF-008) | node bindings |

**Production enablement gates** (§S-D-gate; §DP). A capability is enabled in code only when its gate is met; until
then it is refused (§3):

| Profile | Gate (all required) |
|---|---|
| Autonomous isolated, offline (no grants; `none`/`run-local`) | WF-008 ACs pass (Linux CI rootless+rootful, macOS Lima checklist); node provisioned by WF-008B; first-stage and `doctor` closure checks pass on the node |
| Autonomous isolated with grants | the above + (a) a registered authorization verifier (WF-009/WF-010) approving each grant, (b) prerequisites verified at negotiation, (c) the run's policy is `none` or `run-local` with its enforcement self-test passed (M7, §10.4) |
| Autonomous cloud-connected (harness needing model-API egress and its API credential) | **unavailable in WF-008**: grants are allowed only under `none`/`run-local`, which give no model egress, and `unrestricted` never qualifies (M7, §DP "Controlled egress"); refused with `network_policy_unsupported` (`allowlist`) or `capability_unavailable` (`unrestricted`, autonomous gate). Enabled only when WF-008C adds an enforced controlled-egress policy value, verified, under which the gate allows grants |
| macOS autonomous declared production-ready | the above + WF-009 service installation, unattended boot recovery, real-harness verification (§DP) |

## 2. Threat model (single, normative)

**Assets** (§TM): granted credentials; the operator's/host's credentials and configuration; the original repository and
its git metadata; the WF-007 store; the node and runtime state (node identity files, runs root, ops journals,
quarantine); other runs' workspaces, processes, services, artifacts; host resources (disk, daemon); integrity of
accepted artifacts.

**Untrusted:** the worker and all it runs; repository content (code, hooks, `.gitattributes`, config); worker output and
artifacts (incl. tar streams and git objects it produced); services in a run's pod (worker-equivalent, FE E11-A3); other
workers; any process not running as the control-plane identity; adapters' `LaunchSpec`s (data, validated, §5.5).

**Trusted computing base (M2, §TM, S-D4):** the **control-plane identity** (dedicated service user or equivalent OS
separation, §DP) and every process running as it — the WF-008 library/CLI, WF-007, the registered inspector and
authorization verifier, the credential resolver, WF-009 when it runs as that identity; the protected installation
(WF-008B) and its service definition, which are the root of trust for the closure (§5.3); the host administrator; the
kernel; the Docker daemon behind the validated endpoint; the trusted operator for administrative decisions
(retirement, reprovisioning). A compromised control-plane identity can write the store, the journals and the inspector
directly: **no claim is made against it** (M2); SQLite triggers are not protection against a principal with
unrestricted DB/schema access (M1).

**Out of scope** (§TM): malicious host administrator, daemon or kernel; container escape via kernel/runtime bugs; side
channels; disclosure of an intentionally granted credential; exfiltration over a network the policy allows; faithful
block-level clones of a node or runtime (§8.9 limits); revocation of credentials or reversal of external operations
(M8).

**Unattended (I9, §TM):** no TTY, no GUI, possibly a locked keychain; a hang, a fallback or a value in an error message
is a violation. Provisioning and governance may involve a human; routine execution, reconciliation and retirement
commands never require interaction (M3, M6).

## 3. Capability and guarantee matrix (single, normative)

**Profile is a node property** read from the `profile` field of the protected node configuration (`node.json`, §8.9),
never a request parameter (M7). Cells: **E** enforced and tested by behaviour; **N** not enforced (stated, never
claimed); **U** unavailable (refused before any side effect, nothing launched, I5).

| Backend × policy | Trusted-development node | Autonomous isolated node | Code-level gate (`policy.negotiate`) |
|---|---|---|---|
| `host` × `unrestricted` | available; guarantees: env construction only; needs `trusted_host=True` + caller authorization | **U** | `capability_unavailable` (profile), `host_not_trusted`, `unrestricted_not_authorized` |
| `host` × `none`/`run-local`/`allowlist` | **U** | **U** | `network_policy_unsupported` (AC-4.6) |
| `container` × `none` | available; container properties E against the worker, N against same-uid host processes (labelled `trusted_development`) | **E** when the closure checks (§5.3), endpoint/continuity (§8.9) and runtime self-test pass | `identity_mismatch`, `backend_unavailable`, `closure_unverified`, `unverifiable`, `continuity_lost` |
| `container` × `run-local` (pod) | as above | **E** when the pod self-test also passes, else **U** | `network_policy_unsupported` (AC-4.3) |
| `container` × `unrestricted` | available, reduced; caller authorization + preflight refusal (§11) | **U** until WF-008C (M7: authorization never substitutes for an isolation mechanism) | `capability_unavailable`, `unrestricted_not_authorized`, `unrestricted_unsafe_host` |
| `container` × `allowlist` | **U** | **U** (WF-008C) | `network_policy_unsupported` (AC-4.4) |
| credential grants | allowed: declared names + caller authorization record (recorded, not proof) | allowed only if a registered authorization verifier approves AND prerequisites verified AND policy ∈ {`none`,`run-local`} enforced; otherwise **U** (M7, §10.4) | `grant_not_declared`, `grant_reserved`, `grant_not_authorized`, `capability_unavailable` |
| `scheduler` role, unattended entry points (§5.1) | **U** (interactive operator use only) | available to the service identity only, after the §5.1 identity checks | `capability_unavailable`, `identity_mismatch` |

**Guarantee matrix** (§GM; container columns hold only on autonomous nodes):

| Property | `host` (dev) | container `none` | container `run-local` | container `unrestricted` (dev only) |
|---|---|---|---|---|
| explicit env, no inherited credentials (I1/I2 delivery) | env vars only; worker reads every file/socket of the operator uid (N) | E | E | env only; ambient network credentials (metadata, host services) N |
| filesystem isolation from host HOME, git metadata, WF-007 store, other runs (I3) | N | E | E | E |
| process isolation from other runs (I3) | N | E | E | E |
| no access to other runs' services (I3) | N | E | E (own pod only) | N |
| no outbound network path (the artifact handoff is a deliberate outbound channel; redaction best effort, §10.8) | N | E: no network path; artifact channel N for granted values | E (no external route); artifact channel N as for `none` | N |
| resource limits CPU/memory/PIDs | N | E | E | E |
| disk: hard caps for tmpfs, logs, read-only root; volumes monitored only (AC-11.4) | N | E/monitored | E/monitored | E/monitored |
| verified termination on cancel (I6) | process group; macOS remainder unverified → blocks release | E | E | E |

## 4. Deployment responsibility matrix

Mac Studio and Mac mini (Apple Silicon) are first-class autonomous targets (§DP, S-D3). WF-008 **checks and fails
closed**; WF-008B **provisions**. A check that cannot run without interaction or root reports `unverifiable` and fails
the autonomous gate (M6).

| Item | macOS Lima rootless (autonomous reference) | Linux rootless (autonomous reference) | Linux rootful, dedicated host (accepted, root-equivalent) | Docker Desktop (dev only) | `host` backend (dev only) |
|---|---|---|---|---|---|
| Control-plane identity | 008B: `_wellforge`, non-admin, no GUI; 008: euid == configured uid, refuses root (`identity_mismatch`) | 008B: system user + linger; 008: same | 008B: user in `docker` group; 008: same + "root-equivalent" label (socket: recorded trusted group, §19.2) | none (operator) | none (operator) |
| Protected install + standalone Python + service definition | 008B installs (root- or service-owned) and launches it (absolute interpreter, `-I -S`, empty env); 008: first stage + closure detection §5.3 | same | same | not required | not required |
| Runtime install + profile | 008B: Lima ≥ 2.2, `vz`, `--mount-none`, socket-only forward; 008: static read of instance config + self-test (AC-5.8) | 008B: rootless dockerd, cgroup delegation; 008: self-test (limits from cgroup files) | 008B: dockerd; 008: self-test | 008: endpoint + ID check only | n/a |
| Boot start | 008B: Lima `autostart --condition=boot --user` (UNVERIFIED, FE B1) | 008B: systemd user unit + linger | 008B: systemd | not before login (FE B7) | n/a |
| Node identity files | 008B creates `node.json` (incl. `profile`); 008 verifies layers §8.9 | 008B also copies DMI uuid to a root-owned readable file | same | 008 creates (dev) | 008 creates (dev) |
| Runtime registration (sentinel, canary) | 008: `forge-worker runtime register` (non-interactive) | same | same | same | n/a |
| Worker images (build/pull + provenance record) | 008B / administrator, any tool; 008: verify only (§6.1) | same | same | operator builds; 008 verifies | n/a |
| Closure / capability `doctor` | 008 | 008 | 008 | 008 (reported, not gating) | 008 (reported) |
| Machine credentials | 008B (no Keychain unlock); 008: `env`/`fd` only | 008B; 008 same | same | operator env/fd | operator env/fd |
| Authorization verifier | WF-009/010 registers; 008: registry + gate | same | same | not required | not required |
| Controlled egress | WF-008C | WF-008C | WF-008C | n/a | n/a |

**Operator identity (S-D3).** Trusted interactive execution stays available. On autonomous nodes untrusted host work
never runs under an administrator or the control-plane identity; an operator who remains an administrator never passes
that privilege to untrusted execution; a non-admin operator is preferred on dedicated machines and needs no access to
the privileged Docker socket; a dedicated VM is an equivalent separation. `doctor` reports the operator's admin status.

## 5. Architecture and module layout

Groma (as-built, `run-state-store` container): this feature changes components `store`, `recovery`, `replay`,
`storage-engine` (migrations) and `forge-run`; it adds a container `worker-isolation` that groma does not yet have
(finding for the groma update in T16).

```
wellforge-plugin/scripts/forge-worker.py   first stage (§5.3), then thin CLI → forgeworker API; JSON; exit 0/1/2/3
wellforge-plugin/scripts/forgeworker/
  errors.py (§5.4) · clock.py (wall + sleep-inclusive, §8.5) · procid.py (identity, roles, pidfd, §5.2)
  node.py (node.json, identity layers, profile, §8.9) · closure.py (static Mach-O/ELF parser, path chains, §5.3)
  fs.py (owner-only, O_NOFOLLOW/dir_fd, AC-8.1) · tarpolicy.py (§9.3) · dockerapi.py (§6) · images.py (§6.1)
  fence.py (ctl/ops locks, seal, journal, registration, §8.1) · runtime.py (ledger, sentinel, canary/`daemon_epoch`,
  continuity, retirement, §7.7/§8.9) · quiesce.py (nonce adoption, tombstones, barriers, quarantine, §8.6-8.8)
  inspector.py (registered WF-007 inspector, §7.4) · authz.py (verifier registry + gate, §10.4)
  policy.py (matrix §3 as data, negotiation) · credentials.py (grants, resolver, exposures, redaction, §10)
  workspace.py, handoff.py (§9) · backends/{base,host,container}.py (§5.5, ADR-eb)
  cancel.py, cleanup.py · reconcile.py (reconcile_attempt, inspect_attempt, doctor --obligations)
  run.py (per-attempt controller process, §5.2: negotiate → resolve → prepare → launch → wait/cancel → handoff → cleanup)
wellforge-plugin/scripts/forgerun/  migrations.py (V2) · obligations.py (API, inspector registry, commit)
  store.py (gates, per-transaction schema check) · recovery.py (obligation phase) · lifecycle.py · replay.py · errors.py
adapters/worker-image/  Dockerfile (pinned base, git, uid 10001, no VOLUME), bootstrap.py, provision.sh, handoff.sh (§6.1)
```

### 5.1 Trusted invocation boundary (S-D4, M2, M7)

The trusted caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0,
and on autonomous nodes refuse unless euid == the configured service uid (`identity_mismatch`; `host_not_trusted` is
only the missing `trusted_host=True` flag of the `host` backend). No listening socket, spool or privileged interface is
exposed. Autonomous nodes also refuse (`identity_mismatch`) when `service_uid` is in an admin group (`admin`, `wheel`,
`sudo`, gid 0), owns a console/GUI session (macOS: `/dev/console` owner; Linux: a logind session with `SEAT=` or
`TYPE=x11|wayland`; unreadable → `unverifiable`, T3) or equals `node.json` `operator_uid`. On `trusted_development`
nodes a `scheduler` session and every unattended entry point (declared `unattended=True` at the first stage) are refused
(`capability_unavailable`, §3). Caller-side authorization records (`authorized_by`, scope, time) are recorded as
evidence, never as proof. The process is launched from the protected installation by its service definition (absolute
interpreter path, `-I -S`, empty constructed environment, §5.3). Before any credential is resolved it sets
`RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0` (`prctl` via ctypes); macOS has no equivalent of the latter (stated).

### 5.2 Process-role model (M5)

| Role | Count | May take `ops.lock` | May terminate |
|---|---|---|---|
| `controller` | exactly one per attempt per node, enforced by `ctl.lock` (flock held for the process lifetime, registered as below) | yes, bounded holds only | nothing but its own children |
| `verifier` (`reconcile_attempt`, recovery inspector in reconcile mode) | any number; one holds the lock at a time | yes, bounded per step | only a registered `controller` of the **same attempt** whose identity is verified (below) |
| `inspector` (read-only: `inspect_attempt`, `doctor`) | any | **no** | nothing |
| `scheduler` (WF-009) | — | no | nothing via WF-008 |
| `admin` (retire, reprovision, runtime register) | one per node at a time (`node.lock`) | runtime lock only | nothing |

**Process identity** = (pid, kernel process start time, `node_boot_session`, pgid, random per-process token) recorded at
registration. Linux start time from `/proc/<pid>/stat` field 22 + `boot_id`; macOS from `kinfo_proc.p_starttime` via
`sysctl` (ctypes) + boot session UUID (UNVERIFIED API detail, T3 test). **Termination rule:** a verifier signals a
controller only if its registration record names role `controller` and this attempt, the recorded `node_boot_session` is
current, the live process's start time equals the record, pgid == pid (group leader), and no registration names that
process with another role or attempt (else `lock_owner_unidentified`). Linux: `pidfd_open` → re-verify →
`pidfd_send_signal`; macOS: verify → `kill`, then re-verify; the residual pid-reuse race on macOS is stated (§15). Group
kill (`killpg`) only while the verified leader is alive (a live leader keeps its pgid from reuse). A verifier never
signals another verifier, the scheduler, an admin, an unregistered or unidentifiable process, or anything after its own
deadline. Exit is verified by successful lock acquisition plus start-time mismatch/absence of the pid. **One (role,
attempt) per process:** registration refuses (`role_conflict`) a second role or attempt in a process's lifetime;
`run.py` spawns a dedicated controller process per attempt (protected interpreter, first stage, `close_fds`); verifier
work over several attempts (batch reconcile, `recover(…, reconcile_resources=True)`) runs one verifier child per
attempt.

### 5.3 Closure verification (M6, S-D2)

**Root of trust.** A process cannot prove the integrity of an interpreter and libraries it has already loaded: every
check below is **misconfiguration detection, not proof**. Integrity rests on the protected installation (WF-008B; root-
or service-owned, not modifiable by untrusted principals) launched by its service definition with an absolute
interpreter path, `-I -S` and an empty constructed environment.

**First stage**, before any forgeworker/forgerun import (`forge-worker.py` and every service entry point), using only
built-in modules already loaded at start-up — `sys` and `posix` (under `-S`, `os` and `stat` are not yet imported:
observed on CPython 3.9.6 and 3.13.18; hence `posix.lstat`, `posix.environ`, literal mode bits): isolated and no-site
flags set; no `PYTHON*`, `DYLD_*`, `LD_*` in the environment; `sys.executable`, every `sys.path` entry and the package
directory pass rule (1) below up to `/`; only then is the package directory put on `sys.path`. Failure → exit 3,
`closure_unverified` naming the path, nothing else imported.

**Second stage** (`doctor` and every autonomous negotiation; read-only; **never executes an inspected binary**): (1)
`realpath` and the full parent chain of every trusted path is root- or service-owned, not group/other-writable (ACLs
refused); (2) interpreter == the path recorded in `node.json`, `sys.prefix`, stdlib, `lib-dynload`, every module file in
`sys.modules` after import, no `pyvenv.cfg` redirection, no `.pth` processing; (3) **native libraries by static
load-command inspection** (own stdlib parser: Mach-O `LC_LOAD_DYLIB`/`LC_LOAD_WEAK_DYLIB`/`LC_REEXPORT_DYLIB`/`LC_RPATH`
with `@rpath/@loader_path/@executable_path`; ELF `DT_NEEDED`/`DT_RUNPATH`/`DT_RPATH` and the loader's default dirs),
every resolved library and **every directory earlier in its search order**; dyld shared cache / sealed system volume
accepted as OS; (4) git binary and libraries per (3), its exec-path tree (`libexec/git-core`, `git-upload-pack`) at the
path recorded for the protected installation (never discovered by running git; WF-008 runs git only after this stage
passed); (5) loader and runtime configuration (no `DYLD_*`, `LD_*`, `PYTHON*`; git system config only as
`GIT_CONFIG_NOSYSTEM=1`); (6) `limactl`, `share/lima`, instance config (`mounts: []`, socket-only port-forwards), Lima
home chain; Linux rootless dockerd/rootlesskit binaries and unit files where readable; (7) Docker socket path and
parents; runs root, node state dir, image provenance files (§6.1), repository `.git` incl. the WF-007 store; (8)
store-rollback checks (§8.9). No dlopen tracing, no code-signature validation (§15). WF-008 ships checks + `doctor`;
making them pass is WF-008B.

### 5.4 Error codes (closed set)

WF-008: `backend_unavailable`, `closure_unverified`, `unverifiable` (a check impossible without interaction or root;
fails the autonomous gate), `capability_unavailable`, `host_not_trusted` (`host` backend without `trusted_host=True`),
`identity_mismatch` (euid 0; autonomous: euid ≠ the service identity, or that identity admin/console/operator, §5.1),
`network_policy_unsupported`, `unrestricted_not_authorized`, `unrestricted_unsafe_host`, `image_unverified`,
`continuity_lost`, `node_identity_mismatch`, `wrong_node`, `runtime_retired`, `epoch_changed` (`creation_daemon_epoch` ≠
current `daemon_epoch` at start), `credential_unavailable`, `credential_locked`, `credential_timeout`,
`credential_expired` (source or caller-declared expiry), `credential_interactive_only`, `credential_source_unsupported`,
`grant_reserved`, `grant_not_declared`, `grant_not_authorized`, `workspace_secret_file`, `workspace_symlink_escape`,
`revision_unauthorized`, `revision_unreachable` (sha not reachable in the source, §9.2), `archive_rejected`,
`handoff_rejected`, `required_output_missing`, `termination_unverified`, `ownership_mismatch`,
`tombstone_not_established`, `lock_owner_unidentified`, `verifier_busy`, `attempt_sealed`, `role_conflict` (§5.2),
`retirement_refused` (§7.7), `cleanup_incomplete`, `fs_unsafe_path`, `disk_quota_exceeded` (volume monitoring over its
threshold → cancellation, §9.1), `timeout`, `egress_not_authorized` (WF-008C: no or refusing egress verifier, or no
authorization record), `egress_enforcement_lost` (WF-008C: the relay, forwarder or sandbox stopped mid-run). WF-007 codes used: `invalid_transition` (a pair outside §7.2),
`schema_unsupported`, `store_corrupted` (v2 trigger/table missing or altered; rollback, §8.9), `historical_readonly`,
`stale_lease`, `lease_expired`; new in v2: `resource_obligation_open`, `observation_stale`, `inspector_unregistered`.
Findings, not errors: `untracked`, `tombstone_lost` (§8.6).

### 5.5 Execution-backend contract (ADR-eb; AC-9.1, AC-9.3)

`LaunchSpec` (adapter-produced data, validated, never holds a credential value): `argv: list[str]` (1–256 items, each
≤ 32 KiB, no NUL), `required_credential_names: list[str]` (each `^[A-Z][A-Z0-9_]{0,63}$`; grants ⊆ it, §10.1),
`workdir: str` (relative to the workspace root; no absolute path, no `..`), `timeout_s: int` (≤ the lease budget),
`stdin_protocol: "none" | "bootstrap"`, `expected_artifacts: list[str]` (declared report paths, §9.3).
`ExecutionBackend` (`HostBackend`, `ContainerBackend`): `name`, `enforced: frozenset[Property]` (§3 as data);
`launch(spec, workspace, grants, policy, limits) -> WorkerHandle`; `wait(handle, timeout_s) -> ExitInfo`;
`cancel(handle) -> CancelReport` (§8.4; verified or `termination_unverified`); `inspect(handle) -> WorkerState`
(read-only). The backend is the only launcher; the library never calls an adapter's `start()`; the WF-005 contract
files are unchanged. `WorkerHandle` and `Workspace` are opaque, library-issued and journaled: **the library never
accepts a handle it did not create** (`ownership_mismatch`, before any side effect). `limits` are checked against §9.1.

## 6. Docker Engine API operation coverage (complete)

Client: `http.client` over `AF_UNIX`, `SOCK_CLOEXEC`, explicit socket path (closure-checked), no
contexts/env/config/CLI/plugins/redirects; one request per connection for mutating calls; strict JSON (`json.loads` with
size cap and depth limit 64); status outside the expected set → `DockerApiError(status, message≤4 KiB)`. **Version
negotiation:** `GET /_ping`, `GET /version`; requests use the pinned prefix `/v1.43/`; require daemon `ApiVersion ≥
1.43` and `MinAPIVersion ≤ 1.43` (FE E12 T3: 29.10.1 min 1.40) and a **mandatory** start-up probe at worker-backend initialization that a duplicate network name
returns 409 (§19 B2: tracked temporary resources, fenced, verified cleanup; never caller opt-in); else `backend_unavailable`. **Journal:** every row marked mutating appends `may_execute` (fsync) before the
first request byte and an outcome (`ok` | `error` | `unknown`) after; only a 2xx with a parsed id/body is a conclusive
positive; **no response, error or disconnect is ever a conclusive negative** (S-D1). Default timeouts: connect 2 s; T_op
30 s; T_boot 30 s; T_v 90 s (§8.5).

| Endpoint | Purpose | Mutating / fenced | Timeout | Response cap | Error handling |
|---|---|---|---|---|---|
| `GET /_ping`, `GET /version` | reachability, API negotiation | no | 2 s | 4 KiB | any failure → `backend_unavailable` |
| `GET /info` | daemon ID, rootless, cgroup, driver | no | T_op | 1 MiB | ID ≠ record → `continuity_lost` |
| `GET /images/{id}/json` | image verification §6.1 (Id, RepoDigests, Labels, Config.Volumes/Env/User, platform) | no | T_op | 1 MiB | mismatch → `image_unverified` |
| `POST /containers/create?name=` | sandbox, service, worker, helpers, tombstone, canary | yes, `ops.lock` (runtime lock for canary) | T_op | 64 KiB | 201 → id, then post-create inspect assertions; 409/404/other → `error` (settled by §8.6, never "not created") |
| `GET /containers/{id}/json` | profile assertions, state, termination evidence | no | T_op | 1 MiB | 404 by **id** on verified continuity = removal evidence; inspect **by name** is never an existence check (FE E12 T1) |
| `GET /containers/json?all=1&filters=` | nonce adoption (§8.6), census | no | T_op | 8 MiB | oversize/parse failure → result not authoritative (`unknown`) (AC-7.4) |
| `POST /containers/{id}/attach?stream=1&stdin=1&stdout=1&stderr=1` | bootstrap stdin + output stream (hijacked) | yes (opening stdin), inside the bootstrap hold | T_boot for setup; reads unbounded in time, capped in bytes | output: run-owned file cap (default 64 MiB) | write side closed in the hold; read side outside the lock |
| `POST /containers/{id}/start` | start | yes | T_op / inside T_boot | 4 KiB | refused (`epoch_changed`) unless `creation_daemon_epoch` == current `daemon_epoch` (§8.9) |
| `POST /containers/{id}/wait?condition=not-running` | exit notification | no | caller deadline | 4 KiB | never evidence alone; confirmed by inspect |
| `POST /containers/{id}/kill` | cancellation | yes (short) | T_op | 4 KiB | outcome `unknown` → settled by removal by id |
| `DELETE /containers/{id}?force=1&v=1` | removal (incl. anonymous volumes) | yes | T_op | 4 KiB | verified by `GET …/json` 404 by id |
| `HEAD /containers/{id}/archive?path=` | stat of the exact mount point | no | T_op | stat header 4 KiB | `linkTarget` non-empty, not a dir, or path ≠ recorded mount point → `archive_rejected` |
| `PUT /containers/{id}/archive?path=` | upload provisioning input into a created, never-started helper | yes | T_op | 4 KiB | client-built tar only (≤ 512 MiB, §9.2); non-2xx = **partial** (not atomic, FE E12 T6) → discard volume, reprovision with fresh names |
| `GET /containers/{id}/archive?path=` | collect handoff outputs from an exited helper | no (read), host import fenced | T_op | tar caps §9.3 | own tar reader; any violation → `handoff_rejected` |
| `POST /volumes/create` | ws/in/out volumes, runtime sentinel | yes | T_op | 64 KiB | idempotent on name (FE E11-A4): verify labels + `CreatedAt` + driver opts after; mismatch → `ownership_mismatch` |
| `GET /volumes/{name}` | inspection, nonce adoption | no | T_op | 64 KiB | 404 is never `never_created` (M5) |
| `DELETE /volumes/{name}` | removal | yes | T_op | 4 KiB | 409 in use → remove consumers by id first |
| `GET /system/df?type=volume` | volume-usage monitoring (§9.1, AC-11.4) | no | T_op | 8 MiB | failure or `UsageData.Size` −1 → monitoring unavailable, reported |
| `POST /networks/create`, `GET /networks/{id}`, `DELETE /networks/{id}` | run bridge for `unrestricted` (trusted-dev only); network tombstones (§8.6) | create/delete yes | T_op | 64 KiB | names unique (FE E12 T3), tombstone-able |
| `GET /networks?filters=` | nonce adoption, 409 lookup (§8.6) | no | T_op | 1 MiB | oversize/parse failure → not authoritative |

Not used anywhere: exec, build, pull, push, tag, image removal, logs, commit, events, plugins, swarm, the Docker CLI.
Containers are created from `sha256:<recorded Id>`; the API never pulls.

### 6.1 Worker images: provisioned elsewhere, verified here (AC-5.3, AC-5.7)

Image build/pull is a **provisioning operation** (WF-008B; any tool; administrator; never on the run path). It writes a
**build-provenance record** — Dockerfile sha256, base image digest, pinned package list, build time, builder node id —
as image labels (`org.wellforge.provenance.*`) and in a protected file `<node state dir>/images/<Id>.json`. WF-008 only
**verifies** (`forge-worker image verify <Id>` and every negotiation): `Id` == the recorded Id; pulled images: pinned
digest ∈ `RepoDigests`; labels == the file; `Config.User` non-root; `Config.Env` free of credential-like names;
`Config.Volumes` shadowable (§9.1); platform == the daemon's; else `image_unverified`. Identity + provenance are not a
reproducible build (§ACam). Service-catalogue images (§11) are verified the same way.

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
- `attempt_bindings(attempt_id PK, node_id, node_binding_digest, runtime_id, profile, bound_at)` — written once, before
  the attempt's first obligation; `profile` from `node.json`.
- `attempt_seals(attempt_id PK, seal_id, sealed_at, sealed_by, request_id)` — insert-only.
- `runtime_retirements(runtime_id PK, retirement_id, evidence_class, authorized_by, record, at)` — insert-only (§7.7).
- `credential_exposures(exposure_id PK, attempt_id, worker_obligation_id, grant_name, source_kind, declared_lifetime,
  declared_revocation, scope_note, profile, recorded_at)` — insert-only (§10.5); `scope_note` is the caller-declared
  scope of the grant (free text ≤ 256 chars, no value).
- Journal events: `obligation.opened|observed|rejected`, `attempt.bound`, `attempt.sealed`, `runtime.retired`,
  `credential.exposed`; each with a replay handler; replay's `MATERIALIZED` includes the new tables.

New lifecycle reasons: `resource_unreconciled` in both `RECOVERY_REASONS` and `NEEDS_HUMAN_REASONS` (WF7
`lifecycle.py`).

### 7.2 States and the complete transition table

**Blocking** states: `open`, `held`, `unknown` (kind ≠ `tombstone`). **Non-blocking, non-terminal:** `quarantined`; any
`tombstone` obligation. **Terminal:** `released`, `never_created`, `retired`, `unused` (tombstone only, §19 C2).

- `quarantined` (volumes only): existence cannot be decided yet, but the resource is contained — the attempt is sealed,
  no controller can act, every consumer name is tombstoned or its object removed by id, so nothing can run in or mount
  it (§8.8). Without it, an unsettleable volume would block its task forever although nothing can use it (M5 "must not
  block … where safe").
- A volume reaches `never_created` **only with a `barrier_ref`** (`absent_after_barrier`): a consumer container create
  naming the volume makes Docker create it implicitly, so no journal state of the volume's own create proves absence.
- `tombstone` obligations: `held` while the tombstone exists; `released` only with a barrier (§8.7); `unused` (terminal) when
  demonstrably never acquired and unable to materialize through an outstanding operation (§19 C2).

| From \ to | held | unknown | quarantined | released | never_created | retired |
|---|---|---|---|---|---|---|
| (insert) → `open` | controller (holder check), before the first `may_execute`; verifier for `tombstone` (attempt sealed) | | | | | |
| `open` | finding `created`/`present` (id observed) | `inconclusive` | `contained` (volume only, §8.8) | `removed(id)` with the journal's 2xx create id (crash before `confirm`; sets `object_id`, `ever_held = 1` atomically) | `never_sent` (no `may_execute` + seal; kind ≠ volume), `tombstone_established` (container/network), `absent_after_barrier` (volume; `barrier_ref`) | runtime retired |
| `held` | — | `inconclusive` / continuity lost | — | `removed` (404 by id; volume: 404 by name after its single create concluded) | — (ever held) | runtime retired |
| `unknown` | `present` | — | `contained` (volume, never held) | `removed` (recorded object id, or the journal's 2xx id as from `open`) | as from `open` (only if never held) | runtime retired |
| `quarantined` | — | `inconclusive` | — | `present`+`removed` in one observation (object id recorded) | `absent_after_barrier` (`barrier_ref`) | runtime retired |
| terminal | — | — | — | — | — | — |

Every other pair, and every same-state update, is `invalid_transition` (API) and aborted (trigger).

### 7.3 Database-level enforcement (M1)

Triggers created by the v2 migration (`RAISE(ABORT, '<code>')`, mapped by `_map_sql`):

1. **Obligation graph:** `BEFORE UPDATE ON resource_obligations` aborts unless `(OLD.state, NEW.state)` is a row of
   §7.2; `NEW.revision = OLD.revision + 1`; identity columns (ids, node, runtime, daemon, endpoint, kind, role, name,
   nonce, guards) unchanged; `object_id` only NULL → value, never changed, set from NULL only towards `held`, or
   `released` (from `open`/`unknown`/`quarantined`) with `ever_held = 1`; `ever_held` never decreases and is 1 whenever
   `object_id` is set; `released` requires `object_id`; `never_created` and `quarantined` require `ever_held = 0`;
   `quarantined` requires `kind = 'volume'`; **every** transition to `never_created` with `kind = 'volume'` (from
   `open`, `unknown` or `quarantined`) requires `barrier_ref`; `retired` requires a `runtime_retirements` row; a
   tombstone `released` requires `barrier_ref`.
2. **Insert:** state `open`, revision 0, no object id; an `attempt_bindings` row with the same node and runtime;
   non-tombstone: attempt `claimed`/`running`, task `claimed`/`running`, run `open`, `NOT EXISTS` an `attempt_seals` row
   (`attempt_sealed`); tombstone: an `attempt_seals` row and `guards` in the same attempt.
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
if any is missing or altered.

**Schema compatibility per write transaction (M1):** v2's `_write` reads `PRAGMA user_version` after `BEGIN IMMEDIATE`
(≠ 2 → rollback, `schema_unsupported`) and `PRAGMA schema_version`; if the latter changed since the last verification,
it re-verifies the trigger/table set in the same transaction before writing (`store_corrupted` on mismatch).

### 7.4 Inspector-callback verification protocol (M2)

There is **no API that accepts a caller-supplied outcome**; obligation state changes only through the registered
inspector.

```
forgerun.obligations.register_inspector(inspector)       # once per process; later calls refused
forgerun.obligations.open(store, *, holder, token, attempt_id, kind, role, name, nonce, runtime_id)
forgerun.obligations.observe(store, attempt_id, *, mode, authority, request_id)  # → per-obligation report
inspector.observe(snapshot, *, mode, authority, deadline) -> [Observation]
  snapshot  : obligation rows (with revision), attempt binding, seal row, task fence_counter, holder
  mode      : "confirm" (controller, read-only Docker calls) | "reconcile" (verifier, may seal/settle/remove)
  authority : Controller(holder, token) | Verifier(seal_id, authorized_by)
Observation: obligation_id, based_on_revision, node_binding_digest, runtime_id, daemon_id,
  endpoint, daemon_epoch, finding ∈ {created(id), present(id), removed(id), never_sent(journal_pos),
  tombstone_established(tombstone_obligation_id), contained(consumers), absent_after_barrier(ref),
  inconclusive(reason)}, journal_pos
```

1. **Read** (read transaction): snapshot. 2. **Inspect** (no SQLite transaction; `_guarded` with the verifier deadline):
   the inspector observes the daemon and, in `reconcile` mode, settles (§8.10).
3. **Commit** (one write transaction): re-read rows; reject with `observation_stale` (journaled as
   `obligation.rejected`, no state change) if: revision ≠ `based_on_revision`; node binding ≠ current and ≠ the attempt
   binding; daemon ID/endpoint/runtime ≠ the obligation's; `Controller` authority fails `_holder_check` or the attempt
   is sealed; `Verifier` authority's `seal_id` ≠ the `attempt_seals` row; a `created/present/removed` id ≠ a recorded id
   (none recorded: `removed(id)` must cite the create's 2xx `journal_pos`); or the runtime is retired.
4. The **store** maps finding → target state via §7.2 (the inspector never names a state); the trigger re-validates. No
   registered inspector → `inspector_unregistered`, nothing changes.

### 7.5 Gates, recovery scanning, `reconcile_attempt` vs inspection (S-D5, M9)

- `recover` gains an **obligation phase** before its task phases: one read scans every non-terminal obligation of every
  **native** run — open, waiting and `closed` — and every task state (incl. `needs_human` and terminal tasks); for each
  attempt it calls `obligations.observe(mode="reconcile")` **only** when the caller passed resource authorization
  (`recover(…, reconcile_resources=True, authorized_by=…)`, WF-009 or an operator); otherwise it reports them. It never
  reopens a run, never changes a run's state or `result`, never mutates an imported **historical** run (reported only),
  never resumes or dispatches.
- Task phases: `_decide` treats a blocking obligation like an unresolved effect — target
  `needs_human(resource_unreconciled)` or stays `recovery_required(resource_unreconciled)`; a task is `ready` only when
  the G4 trigger agrees.
- `reconcile_attempt(run_id, attempt_id, *, authorized_by, request_id)` — explicit, authorized, mutating (verifier
  role): lock → seal → settle (§8.10) → commit observations. Works for attempts of open, waiting and closed native runs
  without reopening them (M9).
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
| `attested_loss` | nothing observable (lost/destroyed hardware); administrator attestation with reference; recorded as the weakest class; **refused** (`retirement_refused`) while the recorded daemon remains reachable with the same identity, even with its sentinel missing; permission denied, timeout, socket unavailability, missing sentinel and identity mismatch do not independently establish loss (§19 C1) |

**Insufficient alone** (refused): daemon unreachable, socket missing, changed daemon ID, missing sentinel, elapsed time,
a human statement without a class (`retirement_refused`). Effects: node ledger marks the runtime `retired` (no further
operations but the cleanup below; endpoints refusing `runtime_retired`); each known store gets a `runtime_retirements`
row (audit: uid, node binding, authorized_by, class, evidence digest, request_id) and every non-terminal obligation
bound to the runtime → `retired`. **Discharges only** the "may still exist" release obligation for G2/G5 (administrative
task end and run close). **Does not:** authorize a new attempt (G1/G4 refuse retired obligations; the work is re-planned
in a new run); resolve ordinary effects; erase credential exposures (§10.5); count as observed termination. **Remaining
uncertainties**, printed in the retirement report and `doctor`: copies of the runtime (clones, backups, snapshots) may
still run resources; workers' external operations with granted credentials may continue or have happened; credentials
remain valid until revoked (WF-009/010). **Cleanup of a retired runtime that still answers** with the recorded daemon ID
(`forge-worker runtime cleanup <runtime_id> --authorized-by`; admin, `node.lock` + `rt.lock`): census of
WellForge-labelled objects, removal by recorded id, else by the nonce label of a recorded obligation of that runtime (never an untracked
object; exactly one object with the full
run/attempt/nonce labels, removed by its id; ambiguity reported, untouched), each journaled `admin_cleanup` in
`rt.journal`. It is administrative cleanup, never an observation: no obligation changes, and as §7.4 rejects
observations on a retired runtime it is never release evidence for a non-retired obligation.

## 8. Fencing and reconciliation protocol (single, normative)

### 8.1 Files, lock identity, owner registration (ADR-fence; M5)

Per attempt, under the service-owned runs root (0700 chain, local filesystem checked by `doctor`): `ctl.lock`
(controller lifetime), `ops.lock` (bounded mutation holds), `seal`, `ops.journal` (append-only; each line fsynced,
`F_FULLFSYNC` on macOS). Per runtime, under the node state dir: `rt.lock` + `rt.journal` (sentinel, canaries,
`daemon_epoch` history). None is ever unlinked or replaced while the attempt has a non-terminal obligation.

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
sealing verifier); node binding == attempt binding; runtime active, daemon ID + endpoint + sentinel continuity,
`daemon_epoch` rule (§8.9); for controllers, a **lease read** from WF-007 (holder and token match, remaining lease ≥
T_op): a failed read (error, busy store, timeout) or a negative result **refuses** the operation (`stale_lease`,
`lease_expired`, or the read's error), nothing sent; the seal, checked under the same lock, remains the fence against a
controller that passed the read before sealing → append `may_execute {op, name, nonce, object id, runtime, daemon,
endpoint, daemon_epoch, issuer identity}` (fsync) → request → append outcome → release. Host-side quarantine import
takes the same lock (no Docker call). Reads (inspect, list, wait, archive GET, output streaming) take no lock.

### 8.3 Credential bootstrap hold (ADR-cred; S-D6)

One bounded hold ≤ T_boot under `ops.lock`: checks of §8.2 with lease margin ≥ T_boot + T_op (refusal as in §8.2) +
the container's `creation_daemon_epoch` == current `daemon_epoch` → `credential_exposures` rows were written **before**
the hold (short holder-checked transaction, names only) → `may_execute(attach)` → attach (hijacked) →
`may_execute(start)` → start → write one JSON object (≤ 64 KiB) → `shutdown(SHUT_WR)` → journal `grants_written
{names}` → release. Output streaming continues on the read side outside the lock. No credential byte is ever sent after
the hold; any failure inside it → kill by id within the hold if time remains, else under a new hold; the obligation
stays `held` for cleanup.

### 8.4 Cancellation (AC-7.1)

`cancel_requested` → (lock) `kill` by id → `termination_verified` (inspect: not running, by id, on verified continuity)
→ worker removed by id (§9.3) → handoff → helpers/volumes removed → `released`. Host backend: `killpg` of the recorded
leader (identity verified) → verification by (pid, start time) pairs + canary; on macOS unverified remainder →
obligation `unknown` (blocks release; AC-7.2). After lease expiry only `reconcile_attempt` acts.

### 8.5 Timeouts and clocks (M5)

- **Correctness never depends on a clock:** clocks bound liveness (waits, budgets) only; safety rests on locks, seal,
  journal, tombstones and barriers. Wall clock: WF-007 leases only; a clock step affects liveness, never safety
  (ADR-fence).
- **Sleep-inclusive monotonic clock** for every deadline (T_v waits, T_op/T_boot budgets, verifier deadline D_v): Linux
  `CLOCK_BOOTTIME`; macOS `clock_gettime(CLOCK_MONOTONIC)`, which on macOS includes sleep (continuous time); the
  sleep-excluding macOS source is `CLOCK_UPTIME_RAW` and is never used for deadlines, nor is `time.monotonic()`
  (verified on Apple Silicon in T3). A deadline crossed during sleep is expired on wake: the verifier re-checks D_v
  before sealing, before every mutation and before acting on any response.
- Defaults (validated at start-up, refused otherwise): connect 2 s < T_op 30 s ≤ T_boot 30 s < T_v 90 s < D_v = WF-007
  `probe_timeout_s` 300 s ≤ 3600 s; lease duration ≥ 3 × (T_boot + T_op).
- **No elapsed-time window on any clock establishes that an earlier Docker mutation completed or cannot execute** (M5;
  there is no settle window). A successful probe, a disconnect or a missing object proves neither.
- Clocks are injectable (`clock.py`); tests drive sleep/wake jumps deterministically.

### 8.6 Settlement of operations (quiescence; FE E12; M5)

A name is used by exactly one create request ever (a retry uses a fresh nonce); the journal-before-send discipline plus
the seal makes "no `may_execute` line" proof that this request was never sent.

**Nonce adoption** — first step for every create whose outcome is `unknown`/`error` (either mode), on the recorded
daemon with continuity intact: list by label (`GET /containers/json?all=1&filters=`, `GET /networks?filters=`; volume:
`GET /volumes/{name}`). Exactly one object with the obligation's nonce, run and attempt labels → `present(id)`, adopted
as `held` (reconcile mode then removes it by id); zero → **no conclusion** (tombstone path, or quarantine for volumes);
more than one, or a name match with other labels → `ownership_mismatch` (stays `unknown`); a truncated, oversize or
unparsable list → no conclusion.

| Recorded state of the create | Kind | Settlement by the verifier (sealed attempt) | Finding |
|---|---|---|---|
| no `may_execute` | container / network / tombstone | none needed | `never_sent` → `never_created` |
| no `may_execute` | volume | consumers settled first (a consumer create may have created the volume implicitly); then as "unknown or error, volume" | `contained` → `quarantined`, or `present` |
| 201 with id (also an obligation left `open`/`unknown` by a crash before `confirm`: the journal's id) | container / network | `DELETE` by id, verify 404 by id (delayed start/kill/attach/archive on a removed id → 404, FE E12 T4) | `removed` → `released` (never `never_created`) |
| 201 (incl. the crash case; id = name + the 201 `CreatedAt`) | volume | consumers removed by id; `DELETE` by name; verify 404 | `removed` → `released` |
| unknown or error | container / network | nonce adoption; if no conclusion: open a `tombstone` obligation and create a **tombstone with the same name**, labels `wf.role=tombstone` + run/attempt/nonce as for containers — container: `Cmd [true]`, network none, no mounts, no caps, never started, from the pinned image inspected just before (FE E12 "image must be local"); network: `Internal: true`, never connected to any container. **201** → the original can never be created while the tombstone exists; **409** → the existing object (container: id from the 409 body; network: the exact-name match from `GET /networks?filters=name=`) decides by its labels: our tombstone (earlier tombstone) → as 201; the original → `present`, remove by id → `released`; anything else (foreign labels, 404 image, daemon unavailable, other status) → `tombstone_not_established`, stays `unknown` | `tombstone_established` → `never_created`; tombstone `held` |
| unknown or error | volume (cannot be tombstoned, FE E12 T2) | first settle every consumer container (removed by id, tombstoned, or never sent); then nonce adoption by name: present with our labels → `DELETE` → `released`; absent → `contained` | `quarantined` (`never_created` only after a barrier, §8.7) |
| start / attach / kill / archive PUT unknown | container-scoped | remove the container by id, verify 404 by id | `released` |
| delete unknown | any | re-inspect by id (container/network) / name (volume, its single create concluded); present → delete again | `released` when 404 |
| held tombstone answers 404 by id before a barrier (pruned) | tombstone | none: flagged `tombstone_lost` by `doctor`/inspect/reconcile, blocking-neutral; stays `held` until a barrier; guarded name re-checked by nonce adoption (an appearing object is `untracked`). `docker … prune` and manual removal of WellForge-labelled objects are forbidden on WellForge runtimes (docs, `doctor`) | — |

### 8.7 Barriers and tombstone retention (M5; FE E12 T5)

A **barrier** for a runtime and an issuing controller holds, after that controller's last unconcluded `may_execute`,
when either: **(a)** the `node_boot_session` changed — a node reboot ended every node process, controller and daemon
included; this alone is a barrier; or **(b)** the controller is verified dead (§5.2: its recorded (pid, start time,
`node_boot_session`) is not alive) **and** a hard daemon stop happened since: the **barrier canary** — the epoch canary
the verifier observes running after verifying the controller dead (journaled `barrier.canary` in `ops.journal`; if none
runs, the verifier itself starts a fresh epoch canary under `rt.lock` and journals it as the barrier canary) — is observed, from a later daemon process, exited with code **255** (daemon SIGKILL, VM
stop; FE E12 T5). Only that canary counts, never the one current at the `may_execute`: a daemon restart between the
controller's checks and its send leaves the request in a daemon that canary does not witness. Any other canary exit code
is not a barrier — e.g. 137 after a graceful stop (FE E12 T5): it changes `daemon_epoch` and blocks starts (§8.9), but
requests may complete in the drain window. The 255 mapping is verified per runtime in CI and the macOS checklist; a
runtime where it is not observed yields barriers only by (a). Tombstones are retained (never timed out) until a barrier;
then removed by id → tombstone `released` (with `barrier_ref`). Quarantined volumes: after a barrier, present → remove →
`released`; absent → `never_created` with `barrier_ref` (justified by the barrier, not by absence). **Residuals:** a
frozen (stopped, debugged, suspended) controller is not dead, so without a reboot its tombstones and quarantined volumes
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
| state-file identity | (dev, ino, birthtime) of `node.json` recorded at provisioning — detects file-level copies (Migration Assistant, Time Machine, rsync) | (dev, ino) | yes: a copyable identity; block-level clones keep it and are undetectable by local evidence |
| physical host | IOPlatformUUID (`ioreg`, read-only) | DMI `product_uuid` copied by 008B into a root-owned readable file; absent → `unverifiable` | VM-assigned on Linux VMs |
| OS installation | APFS volume UUID of `/` (read-only query; UNVERIFIED tool choice, T3) | `/etc/machine-id` (copyable, stated) | yes on Linux |
| `node_boot_session` | boot session UUID (`kern.bootsessionuuid`) is authoritative; `kern.boottime` is diagnostic metadata only and never establishes a new boot epoch (§19 B1) | `/proc/sys/kernel/random/boot_id` | no |
| VM (Lima) | instance disk identity (dev, ino of the instance disk under `LIMA_HOME`) bound to the host layer | n/a | block clone keeps it |
| daemon | daemon ID + endpoint + sentinel volume nonce (per runtime) | same | data-root clone keeps all three |
| `daemon_epoch` | id of the running epoch canary (started, `sleep`, no restart policy, runtime-ledger object) | same | — |

- **`node.json`** (protected; written by WF-008B on autonomous nodes, by WF-008 on trusted-development nodes):
  `node_uuid`; `profile` (`trusted_development` | `autonomous_isolated`) — the only source of the §3 profile;
  `service_uid`; `operator_uid` (§5.1); the recorded identity layers above; the absolute interpreter and git paths of
  the protected installation (§5.3); registered runtimes.
- **Binding check** before every operation and every recovery: node UUID, state-file identity, physical host and OS
  installation must match `node.json` and the attempt binding; mismatch → `node_identity_mismatch` (all WF-008
  operations refused; `wrong_node` for attempts bound to another node UUID). A `node_boot_session` change is not a
  mismatch: it is a barrier (§8.7 (a)).
- **Reprovisioning** (`forge-worker node reprovision --authorized-by`, non-interactive) creates a new node UUID and
  binding; it **never transfers** attempts or obligations: those bound to the old binding can only be retired (§7.7),
  never reconciled from the new node.
- **Continuity:** same daemon ID + endpoint + sentinel nonce → continuity; recorded canary running → same
  `daemon_epoch`; canary exited → `daemon_epoch` change (a barrier only per §8.7): no container whose
  `creation_daemon_epoch` is earlier is ever started (removed instead), containers observed not running are verified
  terminated and then removed by id; sentinel missing/different, ID or endpoint changed, daemon unavailable →
  `continuity_lost`: every affected obligation becomes/stays `unknown`, never released; ways out: continuity restored,
  or retirement. The canary and sentinel are runtime-ledger objects (no obligation) with the same journal discipline
  under `rt.lock`.
- **Limits (stated, M4):** a faithful block-level clone of a Linux node or VM, or of a daemon data root after the
  sentinel existed, is not distinguishable; a store rolled back without the runs root is **detected** — `doctor` and
  every negotiation refuse (`store_corrupted`) when an `ops.journal` names an attempt or obligation the store lacks, and
  refuse new attempts on a runtime while WellForge-labelled running containers on it are untracked (never deleted); a
  rollback including the runs root is undetected. No central identity service, TPM or distributed lease is used.

### 8.10 `reconcile_attempt` algorithm (verifier)

1. Check node binding, runtime not retired, verifier deadline D_v (sleep-inclusive).
2. Take `ops.lock` (≤ T_v); identified holder that is the attempt's verified `controller` → may be terminated (§5.2) and
   re-acquired; unidentified or other role → `lock_owner_unidentified` / `verifier_busy`, stop (explicit uncertainty).
3. Write `seal` (file + dir fsync) if absent; record `attempt_seals` (short transaction).
4. For each obligation, settle per §8.6 in bounded steps (lock released between steps, D_v checked before each
   mutation); reconcile host process groups per §8.4.
5. Commit observations (§7.4); retire tombstones/quarantine only on barriers (§8.7).
6. Report per obligation: finding, new state, remaining uncertainty.

## 9. Workspace provisioning and artifact handoff (ADR-ws; FE E1, E2, E11-A1/A2, E12 T6)

### 9.1 Names, ownership, worker profile, disk monitoring

Volumes `wf-ws|in|out-<run8>-<nonce32>`; containers `wf-prov|chown|hand|sbx|svc|wrk-<run8>-<nonce32>` (128-bit nonce).
Provisioner, worker and handoff helper run as `10001:10001`; a one-shot root step with `CapAdd=[CHOWN]` only, no
network, read-only root, runs `chmod 0700` then `chown 10001:10001` (order fixed, FE E11-A1), or a tmpfs-backed volume
with `uid=` for small repositories (FE E11-A5). Every image's `Config.Volumes` is shadowed by `--tmpfs` or the image is
refused. Helpers: pinned reference image, no network, no grants, worker profile.

**Worker profile** (every WF-008 container unless stated; defaults configurable within the bounds given, from
library-defined values only, AC-5.5): `User 10001:10001`; `CapDrop [ALL]`; `no-new-privileges`; `ReadonlyRootfs`; `Tmpfs
/tmp` 256 MiB, 0700, uid/gid 10001 (16 MiB–4 GiB); `PidsLimit` 512 (16–4096); `Memory` 4 GiB, swap = memory (256 MiB–64
GiB); 2 CPUs (0.25–host); `Init`; restart policy `no`; log driver `none`; no `Privileged`, devices or host namespaces;
empty `PortBindings`. Exceptions: chown step (above), run-local sandbox (`PidsLimit` 16), services (§11). **Disk
monitoring** (AC-11.4): every 30 s `GET /system/df?type=volume` for the run's volumes; above the threshold (default 20
GiB per run) → cancellation (§8.4), `disk_quota_exceeded`; usage unavailable → reported. Volumes are never capped.

### 9.2 Provisioning (AC-6.1, AC-6.4, AC-3.4–3.6)

1. **Source.** The trusted caller passes the repository path and the authorized sha (`^[0-9a-f]{40}$|^[0-9a-f]{64}$`).
   WF-008 resolves the **git common directory** by reading files only (`.git` file → `gitdir:` → `commondir`) and uses
   its `realpath`, never a worktree path. Refused (`fs_unsafe_path`): not owned by the control-plane identity (source
   repositories are control-plane-owned clones), a writable chain, or `objects/info/alternates`/`http-alternates`.
2. Host scratch (controller-owned bare repo; hardened env built from nothing: `GIT_CONFIG_GLOBAL=/dev/null`,
   `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=/bin/false`, `HOME=/nonexistent`, `-c
   core.fsmonitor=false -c core.hooksPath=/dev/null -c protocol.file.allow=always -c transfer.fsckObjects=true`):
   `fetch --depth=1 -- file://<common dir> <sha>` (default depth 1 = exactly the authorized commit; a full-history fetch
   is a configurable option; `git-upload-pack` runs on the source side as the control-plane identity with
   the same env) → `refs/wf/base` → `bundle create`; a sha the source cannot serve → `revision_unreachable`. No git
   command reads a worktree (no dirty check, no snapshot).
3. Tree scan of the authorized commit in the scratch repo (names/modes only): forbidden secret-file patterns
   (`.env.example`-style placeholders allowed) → `workspace_secret_file`; symlink entries whose target is absolute or
   escapes → `workspace_symlink_escape`; gitlinks and `.git*` components refused; documented as not proof of absence of
   secrets.
4. Fenced creates: volumes (post-create verification), chown step (start → wait → exit 0 → remove).
5. Provisioning helper created (never started) with `in:/in` and `ws:/ws`; `HEAD …/archive?path=/in` (exact recorded
   mount point, directory, empty `linkTarget`) → `PUT` a client-built tar (`base.bundle`, `base.sha`, `declared.txt`;
   regular files, mode 0644, uid/gid 10001; total ≤ 512 MiB default, configurable, larger → `archive_rejected` before
   any request). Non-2xx → partial: remove helper and volumes, reprovision with fresh names.
6. Start helper: `git init --template=<empty>`, `bundle verify`, fetch `refs/wf/base:refs/heads/wf/run`, tip == sha,
   `core.hooksPath=/dev/null`, `core.fsmonitor=false`; exit 0 required; remove by id.

### 9.3 Handoff and the client tar policy (AC-6.2, AC-6.3, AC-6.5, AC-6.6)

1. Worker termination verified and the worker container **removed by id** (no delayed start can reach it); then the
   handoff helper (ws read-only, in read-only, out rw) copies object files **as bytes** — only names matching the
   object-name regex (loose `[0-9a-f]{2}/[0-9a-f]{38}` or `{62}`, `pack/pack-<hex>.{pack,idx}`), each ≤ 8 MiB;
   `objects/info/*` and every other name are excluded — reads the tip as text, never runs git in the worker repository,
   builds `commits.bundle` (`refs/wf/tip ^BASE`), `uncommitted.patch` (`--no-ext-diff --no-textconv`, 4 MiB), declared
   reports after plain-file checks, `MANIFEST.sha256` (FE E11-A2).
2. `HEAD` then `GET …/archive?path=/out` from the exited helper. **Client tar policy** (both directions,
   `tarpolicy.py`): only regular files and directories; names `[A-Za-z0-9._@+=,-/]`, no absolute, empty or `..`
   components, depth ≤ 3; no symlinks, hardlinks, devices, FIFOs; no setuid/setgid/sticky; owner 10001 only; caps:
   bundle 8 MiB, patch 4 MiB, each report 1 MiB, total 16 MiB, ≤ 256 entries; streamed via `openat(O_NOFOLLOW|O_EXCL)`
   into the owner-only handoff dir; any violation or truncated stream → whole handoff `handoff_rejected` (a read-only
   GET may be retried). Never a naive extractor (FE E12 T6).
3. Quarantine: bare repo under the runs root seeded from the **source's authorized base** (never the worker volume);
   `bundle verify`, `list-heads` == `refs/wf/tip`, fetch into `refs/wf-quarantine/<run>/<attempt>/out` with
   `transfer.fsckObjects`; ancestry, ≤ 200 commits in `BASE..tip`, no merges, `fsck --connectivity-only`, per-path
   `diff-tree` (modes 100644/100755, symlink targets, gitlinks, `.git*`, `.gitattributes`, `.gitmodules`, each blob ≤ 8
   MiB); any failure deletes the quarantine ref in the same step. Fenced host-side import (§8.2). Residual: git's pack
   parser runs on worker-derived objects as the service uid after the helper's fsck (DR2 F1).
4. Accepted refs go to a repository-scoped **quarantine registry** (append-only, fsynced, under the runs root) with
   retention independent of the attempt; attempt cleanup never touches it; it does not block `complete`. Nothing is
   merged, pushed or checked out by WF-008. **Checkout hygiene is the consumer's:** WF-009 (or any consumer) must
   handle accepted refs with the hardened git environment of §9.2 (no worker-controlled hooks, filters, attributes or
   config honoured); out of WF-008 scope.
5. Cleanup refuses (`required_output_missing`) until required outputs are collected or explicitly declared absent with a
   reason; nothing is collected after a destructive cleanup.

## 10. Credential delivery and resolver (ADR-cred; I1, I2, I9; M7, M8)

1. **Grants** come only from the trusted caller's API/CLI (`--grant NAME=env:VAR|fd:N`); name matches
   `^[A-Z][A-Z0-9_]{0,63}$` and ∈ `LaunchSpec.required_credential_names` (`grant_not_declared`); denylist as defence in
   depth (`grant_reserved`: `PATH`, `LD_*`, `DYLD_*`, `PYTHON*`, proxy vars any case, `DOCKER_*`, `GIT_*`, `SSH_*`,
   `HOME`, `TMPDIR`, `*_BASE_URL`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `NODE_OPTIONS`, `BASH_ENV`, `ENV`, CA-bundle vars,
   `OTEL_*`, package-index URLs, `JAVA_TOOL_OPTIONS`, `PERL5OPT`, `RUBYOPT`, `ANTHROPIC_CUSTOM_HEADERS`, `ZDOTDIR`).
2. **Resolver** (`env` from the caller-supplied mapping, never `os.environ`; `fd` bounded, deadline, refuses a TTY);
   all-or-nothing; errors `credential_unavailable|timeout|locked|expired|interactive_only|source_unsupported` naming
   grant and source, never the value; no fallback to another source, the host environment, interaction, a weaker
   backend or policy. Keychain/command sources: `credential_source_unsupported`; `locked`, `expired` and
   `interactive_only` are exercised via injected resolvers (AC-12.3).
3. **Bootstrap** `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py` from the image: `PR_SET_DUMPABLE=0` and
   `RLIMIT_CORE=0` before reading; bounded stdin read with deadline; names re-validated against
   `^[A-Z][A-Z0-9_]{0,63}$` and the denylist; closes stdin; env = AC-3.1 allowlist (run-owned tmpfs `HOME`,
   `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, 0700) + grants; `exec`; delivery only inside the §8.3 hold. Host backend: explicit
   env construction only (trusted-dev).
4. **Autonomous capability gate (M7, code-level):** on an autonomous node a grant is accepted only if all hold: (a) an
   authorization verifier is registered (`authz.register`, once per process, in-process, by WF-009/WF-010) and approves
   this grant for this run/attempt; (b) deployment prerequisites verified now (closure checks, identity, runtime
   continuity, self-test); (c) the run's policy is `none` or `run-local` and its enforcement self-test passed. A
   registered verifier is necessary, not sufficient; `unrestricted` is refused regardless of authorization. Hence a
   cloud-connected harness cannot receive its API credential in WF-008 (refused: `network_policy_unsupported` /
   `capability_unavailable`) until WF-008C adds an enforced controlled-egress policy value and extends (c) to it after
   verification. **No bypass** (no flag, env var or config key); synthetic-credential integration tests register a
   test verifier through the same API inside the test process (synthetic values only). Trusted-development nodes keep
   the caller authorization record (recorded).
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
8. **Worker output (I2):** stored only in owner-only run-owned files, never echoed into WellForge logs or traces;
   **best-effort redaction** of exact granted values in what WellForge displays or exports — **not a guarantee**
   (encoded, split or transformed values evade it).

## 11. Network policies (FE E4, E9, E10, E11-B2; AC-4.x)

| Policy | Mechanism | Evidence | Status |
|---|---|---|---|
| `none` | `NetworkMode=none`; reachability tests with positive controls | E4, E9-4, E11-B2 | enforced |
| `run-local` | pod: sandbox (`none`, worker profile with `PidsLimit` 16, never restarted) + services and worker join `container:<recorded sandbox id>`; loopback only; daemon refuses `-p/-P/--expose/--dns/--add-host`; joiner target must equal the recorded sandbox id; sandbox not running → run failed (cancel + cleanup) | E10 (Desktop, dind), E11-A3, E11-B2 (Lima rootless/rootful) | enforced if the start-up pod self-test passes, else refused |
| `unrestricted` | run-owned bridge (never the default bridge); trusted-dev only; explicit authorization; preflight probes of gateway `:2375/:2376`, daemon TCP listeners, `host.docker.internal`, `host.lima.internal`, `192.168.5.2` (Lima host = Mac loopback), `169.254.169.254`, `fd00:ec2::254` — any answer refuses (`unrestricted_unsafe_host`); absence is never isolation (non-exhaustive denylist) | E9-4, E10 controls, E11-B2 item 3, DR2 F2 | reduced; refused on autonomous nodes (M7) |
| `allowlist` | — | — | refused (WF-008C) |

`--internal` networks are never attached to any container (E9-4: gateway reaches daemon-host listeners); the only
`Internal: true` networks are unattached network tombstones (§8.6). Every container asserts empty `PortBindings`
(E11-B2: rootless Lima forwards published ports to macOS loopback). Services (AC-4.7): caller-selected digest-pinned
catalogue verified per §6.1, image's non-root user (PostgreSQL `--user 70:70`, no caps), loopback in the pod, anonymous
volumes recorded and removed with `v=1`; `trust` auth only for disposable synthetic data — the worker is a DB superuser
with code execution in the service (E11-A3), so services hold no secrets/grants and are never shared.

## 12. Acceptance criteria — revised criteria and AC → deliverable (complete, exact)

Each criterion: text, then [verification]. Verification: `U` unit/integration (no Docker), `F` fake-daemon adversarial
suite, `D` real Docker Linux CI (rootless + rootful), `L` macOS Lima checklist, `Doc` document review. Del. `8` =
WF-008; `8B`, `8C`, `9`, `10` = gate owned elsewhere (WF-008 verifies its part). "(rev)" = this text replaces the spec
text (per §ACam, S-D, M1–M9); "(new)" = added for M1–M9 (spec: "AC-13.x–AC-17.x implement M1–M9"); no invariant is
weakened.

| Group | Criteria — text [verification] | Del. |
|---|---|---|
| US-1 | **1.1** exactly two backends `host`, `container`; each declares enforced properties as data (§3); `host` declares none [U matrix data, Doc]. **1.2 (rev)** an isolated request selects `container` only on an autonomous node whose closure checks pass, with an explicit validated endpoint with recorded daemon ID and continuity, and every capability; otherwise a distinct error and nothing launched; never a fallback to `host` [U, F zero mutating requests on refusal, D]. **1.3 (rev)** `host` requires `trusted_host=True`, exists only on trusted-development nodes, is labelled in every record, applies explicit env construction only, and is refused on autonomous nodes [U]. **1.4** library and CLI expose the same operations; WF-009 needs no CLI [U parity]. | 8 |
| US-2 | **2.1** each resource kind has a declared scope and unique identity; the repository store holds only run-bound records; daemon objects are reserved by unique-name create; runtime objects live in the node ledger [U, Doc ADR-cb table]. **2.2** acquisition is the native reservation (2xx create + post-create check), never a preflight [F, D]. **2.3** no host port is published; `PortBindings` asserted empty for every container [D, L]. **2.4 (rev)** the host backend manages no project databases or ports and makes no I4 claim for them (documented) [Doc]. **2.5** one active attempt per workspace; one controller per attempt (`ctl.lock`); per-attempt temp/socket dirs [U]. **2.6 (rev)** every managed resource is a resource obligation opened before its first `may_execute` and made terminal only by a registered-inspector observation; never an ordinary effect [U, F]. **2.7 (rev)** an expired lease never permits reassignment until the attempt is sealed and no blocking obligation remains; enforced by DB triggers (13.3) [U, F]. **2.8 (rev)** daemon objects carry ≥128-bit nonce names, one create request per name, post-create verification of labels/`CreatedAt`/config; a pre-existing object is `ownership_mismatch`; nonce adoption per §8.6 [F, D]. | 8 |
| US-3 | **3.1** worker env = allowlist (`PATH` from trusted locations, `LANG`, `TZ`, run-owned `HOME`, run temp) + grants; nothing else [D inside]. **3.2** grants only from the trusted caller's API/CLI, declared names only, one source each; reserved names refused [U]. **3.3** no SSH agent, credential helper, git credential config, MCP/cloud config, secret-manager session or host `HOME` content reaches the worker [D, L]. **3.4** `.worktreeinclude` secrets are never copied (provisioning from a commit only) [U]. **3.5** secret-bearing file names in the authorized commit are refused, placeholders allowed; docs: filename checks are not proof [U, Doc]. **3.6** escaping symlinks refused in preparation and handoff [U, D]. **3.7** credential values never appear in argv, logs, traces, the store, exports, container config, daemon metadata, files or diagnostics; stdin bootstrap delivery; worker-output redaction is best effort, not a guarantee [D: grep inspect, fs, store, journal, outputs]. **3.8** limits documented (administrators read anything; granted = exfiltratable; same-user host processes read a host worker's env) [Doc]. **3.9 (rev)** bootstrap + env-only auth verified with a stand-in harness; real unattended Claude Code/Codex auth in a project image verified before WF-009 rollout [D; 8B gate]. | 8; 3.9 8/8B |
| US-4 | **4.1** policies `none`, `run-local`, `allowlist`, `unrestricted` represented and recorded per run [U]. **4.2 (rev)** `none` and `run-local` verified by effective reachability with positive controls; interface listing is supporting only [D, L]. **4.3 (rev)** `run-local` = pod namespace, refused if the self-test fails; never replaced by `unrestricted` [D, L, F]. **4.4** `allowlist` refused [U]. **4.5 (rev)** `unrestricted` only on trusted-development nodes, with explicit authorization, preflight refusal on any positive probe, absence never isolation; refused on autonomous nodes regardless of authorization until WF-008C [U, D]. **4.6** `host` accepts only `unrestricted` (authorized) [U]. **4.7** no run's services reachable from another run's worker; ADR states where not enforced [D, Doc]. **4.8** docs cover cloud-connected harnesses (unavailable on autonomous nodes until WF-008C, §10.4) and dependency installation [Doc]. | 8; 4.4, 4.5 8/8C |
| US-5 | **5.1** non-root, unprivileged, `no-new-privileges`, caps empty, no host namespaces, CPU/memory/PID limits, explicit mounts only (worker profile §9.1) [D, L]. **5.2** no Docker socket/API, host `HOME`, git common dir or WF-007 store reachable inside [D, L]. **5.3 (rev)** image identity = recorded `Id` + build-provenance record (Dockerfile sha256, base image digest, pinned package list, build time, builder node id) as image labels and in a protected provenance file; pulled images also need the pinned digest in `RepoDigests`; WF-008 verifies and never builds or pulls (provisioning is WF-008B); container `.Image` == recorded `Id`; `Config.Volumes` shadowed or refused; `Config.Env` checked; no credentials in the image [U, D]. **5.4 (rev)** daemon trust = explicit endpoint + closure-checked chain + daemon ID/sentinel continuity; no contexts, `DOCKER_*` or CLI [U, F]. **5.5** no Docker option from worker/task/agent content [U]. **5.6** behavioural checks from inside + inspect assertions + cgroup files [D, L]. **5.7** project-image contract documented [Doc]. **5.8 (rev)** Lima runtimes have no host mounts and forward only the socket (static config read + self-test) [L]. | 8; 5.3 8/8B |
| US-6 | **6.1 (rev)** workspace = run-owned volume provisioned by a trusted helper; no common dir, no bind mount [D]. **6.2** handoff contract: bundle + patch + reports, provenance/path/symlink/git-metadata validation, quarantine, nothing after destructive cleanup [D, U]. **6.3 (rev)** required outputs produced without git reading worker configuration and collected before cleanup; otherwise cleanup refuses [D]. **6.4 (rev)** provisioning from an authorized committed revision only, fetched from the control-plane-owned git common directory (never a worktree; alternates refused; unreachable sha → `revision_unreachable`); uncommitted source content excluded; no dirty check or snapshot [U]. **6.5** no worker hooks/scripts/filters/config executed; no merge or push [D canaries]. **6.6 (new)** archive transfers use the exact recorded mount point after a `HEAD` with empty `linkTarget`, the client tar policy both ways, caps; a failed PUT discards the volume [F, D]. | 8 |
| US-7 | **7.1 (rev)** cancellation states recorded through the fenced journal and obligations; after lease expiry only `reconcile_attempt`/recovery acts [U, F]. **7.2 (rev)** host workers in their own session/group; (pid, start time) pairs + canary; macOS unverified remainder blocks cleanup and reassignment [U]. **7.3** cleanup acts only on recorded ids with continuity; foreign/look-alike objects untouched and reported [F, D]. **7.4** cleanup idempotent, complete for any count, never on a truncated list; per-resource outcomes [F, D]. **7.5** crashes during acquisition and cleanup converge (deterministic injection) [U, F]. **7.6 (rev)** no restart policy; no container started in a `daemon_epoch` other than its `creation_daemon_epoch`; unavailable/changed daemon → `unknown`, never verified termination [F, D]. | 8 |
| US-8, US-9 | **8.1** owner-only run dirs; descriptor-based ownership/symlink checks; platform limits documented [U]. **8.2** WF-007's deferred hardening addressed for WF-008 paths only [Doc]. **9.1** per-property control analysis (launch, env, fs, network, cancel); `LaunchSpec`/`ExecutionBackend` (§5.5) beside unchanged WF-005 [Doc ADR-eb]. **9.2** WF-009 contracts documented; no scheduler built [Doc]. **9.3 (rev)** the adapter-never-launches test is a tripwire (detection); prevention rests on backend-owned launch [U]. | 8 |
| US-10 | **10.1** cross-run fs/credential/process/service access fails; **10.2** no read/modify of the WF-007 store or original common dir; **10.3** no Docker socket/API or host metadata inside; **10.4** forced collisions (one repo, two repos) refused; **10.5** missing Docker and every unsupported policy refused distinctly, nothing launched, never reported as verification; **10.6** network verified by connection attempts; **10.7** termination uncertainty and surviving children block release; **10.8** crash convergence without leaks or foreign deletion; **10.9** foreign/look-alike objects untouched; **10.10** required artifacts collected first, else refusal; **10.11** completeness for 0/1/20/21/100+; **10.12** symlink/ownership violations refused; **10.14** explicit tests for unsupported capabilities, ambiguous ownership, interrupted provisioning, handoff failures, cancellation uncertainty [10.1–10.12, 10.14: F, D, L]. **10.13 (rev)** real-Docker suite mandatory in Linux CI (rootless and rootful), fails (never skips) without Docker; macOS Lima checklist per release; provenance recorded; bytecode writing on [D, L]. | 8 |
| US-11 | **11.1** skill/docs distinguish interactive worktrees (unchanged) from unattended isolation; **11.2** guarantees, limits and unsupported capabilities in ADRs, AGENTS, FEATURES, README, PLAN, site, PLUGIN-MIGRATIONS; **11.3** library + CLI shipped, Codex regenerated, Groma mapped, production rigor [11.1–11.3: Doc, CI]. **11.4 (rev)** disk: hard limits (read-only root, tmpfs sizes, tmpfs volumes, log driver `none`) distinguished from monitoring (disk volumes, threshold → cancellation, `disk_quota_exceeded`); no prevention claimed where only monitoring exists [F, D, Doc]. | 8 |
| US-12 | **12.1** whole path runs with no TTY, stdin `/dev/null`, no GUI on Linux CI; every external call bounded [U, D]. **12.2** non-interactive resolver semantics and distinct errors; no fallback [U]. **12.3 (rev)** unavailable, locked, expired, interactive-only and hanging sources tested via injected resolvers (`credential_unavailable`, `_locked`, `_expired`, `_interactive_only`, `_timeout`); no fallback, no launch, no value in output [U]. **12.4** supported harness credentials; self-refreshing file credentials refused [U, Doc]. **12.5 (rev)** isolated backend never depends on Docker Desktop before login; unreachable daemon fails closed; `doctor` reports; boot-started runtime provisioned by WF-008B [U, L]. **12.6** service execution, restart recovery, remote approval gates recorded for WF-009 [Doc]. | 8; 12.5 8/8B; 12.6 9 |
| M1, M2 | **13.1 (new)** WF-007 schema v2: forward-only transactional migration adding §7.1 tables, events, replay handlers, triggers; schema compatibility revalidated inside every write transaction [U]. **13.2 (new)** the §7.2 transition table is enforced by the API and by triggers (graph, immutables, revision, `released` needs an object id, `never_created` never after held, volume `never_created` needs a `barrier_ref`, `retired` needs a retirement row, `open`/`unknown` → `released` only by `removed(id)` citing the journal's 2xx id and setting `object_id` + `ever_held` (a crash after a 201 before `confirm` ends `released`, never `never_created`), no non-tombstone insert on a sealed attempt, no deletes) [U every pair, direct SQL]. **13.3 (new)** gates G1–G5 hold for every writer and alternative transition (claim, attempt insert, complete, administrative end, lease release, recover→ready, resolve(ready), close_run, resolve(run, closed), row deletes) [U API, direct SQL, v1 client]. **13.4 (new)** obligation states change only through a registered inspector's observation, inspected outside write transactions and revalidated at commit (identity, binding, revision, lease or seal); stale → `observation_stale`, no change; no caller-supplied outcome API exists [U, F]. | 8 |
| M1, M9 | **13.5 (new)** recovery discovers obligations of every native run (open, waiting, closed) and task state incl. `needs_human`; reconciles only when authorized; never reopens a run, never mutates a historical run; `inspect_attempt`/`doctor` never mutate [U, F]. **13.6 (new)** migration verified with the released v1 client (`plugin-v2.80.0`) per §13 [U]. **13.7 (new)** historical runs and ordinary-effect semantics unchanged: the full WF-007 suite passes on v2 unmodified (amended 2026-12-07, T2 drift: the existing WF-007 suites pass on v2 with no semantic change; the only edits allowed are schema-version literals (1 → 2), the plan-mandated additions to closed sets in exact-set pins (reason sets such as `resource_unreconciled`; error codes and the ADR error table), and replacing the WF-007 tests' synthetic-v2 migration scaffolding by the real v2, with the v1-only-client role served by the released `plugin-v2.80.0` client; every edit listed in decisions.md) [U]. | 8 |
| M5 (fence) | **14.1 (new)** per-attempt lock/seal/journal; `may_execute` before the first request byte; outcomes never read as proof of the far side; a controller's failed or negative lease read refuses the operation [U, F]. **14.2 (new)** lock identity checks; registration immediately after acquisition; unidentified owner → explicit uncertainty, never replacement, termination or reassignment [U]. **14.3 (new)** role model: a verifier terminates only a verified controller of the same attempt; never a verifier, scheduler or unrelated process; PID/pgid reuse defended; one (role, attempt) per process (`role_conflict`), a dedicated controller process per attempt [U]. **14.4 (new)** bounded holds; deadlines on a sleep-inclusive clock; timeout ordering validated; no elapsed time concludes a Docker mutation; correctness independent of clocks [U injected clocks]. | 8 |
| M5 (quiescence) | **14.5 (new)** settlement per §8.6: nonce adoption, tombstones for containers/networks, removal by id for container-scoped ops, volumes `never_created` only after a barrier, quarantine, tombstones retained until a barrier (§8.7); barrier (b) counts only the canary observed running after the controller was verified dead; a lost tombstone is flagged `tombstone_lost`, pruning is forbidden on WellForge runtimes [F, D, L, Doc]. **14.6 (new)** credentials only inside the bootstrap hold; output streaming outside the lock; no credential byte after release or after a seal [F]. **14.7 (new)** uncertainty is scoped: an `unknown` blocks only its task/run; `quarantined` and tombstones block nothing [U]. | 8 |
| M3, M4 | **15.1 (new)** node identity layers recorded and checked; mismatch refused; reprovisioning never transfers ownership; clone limits documented; a store rolled back without the runs root, or untracked running labelled containers, → `store_corrupted` [U, F]. **15.2 (new)** continuity = daemon ID + endpoint + sentinel + canary `daemon_epoch`; replacement/loss → `unknown` [F, D, L]. **15.3 (new)** runtime retirement per §7.7: administrative authorization, evidence class, durable audit; never authorizes a new attempt, resolves effects or erases exposures; non-interactive remote command; `attested_loss` refused while the recorded daemon is reachable with the same identity, sentinel present or not (§19 C1); administrative cleanup of a retired runtime that answers is never release evidence for a non-retired obligation [U, F]. | 8 |
| M6, M7, S-D4 | **16.1 (new)** closure checks §5.3 (first stage before any import; static second stage in `doctor` and negotiation) detect planted writable components and refuse autonomous runs naming the path; documented as detection, not proof (root of trust = the protected installation) [U planted fixtures, L]. **16.2 (new)** autonomous capability gate in code (§3, §10.4); grants only under `none`/`run-local`; no production bypass; scoped synthetic-credential tests [U, D]. **16.3 (new)** trusted invocation boundary: euid ≠ 0, autonomous euid == service uid and that uid neither admin, console-owning nor the recorded operator (`identity_mismatch`), no listening interface; `scheduler` and unattended entry points refused on trusted-development nodes (`capability_unavailable`); `profile` recorded in bindings and exposures [U]. | 16.1 8/8B; 16.2 8/9/10; 16.3 8 |
| M8 | **17.1 (new)** credential exposure records written before delivery, append-only, discoverable, never discharged by cancellation, retirement or reassignment; no revocation claimed (contracts documented) [U, Doc]. | 8/9/10 |

## 13. WF-007 migration and compatibility (M1)

- **Migration:** `MIGRATIONS = [(1, …), (2, V2)]`, `SCHEMA_VERSION = 2`; one `BEGIN IMMEDIATE`; DDL + triggers +
  `user_version = 2` + `meta.schema_contract` hash; `mid_migration` crash hook rolls back entirely. A v2 client refuses
  a v3 store (`schema_unsupported`).
- **Released v1 client tests** (the `forgerun` tree of `plugin-v2.80.0` checked out into a temp dir, run as a subprocess
  with `python3 -I`):
  1. v1 opens a v1 store and keeps its connection (and its cached prepared statements) open; v2 migrates; v1 then
     attempts claim, complete, `resolve(ready)`, administrative end, `close_run`, `resolve(run, closed)` on
     tasks/runs with blocking obligations → each fails closed (any error) with zero state change, because SQLite
     re-prepares and applies the triggers; v1 `recover` may still resolve attempts (`lost`/`abandoned`, G6) but changes
     no obligation and makes no task claimable (G1/G4) — all verified by v2 replay;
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
`daemon_epoch` change, ID/sentinel change), barriers instead of sleeps, injectable clocks; **D** real Docker in Linux
CI, two mandatory jobs (rootless dockerd as an unprivileged user; rootful), failing if Docker is missing; the reference
image is built in a provisioning step of the job (administrator role, provenance file written), the suite only verifies
it; **L** macOS Lima rootless checklist (Apple Silicon, `--mount-none`) per release; provenance recorded (OS, kernel,
Docker/API version, rootless, storage driver, image Id/digests, Python, SQLite, `PYTHONDONTWRITEBYTECODE` off).

| Invariant | Positive | Negative | Adversarial (deterministic) |
|---|---|---|---|
| I1 | granted name visible in child | ungranted synthetic host vars, HOME, SSH agent, helpers, `~/.docker` absent | grant of reserved/undeclared/malformed names; grant from task content; autonomous grant without verifier / with verifier but `unrestricted` |
| I2 | — | synthetic value absent from argv, inspect, fs, logs, store, journal, exports, errors | resolver failure/timeout/crash mid-delivery; seal during bootstrap; second bootstrap attempt |
| I3 | worker uses its volume | other runs, common dir, store, host HOME unreachable | `/proc`, mounts, socket, `host.docker.internal`, planted symlinks; Lima home bind attempt (L) |
| I4 | concurrent runs isolated | forced name collision, squatted volume → `ownership_mismatch` | two repositories on one daemon; look-alike labels |
| I5 | supported cells launch | every U cell of §3 refused with zero mutating requests (F) | `DOCKER_HOST` env, image swap, planted closure components (U fixtures: writable dir in a library search path, symlinked binary into writable tree, `.pth`, `DYLD_*`) |
| I6 | verified termination releases | unverified termination, macOS host remainder block release | killed client, daemon timeout, `setsid` escapes, delayed start after removal → 404 |
| I7 | cleanup 0/1/20/21/100+ | foreign objects untouched; refuses before outputs | crash mid-cleanup; oversize list → not authoritative |
| I8 | — | every uncertain path reports `unknown`/`termination_unverified`/`cleanup_incomplete` | — |
| I9 | no-TTY runs | missing/locked/expired/interactive-only/hanging sources | resolver never returns → `credential_timeout` |
| I10 | normal fenced path | ops after seal refused before any byte; failed/negative lease read refused with zero requests | stale controller: delayed create/start/credential write after seal; withheld/late/reset/duplicate responses keep `unknown` until settlement; daemon replacement (ID, sentinel, endpoint) → `unknown`; `daemon_epoch` change → no start |

**Decision suites (all deterministic):**

| Suite | Level | Cases |
|---|---|---|
| Nonce adoption | F | uncertain create + exactly one labelled object → `held`; zero → tombstone path; two, or name match with foreign labels → `ownership_mismatch`; truncated list → no conclusion |
| Tombstone races | F, D, L | withheld create + tombstone 201/409; concurrent original vs tombstone; stalled body completed after tombstone → 409; image missing → `tombstone_not_established`; earlier-tombstone 409 disambiguation; network tombstone (`Internal: true`, unattached) 201/409; delayed ops on a removed id → 404; tombstone removed externally (prune) → `tombstone_lost` flagged, nothing blocked or unblocked |
| Volumes | F, D | unknown create + absent → `quarantined`; volume without `may_execute` but an unknown consumer create → `quarantined`; late appearance → removed → `released`; `never_created` only with `barrier_ref` (direct SQL without it aborted) |
| Barriers | F; D (dind SIGKILL vs graceful); L (VM stop, reboot) | `node_boot_session` change alone → barrier; barrier canary (observed running after the controller was verified dead) exits 255 → barrier; daemon restart between the controller's checks and its send (pre-restart canary exits 255, request withheld by the new daemon) → no barrier until the barrier canary exits 255; canary 137 or any other code → no barrier; SIGSTOPped controller without reboot → retained |
| Sleep/wake, clocks | U; L (macOS `CLOCK_MONOTONIC` across sleep) | injected sleep-inclusive jumps across T_v/D_v → verifier stops before sealing/mutating; wall-clock steps change liveness only |
| Locks and process identity | U | holder stopped between flock and registration → `lock_owner_unidentified`, never terminated; SIGKILL in the gap → lock free; unlink/replace `ops.lock` or its directory while held → refusal; recorded pid reused by an unrelated process (injected `procid`) → never signalled; verifier/scheduler never signalled; macOS and pidfd paths; a process registered as controller of A registering as verifier, or for attempt B → `role_conflict`; injected registry where A's controller identity also holds another role/attempt → the verifier never signals it (`lock_owner_unidentified`); `run.py` spawns one controller process per attempt (process spy) |
| Interruption | U, F | crash after `may_execute`, after seal file before `attempt_seals`, mid-settlement → next verifier converges; crash after the create's 201 (journal `ok` + id), before `confirm` → removed by that id → `released` with `object_id`, `ever_held = 1`, never `never_created`, never stuck `open` (container, network; volume with the 201 `CreatedAt`) |
| Human bypass, inspector protocol | U | `resolve(ready)`, admin end, `close_run`, `resolve(run, closed)`, direct SQL, v1 client → refused; no API accepts an outcome; stale revision, wrong node/daemon, controller authority on a sealed attempt, foreign seal id, unregistered or re-registered inspector → rejected |
| Non-open runs | U, F | obligations in `needs_human`, `recovery_required`, `closed` runs reconciled without reopening; historical runs never mutated; DR3 F4 `plan_corrupted` counterexample |
| Retirement | U, F | each insufficient evidence refused; each class audited; claim/ready still refused; exposures and effects untouched; `attested_loss` while the endpoint answers with the matching ID (sentinel present or missing), or the answer is unjudgeable (EACCES/EPERM, timeout, 5xx) → `retirement_refused`; only definite absence (ENOENT/ECONNREFUSED, other daemon ID) plus the required authorization and decommissioning evidence → accepted (§19 C1); `runtime cleanup` on a retired answering runtime removes labelled objects by recorded id / nonce label, journals `admin_cleanup`, changes no obligation; an observation on that runtime for a non-retired obligation → `observation_stale` |
| Node identity | U (injected layers) | copied `node.json` (new inode), other host UUID, other OS install → refused; reprovision leaves old attempts bound; `profile` only from `node.json`; fixtures: `service_uid` in `admin`/`wheel`/`sudo`, owning `/dev/console` or a seat/GUI session, == `operator_uid` → `identity_mismatch`; `scheduler` session and unattended entry point on `trusted_development` → `capability_unavailable`, zero side effects; `profile` recorded in `attempt_bindings` and `credential_exposures` |
| Source acquisition | U | worktree path → common dir used; alternates → refused; source not control-plane-owned → refused; unknown sha → `revision_unreachable`; worker `objects/info/*` and non-object names never copied |
| Image verification | U, F, D | Id / `RepoDigests` / label / provenance-file mismatch → `image_unverified`; no build or pull endpoint ever called (request spy) |
| Disk monitoring | F, D | usage above threshold → cancellation + `disk_quota_exceeded`; `Size` −1 → reported, nothing claimed |
| Archive escapes | F, D, L | `path` through a symlink refused at HEAD; hostile tar entries both ways (links, devices, setuid, `..`, absolute, oversize, entry flood); provisioning tar > 512 MiB refused; partial PUT → new volume |
| Closure | U fixtures, L | first stage: `PYTHON*`/`DYLD_*` in env, writable `sys.path` entry → exit 3 before any forgeworker import (import spy); planted writable component per §5.3 item; static parser on real Mach-O/ELF fixtures; exec spy proves no inspected binary is executed |
| Store rollback | U, F | store restored from a backup while journals remain → `doctor` and negotiation `store_corrupted` naming the journal; labelled running container untracked → runtime refused, accepted after it exits, never deleted; non-tombstone obligation insert on a sealed attempt (API, direct SQL) → `attempt_sealed` |
| v1 client | U | §13 list |

## 15. Risks, residual limitations, capabilities that stay unavailable

**Residual limitations (stated in ADRs and docs, never claimed away):** (1) a compromised control-plane identity can
forge everything; triggers do not stop unrestricted DB access (M1, M2); (2) closure checks are misconfiguration
detection, not proof: a process cannot prove the integrity of an interpreter and libraries it has already loaded; the
root of trust is the protected installation launched by its service definition (WF-008B); static inspection has no
dlopen tracing and no code-signature check (M6); (3) faithful block-level clones of a Linux node/VM or daemon data root,
and store rollbacks including the runs root (§8.9), are undetected; the state-file identity is copyable; macOS hardware
binding detects clones onto other Macs only (M4); (4) a frozen controller keeps tombstones/quarantine until a reboot;
bytes in an untracked fd or a snapshot-restored host can arrive after a barrier (§8.7); (5) daemon-stop barriers depend
on the runtime's exit-255 mapping (FE E12 T5, Docker 29.10.1 only); (6) macOS pid-reuse race between verification and
`kill`; (7) a delayed volume create can leave an empty, unusable orphan with our nonce name (FE E12 T2); (8) WF-008
revokes no credential; external operations outlive containers (M8); (9) host git pack parsing of worker-derived objects
after helper fsck (DR2 F1); pod members share loopback; services are worker-controlled (E11-A3); (10) volumes and daemon
storage are monitored, not capped (E11-A5); (11) Podman, userns-remap, gVisor, Docker < 29 untested; (12) macOS
boot-before-login, service identity under Virtualization.framework, FileVault: UNVERIFIED until WF-008B (§DP); (13) §8.9
UNVERIFIED identity sources: an unavailable layer reports `unverifiable` and the autonomous gate fails closed; (14)
redaction of worker output is best effort (I2); (15) accepted refs are safe to check out only with the hardened git
environment, which is the consumer's responsibility (§9.3); (16) pruned tombstones: detected, not prevented.

**Risks the maintainer accepts by approving** (DR4): closure is detection rooted in a WF-008B install that does not
exist yet; profile labels are administrator-asserted; block clones and store rollbacks; frozen controllers keep
tombstones until reboot; exit-255 mapping verified on Docker 29.10.1 only; no credential revocation; worker-derived git
packs parsed on the host; same-uid compromise on trusted-development nodes; volumes monitored, not capped.

**Risks to this plan (early checks):** trigger performance on large stores (T2 benchmark on 100k rows); macOS
`CLOCK_MONOTONIC` sleep inclusion (T3 first; affects liveness only); hard-stop exit mapping on Lima rootless (T10
L-check before relying on barrier (b)); Lima `share/lima` closure on a service-owned install (8B, reported by
`doctor`); first-stage module set per shipped CPython version (T3).

**Unavailable capabilities** beyond the §1 gates and the U cells of §3:

| Capability | Unavailable until |
|---|---|
| keychain / command credential sources; self-refreshing file credentials | a trusted resolver owning refresh (WF-008B/009) |
| barrier (b) (daemon hard stop) on a runtime | its exit-255 mapping verified (CI / Lima checklist); barrier (a) (reboot) always applies |
| image build/pull by WellForge | never in WF-008 (WF-008B provisioning, §6.1) |
| cross-node migration of attempts | WF-016 |
| amd64-only images on Apple Silicon | Rosetta path verified (not planned) |

## 16. Implementation order (outline for `/wellforge:tasks`)

T1 errors, `clock.py` (sleep-inclusive), `fs.py`, `procid.py` → T2 WF-007 v2: migration, triggers, per-transaction
revalidation, obligations API + inspector registry + commit protocol, gates, reasons, replay, recovery obligation phase;
released-v1-client and direct-SQL suites → T3 first-stage check, `node.py` identity layers + `closure.py` static parser
+ `doctor` (planted fixtures; verify §8.9 UNVERIFIED sources, the macOS clocks and the first-stage module set first) →
T4 `dockerapi.py` + fake Engine API server → T5 `fence.py` (locks, registration, seal, journal, roles, lease read) → T6
`runtime.py` (registration, sentinel, canary `daemon_epoch`, continuity, retirement) → T7 `quiesce.py` (nonce adoption,
tombstones, barriers) + `inspector.py` + `reconcile.py` → T8 `policy.py` + `authz.py` gate → T9 `credentials.py` +
bootstrap + redaction + image definition and `images.py` verification (no build command) → T10 `workspace.py`
(source acquisition), `tarpolicy.py`, helpers, disk monitoring → T11 `handoff.py` + quarantine registry → T12 backends
(base §5.5, host, container: worker profile, pod, services) → T13 cancel, cleanup, `run.py`, CLI → T14 Linux CI jobs
(rootless, rootful) + Lima checklist → T15 ADR rewrites (7 + candidates below), docs (AGENTS, FEATURES, README, PLAN,
site, PLUGIN-MIGRATIONS, worktree-isolation skill) → T16 distribution (Codex generator), Groma `worker-isolation`
container → T17 closing (QE, owasp-reviewer, provenance).

## 17. Security

**Security-sensitive: YES** — the feature is a security boundary (credentials, isolation, external calls to the Docker
daemon, artifact ingestion, a DB-contract change). The orchestrator schedules an `owasp-reviewer` pass in parallel with
QE, escalated to the frontier tier. Surfaces: `dockerapi.py` (request construction, response parsing), `tarpolicy.py` +
`handoff.py` (untrusted tar and git data), `workspace.py` (source acquisition), `credentials.py` + `bootstrap.py`
(delivery, redaction, errors), `forge-worker.py` first stage + `closure.py` (path and loader resolution), `images.py`,
`fence.py`/`procid.py` (signals, lock identity), WF-007 v2 triggers and the inspector commit protocol, `authz.py` gate,
CLI argument handling.

## 18. ADR candidates

Rewrite the bodies of all seven existing ADRs to this plan: ADR-ob (`quarantined`/`retired`, volume `never_created`
only with a barrier, triggers, inspector); ADR-fence (registration gap, roles, refusing lease read, clocks, nonce
adoption, container/network tombstones, barriers (a)/(b), the epoch terms); ADR-cb (archive/network/df endpoints,
worker profile, image verification only, autonomous refusal of `unrestricted`); ADR-ws (common-dir source, archive
transfer, tar policy, caps, quarantine registry, consumer checkout hygiene); ADR-cred (gate condition (c) and the
cloud-harness consequence, exposures, `PR_SET_DUMPABLE`, name regex, best-effort redaction); ADR-dep (identity layers,
`node.json` `profile`, protected installation as root of trust, S-D3 operator rule); ADR-eb (§5.5, handle rule,
`identity_mismatch`); each also takes the DR4 amendments it covers. New ADRs (`adr-writer`, one each):

| Path | Decision | Rejected alternative |
|---|---|---|
| `docs/adr/20261207-obligation-gates-in-sqlite.md` | gates + lifecycle as triggers, per-transaction schema check | API-only gates (bypassed by a pre-migration v1 client, DR3 F4 PROVEN) |
| `docs/adr/20261207-inspector-callback-verification.md` | registered in-process inspector, commit revalidation | caller-supplied outcomes (forgeable data, DR3 F4) |
| `docs/adr/20261207-tombstone-quiescence-and-barriers.md` | nonce adoption, tombstones, removal by id, quarantine, barrier = reboot, or dead controller + exit 255 of the canary observed running after its death | elapsed-time settle window (false `never_created` after sleep, DR3 F3); graceful-stop exit codes as barriers (drain window, FE E12 T5) |
| `docs/adr/20261207-runtime-retirement.md` | `retired` with evidence classes and audit | human/time-based release; unavailability read as decommissioning |
| `docs/adr/20261207-node-identity-layers.md` | layered binding, reprovision never transfers | machine-id-only identity (copyable); central identity service/TPM (scope freeze) |
| `docs/adr/20261207-autonomous-capability-gate.md` | profile from `node.json`; verifier necessary not sufficient; grants only under `none`/`run-local`; `unrestricted` refused | caller authorization flag as sufficient (S-D4; DR3 F2); grants under `unrestricted` for cloud harnesses before WF-008C |
| `docs/adr/20261207-protected-standalone-python.md` | protected standalone interpreter launched by the service definition as root of trust; first-stage + static closure checks as detection | self-verification presented as proof; Homebrew Python in an operator-writable prefix (DR3 F1 PROVEN); running `otool`/`ldd` on unverified binaries |

Glossary candidates (no `.claude/context/glossary.md` exists): resource obligation, blocking obligation, seal,
`may_execute`, nonce adoption, tombstone, barrier, `node_boot_session`, `daemon_epoch`, `creation_daemon_epoch`, waiting
run, historical run, quarantine (resource), runtime retirement, node binding, control-plane identity, worker profile.

## 19. Amendments — checkpoint-1 remediation round 1 (approved by the maintainer 2026-12-08)

Normative; where earlier text conflicts, this section wins. Source: maintainer decision on the checkpoint-1 QE
(`qe-report-checkpoint1-r0.md`) and security review (`security-report-checkpoint1-r0.md`). Remediation round 1 of 2.

- **A1 Docker endpoint verification.** Endpoint and peer verification are mandatory in the trusted connection path:
  resolved socket path, ownership, permissions, parent directories, peer identity (`LOCAL_PEERCRED` / `SO_PEERCRED`)
  and daemon continuity, bound to the actual connection used for Docker operations. Trusted local proxies (Docker
  Desktop, Lima) are an explicit, recorded peer allowlist, not "root or the daemon". Unverifiable or inconsistent
  endpoints are refused; required continuity checks are never silently skipped. (Linux rootful 0660 socket exception: §19.2.)
- **A2 One sealing protocol.** For attempts with managed-resource obligations there is one authoritative fenced sealing
  protocol (seal file under `ops.lock`, then the WF-007 seal row). Database-side recovery (`recover`,
  store `reconcile_attempt`) identifies attempts requiring worker reconciliation and never seals them itself; the
  worker `reconcile_attempt` performs the fenced reconciliation and establishes the sealing evidence. Historical runs and
  ordinary external effects without managed-resource obligations keep their WF-007 behavior. Crashes between
  fence-journal and SQLite updates are tested. WF-009 must be able to invoke this reconciliation automatically under its
  future authorization contract, without physical human presence.
- **A3 Lease semantics.** Leases are re-read inside the state-transition transaction; a lease without an expiration is
  active; missing or incomplete lease evidence never authorizes reassignment.
- **A4 Low findings.** All nine are corrected. The SQLite replacement bypass and a skipped daemon-continuity check are
  invariant violations: triggers must hold against `INSERT OR REPLACE`, `UPDATE OR REPLACE`, UPSERT and legacy
  connections with `recursive_triggers` off (the released v1 client, including connections opened before migration),
  without relying on connection-local PRAGMAs. Oversized journals never truncate safety-critical decision inputs;
  failures are isolated to the affected attempt where possible. Protocol digit fields use explicit ASCII validation.
- **B1 macOS boot identity.** The boot UUID is the authoritative boot-session identity; boot time is diagnostic only and
  never establishes a new boot epoch; regression coverage for system-clock changes without a reboot.
- **B2 Duplicate network names.** The 409 duplicate-name capability check is mandatory at worker-backend initialization
  (implemented in T8/T13), verified against the actual daemon, with tracked temporary resources, fencing and verified
  cleanup; unsupported behavior is refused.
- **C1 Attested loss.** Refused while the recorded daemon is reachable with the same identity, even with the sentinel
  missing. Permission denied, timeout, socket unavailability, missing sentinel and identity mismatch never independently
  establish permanent loss; the approved administrative authorization and decommissioning evidence remain required;
  retirement stays distinct from verified resource termination.
- **C2 Unused tombstones.** New terminal state `unused` for tombstone obligations, reached only with evidence that the
  tombstone was not acquired and cannot materialize through an outstanding operation; identity and audit history are
  preserved; it is not `removed` and erases no other obligation.
- **C3 Public journal API.** A minimal public fence journal operation replaces private-method use; it preserves event
  validation, attempt identity, fencing, ownership checks and transition restrictions, and cannot fabricate
  security-sensitive events.
- **Implementation record (r1 part A, efe06e6; descriptive, within the approvals above).** §7.1 kind/state CHECKs and §7.2
  include `unused` (tombstone only; `open`/`unknown` → `unused`, never from `held`). Evidence finding
  `tombstone_unused` (verifier, reconcile mode) with closed `basis` ∈ {`create_refused_name_taken`, `create_never_sent`},
  `guarded`, `journal_pos`, `operations_concluded: true`, and `conflicting_id` (= the guarded obligation's `object_id`,
  guarded `held`/`released`) for the first basis; guarded `never_created`/`released` for the second. §7.3 adds triggers
  `ob_unused`, `ob_unused_evidence`, `ob_unused_guard` and BEFORE INSERT/UPDATE replacement guards on the five v2 tables
  and on obligation-carrying `tasks`/`attempts`/`runs` rows (abort code `conflict`). Store `reconcile_attempt` and
  `recover(reconcile_resources=True)` return a read-only `requires_worker_reconciliation` report; the lease rule is
  `lifecycle.lease_active` (NULL expiry or no evidence on a claimed/running task = active).
- **Residual limitations recorded by remediation r1 part B (58966bf; extends §15).** Volume DELETE has no conditional
  form: labels are re-read immediately before the DELETE, a swap in that window remains. `killpg` takes a number: with a
  pidfd the window is two syscalls, without one (macOS) it runs from the identity re-read to `killpg`. Peer identity:
  the kernel uid is authoritative, pid/exe best-effort; a uid-only allowlist entry trusts any process of that uid; the
  connect-by-path TOCTOU is closed by kernel peer credentials plus before/after socket identity. The registry's
  unreadable-journal exclusion trusts mtime (a same-uid actor can forge journals anyway). A crash between a tombstone
  create's `may_execute` and its outcome leaves that tombstone `open` forever (non-blocking), never wrongly `unused`.
  The seal step's lease read (under `ops.lock`) and the `attempt_seals` insert are separate transactions. An externally
  grown own-attempt journal fails explicitly (`too_large`), nothing is truncated. Not verified on real runtimes: Lima's
  forwarded socket peer, a rootful Linux `dockerd` peer (CI smoke), real-daemon canary 255/137.

### 19.1 Remediation round 2 of 2 (approved by the maintainer 2026-12-08; final round for checkpoint 1)

- **C1 clarification.** Socket unavailability (ENOENT/ECONNREFUSED) or another daemon ID only makes the endpoint
  "not answering"; it never independently establishes permanent loss. `attested_loss` additionally requires the
  administrative authorization and the decommissioning evidence of §7.7.
- **Active-lease takeover (`take_over_active_lease`).** Refused by default. Allowed only with explicit authorization
  from a trusted caller (§5.1); the override is recorded in the seal file and the journal anchor. Fencing, verified
  controller termination and resource reconciliation remain required. Takeover authorization never permits immediate
  reassignment of the attempt, and ordinary recovery never falls back to takeover automatically. WF-009/WF-010 provide
  the authorization mechanism.
- **Scope of round 2:** N1 (an unreadable journal always blocks the affected attempt; no mtime-based exclusion), N2
  (the `tombstone_unused` proof is re-read under `ops.lock`), N3 (REPLACE/UPSERT-replacement protection for the
  WF-007 v1 tables, historical runs and terminal attempts, preserving supported legacy client behavior incl.
  legitimate UPSERT; existing WF-007 tests unchanged), N4 (`unused` only when the guarded obligation is `released` or
  `never_created`), N5 (secret-shape screening of the `declared_revocation` reference). Deferred: `journal_event`
  semantic checks, strict-chunk private-method test, QE gaps Q1/Q2, raw text in `runtime._observe`, mode-0660 socket.
- **Residual (§15).** One unexplained ~36-minute hang of the dockerapi suite under heavy parallel load during r1
  (blocked socket read), not reproduced in ~1000 runs nor by QE; a 900 s watchdog dumps all threads if it recurs.

### 19.2 F-1 amendment (approved 2026-12-09)

A rootful `dockerd` creates its socket `root:docker` 0660, which A1's owner-only rule refused (T14 finding F-1). A1 stays
the default; one narrow exception is added for the **Linux rootful profile only**. A group-writable socket is accepted
only when **all** hold, each refusal being `fs_unsafe_path` with its own `reason`:

1. the socket is owned by uid 0 (`group_owner`) and its mode is exactly 0660 (`group_mode`; any other-writable mode is
   `mode`), on Linux (`group_unsupported`: a macOS ACL is not inspected, so the trusted-group path is simply unavailable there);
2. its gid equals the **trusted group recorded in the protected node `EndpointPolicy`** (`trusted_group = {gid, uids}`,
   persisted in `runtime.json` next to `peers`; none configured means 0600-only, as before) (`group_mismatch`);
3. no POSIX ACL (`system.posix_acl_access|default` xattr; unreadable xattrs refuse) (`acl`);
4. **every principal with effective access belongs to the TCB**: the group's member set from the group database
   (supplementary `gr_mem` plus accounts whose primary gid is that gid) is a subset of `trusted_group.uids`, the uids an
   administrator recorded (`group_member`); an unreadable or inconsistent database (gid unknown, unknown member) refuses
   (`group_db`). Limit: `getpwall` sees what NSS enumerates; a directory service that hides accounts is outside the check;
5. the connected peer, read from the kernel on that very connection, is uid 0 (`peer_uid_not_root`), on top of the
   existing peer allowlist.

Nothing chmods a socket and the control plane never runs as root. Docker group membership is root-equivalent: the
recorded TCB is the accepted trust boundary. Persistent, non-interactive socket provisioning for rootless and Lima remains
WF-008B. Tests: unit (base, dockerapi, runtime suites) and the rootful CI job, which records the socket's group and
{root, runner uid} as the TCB.

> **§19.3 evidence note (2026-12-09, appended; the approved text above is unchanged).** The exit-255 hard-stop mapping stated as "verified on Docker 29.10.1 only" is observed on Docker 29.10.1 (rootless) and 28.0.4 (rootful), CI run 48285329759 on a6bb2fb.

> **§19.4 T17 fix note (2026-12-09, appended; the approved text above is unchanged).** Final QE and security review found that `reconcile` and `cancel` skipped the §5.1 trusted-invocation check (D1/S-1) and that `node.provision(replace=True)` let the service identity of an autonomous node change its profile or uid (D2/S-2). Fixed in code: `node.gate` (the check the administrative commands use) now runs in `run.reconcile` and `run.request_cancel` (`cancel` takes `--state-dir`); reprovisioning an existing `autonomous_isolated` node refuses a change of `profile`, `service_uid` or `operator_uid`. Such changes are WF-008B provisioning actions outside the service identity.

> **§19.5 preflight answer amendment (approved 2026-12-09, appended; the approved text above is unchanged).** The `unrestricted` preflight (§11) treats as an answer (a hit, refusing with `unrestricted_unsafe_host`) only a successful TCP connection (or an HTTP response where a probe speaks HTTP). A refusal (RST) and a timeout, unreachable or unresolved destination are not hits, and are never interpreted as proof of network isolation: they are recorded as observations in the preflight detail. An unexpected probe failure (an unclassified error, a malformed or missing report, a missing probe) stays explicit (`unverifiable`). This applies only to authorized `unrestricted` execution on the trusted-development profile. The `none`/`run-local` forbidden-destination judging is unchanged (a refusal still counts as reaching the destination there), and autonomous `unrestricted` stays refused (`capability_unavailable`, `unrestricted_on_autonomous`) until the controlled-egress requirements of WF-008C are satisfied. Reason: on Docker Desktop and any host that does not listen on the probed ports, the gateway and `host.docker.internal` answer with a refusal, which made the cell unpassable.

> **WF-009 amendment note (2026-12-11, appended; the approved text above is unchanged).** WF-009 (`specs/20261211-headless-runner`, plan §9 and §17) amends WF-008A in four places, each with tests (`forgeworker-runner-session.test.py`):
> - **A1, the `runner` session.** `node.check_invocation` / `authz.check_session` accept `session="runner"` only on a `trusted_development` node, attended (`unattended=False`) and with euid ≠ 0. On an autonomous node it is refused (`capability_unavailable`, `runner_on_autonomous`); with `unattended=True` it is refused on every profile (`capability_unavailable`, `runner_unattended`). `scheduler` and `controller` are unchanged.
> - **A2, `LaunchSpec.harness_config`** (`CLAUDE_CONFIG_DIR` or `CODEX_HOME`, path), host backend only. The path must be absolute, an existing non-symlink directory owned by the euid with mode exactly 0700, strictly inside the request's owner-only `harness_config_root`, and neither equal to nor inside the operator's real `~/.claude` or `~/.codex` (home from the password database, never `$HOME`); otherwise `fs_unsafe_path` (`harness_config_*`). The container backend refuses it (`capability_unavailable`, `harness_config_host_only`). The name and path are reported as a launch fact; neither is a secret. The grant denylist is unchanged: both names still cannot be grants.
> - **A3, `RunRequest.lease_s`** (optional, `3·(T_boot+T_op) ≤ lease_s ≤ 14400`), forwarded to the controller's `Timeouts(lease=lease_s)`, so `check_budget` accepts `timeout_s` up to it. Without it the default 180 s lease applies as before.
> - **A4, head and tail output retention.** Over `OUTPUT_MAX`, both backends keep the first and the last half of the budget around one marker line (`[wellforge: output truncated: N bytes omitted]`), with redaction applied to both parts. Output under the cap is unchanged.
>
> The `runner` session is **trusted automated execution on a trusted-development node**: the operator starts it under the operator's uid. It is **not** protected autonomous operation, which still needs WF-008B and WF-008C. **None of A1–A4 widens a refusal**: every request refused before is still refused, and with none of the new fields set every check is what it was.
