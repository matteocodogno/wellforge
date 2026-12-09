# 20261207 — Reference Deployment: Two Node Profiles, a Protected Control-Plane Identity, and Verified Closure for macOS (Lima) and Linux Hosts

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainers (WF-008 owner; the maintainer set decisions M1–M9 on 2026-12-07, see History)  
**Project:** wellforge (WF-008 workspace and credential isolation, `specs/20261207-workspace-isolation/`)

---

## Context

Citations of the form `plan.md §N` refer to `specs/20261207-workspace-isolation/plan.md`, section N. Line numbers are not cited. `M1`–`M9` are the maintainer's binding decisions, defined in the plan's header. Mac Studio and Mac mini (Apple silicon) are first-class autonomous targets, and Linux hosts are the second reference (`plan.md §4`). WF-008 lets unattended workers run model-generated actions on these nodes with no human present. Every guarantee in the matrix (`plan.md §3`) holds only while the control plane, the credential resolver, the WF-007 store and the container runtime sit outside the workers' reach. The plan therefore fixes the trusted computing base explicitly: the control-plane identity and every process running as it, the files of the protected installation, the host administrator, the kernel, and the Docker daemon behind the validated endpoint (`plan.md §2`). WF-008 checks and fails closed; WF-008B provisions the state those checks require (`plan.md §4`).

## Decision

We will ship two node profiles and one reference per platform. A node's profile is a property read from its protected node configuration (`node.json`, field `profile`), never a request parameter (`plan.md §3`, `plan.md §8.9`).

- **Trusted development** is the operator's own account with the `host` backend and/or a local container runtime, including Docker Desktop. It makes no isolation claim against same-uid host processes (`plan.md §3`, labelled `trusted_development`). The `scheduler` role and every unattended entry point are refused on these nodes (`capability_unavailable`, `plan.md §5.1`).
- **Autonomous isolated** is the only profile for unattended untrusted workers. A node qualifies only when the closure (§3 below), the identity (§2), the runtime self-test and the node identity (§5) pass, and WF-008B has provisioned the node (`plan.md §1`).

WF-008 delivers the checks, the fail-closed refusals and `doctor`. WF-008B delivers the service identity, the protected installation including standalone Python and its service definition, the runtime installation and boot autostart, node provisioning, non-interactive machine credentials, boot recovery and real unattended harness verification. WF-008C delivers controlled egress. WF-009 delivers the scheduler, the operator request channel and service installation. WF-010 delivers policy, approval and credential governance. WF-016 delivers cross-node migration and fleet coordination (`plan.md §1`).

### 1. Production enablement gates (`plan.md §1`)

A capability is enabled in code only when its gate is met. Until then it is refused, with `capability_unavailable` where the plan names that code (`plan.md §3`, `plan.md §5.4`).

| Profile | Gate (all required) |
|---|---|
| Autonomous isolated, offline (no grants; `none` or `run-local`) | WF-008 acceptance criteria pass (Linux CI rootless and rootful, macOS Lima checklist); node provisioned by WF-008B; first-stage and `doctor` closure checks pass on the node |
| Autonomous isolated with grants | the above, plus (a) a registered authorization verifier (WF-009/WF-010) approving each grant, (b) prerequisites verified at negotiation (closure checks, identity, runtime continuity, self-test), (c) the run's policy is `none` or `run-local` with its enforcement self-test passed (M7, `plan.md §10.4`) |
| Autonomous cloud-connected (harness needing model-API egress and its API credential) | **unavailable in WF-008**: grants are allowed only under `none` or `run-local`, which give no model egress, and `unrestricted` never qualifies (M7). A grant under any other policy is refused with `network_policy_unsupported` (`allowlist`) or `capability_unavailable` (`unrestricted`, autonomous gate). Enabled only when WF-008C adds an enforced controlled-egress policy value, verified, and extends condition (c) to allow grants under it |
| macOS autonomous declared production-ready | the above, plus WF-009 service installation, unattended boot recovery and real-harness verification (`plan.md §1`, `plan.md §4`) |

### 2. Control-plane identity and trusted invocation (`plan.md §2`, `plan.md §4`, `plan.md §5.1`)

- **macOS:** the control plane runs as `_wellforge`, a non-admin identity with no GUI session. WF-008B creates it. WF-008 checks that the effective uid equals the configured uid and refuses euid 0.
- **Linux:** the control plane runs as a system user with linger enabled. The same euid check applies.
- The trusted caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0. On autonomous nodes they refuse unless the euid equals the configured service uid, and that refusal is `identity_mismatch`. They also refuse with `identity_mismatch` when the service uid is in an admin group (`admin`, `wheel`, `sudo`, gid 0), owns a console or GUI session, or equals the recorded `operator_uid`; unreadable session state is `unverifiable`, which fails the gate. `host_not_trusted` is the separate refusal for the missing `trusted_host=True` flag. No listening socket, spool or privileged interface is exposed.
- Caller-side authorization records (`authorized_by`, scope, time) are recorded as evidence, never as proof (`plan.md §5.1`).
- The host administrator is in the trusted computing base and out of scope (`plan.md §2`). The plan makes no isolation claim against an administrator account.
- A compromised control-plane identity can write the store, the journals and the inspector directly. No claim is made against it (`plan.md §2`).
- Rootful Docker, with the service user in the `docker` group, is accepted only on a dedicated host and is recorded as root-equivalent (`plan.md §4`).

**Operator identity (S-D3, `plan.md §4`).** Trusted interactive execution stays available. On autonomous nodes, untrusted host work never runs under an administrator or the control-plane identity. An operator who remains an administrator never passes that privilege to untrusted execution. A non-admin operator is preferred on dedicated machines and needs no access to the privileged Docker socket. A dedicated VM is an equivalent separation. `doctor` reports the operator's admin status.

### 3. Verified closure: first stage and second stage (`plan.md §5.3`, `plan.md §1`, `plan.md §4`)

**Root of trust.** A process cannot prove the integrity of an interpreter and libraries it has already loaded. Every check below is **misconfiguration detection, not proof**. Integrity rests on the protected installation (WF-008B; root- or service-owned, not modifiable by untrusted principals), launched by its service definition with an absolute interpreter path, `-I -S`, and an empty constructed environment.

**First stage.** Runs before any forgeworker or forgerun import, in `forge-worker.py` and in every service entry point. It uses only built-in modules already loaded at start-up: `sys` and `posix`. Under `-S`, `os` and `stat` are not yet imported (observed on CPython 3.9.6 and 3.13.18), so it uses `posix.lstat`, `posix.environ` and literal mode bits. It checks:

- the isolated and no-site flags are set;
- no `PYTHON*`, `DYLD_*` or `LD_*` is in the environment;
- `sys.executable`, every `sys.path` entry and the package directory pass the ownership rule of second-stage item 1, up to `/`.

Only then is the package directory put on `sys.path`. A failure exits with code 3 and `closure_unverified` naming the path, and nothing else is imported.

**Second stage** (`doctor` and every autonomous negotiation). It is read-only and **never executes an inspected binary**.

1. **Paths.** The `realpath` and the full parent chain of every trusted path are root- or service-owned, not group- or other-writable, with ACLs refused.
2. **Interpreter.** The interpreter equals the path recorded in `node.json`; `sys.prefix`, the stdlib, `lib-dynload` and every module file in `sys.modules` after import are verified. No `pyvenv.cfg` redirection is honoured and no `.pth` is processed.
3. **Native libraries by static load-command inspection** (M6). The inspector uses its own stdlib parser and executes nothing. For Mach-O it reads `LC_LOAD_DYLIB`, `LC_LOAD_WEAK_DYLIB`, `LC_REEXPORT_DYLIB` and `LC_RPATH` with `@rpath`, `@loader_path` and `@executable_path`. For ELF it reads `DT_NEEDED`, `DT_RUNPATH`, `DT_RPATH` and the loader's default directories. It checks every resolved library and every directory earlier in its search order. Libraries in the macOS dyld shared cache or the sealed system volume are accepted as OS.
4. **Git.** The git binary and its libraries are checked per item 3. Its exec-path tree (`libexec/git-core`, `git-upload-pack`) is checked at the path recorded for the protected installation. It is never discovered by running git, and WF-008 runs git only after this stage has passed.
5. **Loader and runtime configuration.** No `DYLD_*`, `LD_*` or `PYTHON*`. Git system configuration is honoured only as `GIT_CONFIG_NOSYSTEM=1`.
6. **Virtualisation.** `limactl`, `share/lima`, the Lima instance configuration (`mounts: []`, port forwards limited to the socket) and the Lima home chain are checked. On Linux, the rootless dockerd and rootlesskit binaries and unit files are checked where readable.
7. **Daemon socket and state.** The Docker socket path and its parents, the runs root, the node state directory, the image provenance files (`plan.md §6.1`), and the repository `.git` including the WF-007 store are checked.
8. **Store rollback.** `doctor` and every negotiation refuse (`store_corrupted`) when an `ops.journal` names an attempt or obligation the store lacks, and refuse new attempts on a runtime while untracked WellForge-labelled running containers exist on it; nothing is deleted (`plan.md §8.9`).

No dlopen tracing and no code-signature validation are performed (`plan.md §15`). WF-008 ships the checks and `doctor`. Making them pass is WF-008B.

### 4. Deployment responsibility matrix (`plan.md §4`)

WF-008 checks and fails closed. WF-008B provisions. A check that cannot run without interaction or root reports `unverifiable` and fails the autonomous gate (M6).

| Item | macOS Lima rootless (autonomous reference) | Linux rootless (autonomous reference) | Linux rootful, dedicated host (accepted, root-equivalent) | Docker Desktop (dev only) | `host` backend (dev only) |
|---|---|---|---|---|---|
| Control-plane identity | 008B: `_wellforge`, non-admin, no GUI. 008: euid == configured uid, refuses root; admin, console and `operator_uid` refusals (`identity_mismatch`) | 008B: system user with linger. 008: same | 008B: user in `docker` group. 008: same, labelled "root-equivalent" | none (operator) | none (operator) |
| Protected install and standalone Python | 008B installs (root- or service-owned) and launches it by its service definition (absolute interpreter, `-I -S`, empty environment). 008: first stage and closure detection (§3) | same | same | not required | not required |
| Runtime install and profile | 008B: Lima ≥ 2.2, `vz`, `--mount-none`, socket-only forward. 008: static read of instance config and self-test (AC 5.8) | 008B: rootless dockerd, cgroup delegation. 008: self-test, limits from cgroup files | 008B: dockerd. 008: self-test | 008: endpoint and ID check only | n/a |
| Boot start | 008B: Lima `autostart --condition=boot --user` (UNVERIFIED) | 008B: systemd user unit with linger | 008B: systemd | not before login | n/a |
| Node identity files | 008B creates `node.json` (including `profile`). 008 verifies the layers of §5 | 008B also copies the DMI uuid to a root-owned readable file. 008 verifies | same | 008 creates (dev) | 008 creates (dev) |
| Runtime registration (sentinel, canary) | 008: `forge-worker runtime register` (non-interactive) | same | same | same | n/a |
| Worker images (build or pull, and provenance record) | 008B or administrator, any tool. 008: verify only (`plan.md §6.1`) | same | same | operator builds; 008 verifies | n/a |
| Closure and capability `doctor` | 008 | 008 | 008 | 008 (reported, not gating) | 008 (reported) |
| Machine credentials | 008B (no Keychain unlock). 008: `env` and `fd` only | 008B. 008: same | same | operator `env` or `fd` | operator `env` or `fd` |
| Authorization verifier | WF-009/010 registers. 008: registry and gate | same | same | not required | not required |
| Controlled egress | WF-008C | WF-008C | WF-008C | n/a | n/a |

Sources for the rows: `plan.md §4`, `plan.md §8.9` (node layers), `plan.md §5.3` (closure), `plan.md §3` (backend and policy cells).

### 5. Node identity layers as they affect deployment (M4, `plan.md §8.9`)

| Layer | macOS (native control plane) | Linux | Copyable? |
|---|---|---|---|
| Node UUID | random, `node.json` in the protected state directory | same | yes (file) |
| State-file identity | (dev, ino, birthtime) of `node.json`, recorded at provisioning. Detects file-level copies (Migration Assistant, Time Machine, rsync) | (dev, ino) | a block-level clone of the state file is not detected |
| Physical host | IOPlatformUUID (`ioreg`, read-only) | DMI `product_uuid`, copied by 008B into a root-owned readable file. Absent → `unverifiable` | VM-assigned on Linux VMs |
| OS installation | APFS volume UUID of `/` (read-only query; tool choice UNVERIFIED, T3) | `/etc/machine-id` (copyable) | yes on Linux |
| `node_boot_session` | `kern.bootsessionuuid` only (`kern.boottime` is diagnostic and never establishes a boot epoch; plan 19 B1) | `/proc/sys/kernel/random/boot_id` | no |
| Virtual machine (Lima) | instance disk identity (dev, ino under `LIMA_HOME`) bound to the host layer | n/a | block clone keeps it |
| Daemon | daemon ID, endpoint and per-runtime sentinel volume nonce | same | data-root clone keeps all three |
| `daemon_epoch` | id of the running epoch canary (started, `sleep`, no restart policy, runtime-ledger object) | same | — |

- **`node.json`** (protected; written by WF-008B on autonomous nodes and by WF-008 on trusted-development nodes, where `forge-worker node provision` creates it once) holds: `node_uuid`; `profile` (`trusted_development` or `autonomous_isolated`), which is the only source of the §3 profile; `service_uid`; `operator_uid` (§2); the recorded identity layers above; the absolute interpreter, git and exec-path tree paths of the protected installation; and the registered runtimes (`plan.md §8.9`, `plan.md §5.3`).
- **Binding check.** Before every operation and every recovery, node UUID, state-file identity, physical host and OS installation must match `node.json` and the attempt binding. A mismatch yields `node_identity_mismatch`, and all WF-008 operations are refused. An attempt bound to another node UUID yields `wrong_node` (`plan.md §8.9`).
- **`node_boot_session`.** A change is not a mismatch. It is a barrier (`plan.md §8.7`, barrier (a)), because all node processes ended.
- **Reprovisioning.** `forge-worker node reprovision --authorized-by` creates a new node UUID and binding. It never transfers attempts or obligations. Those bound to the old binding can only be retired (`plan.md §7.7`). On an existing `autonomous_isolated` node it keeps the profile, `service_uid` and `operator_uid`: changing any of them (`capability_unavailable/autonomous_profile_downgrade`, `identity_mismatch/autonomous_identity_change`) is a WF-008B provisioning action outside the service identity. `reconcile` and `cancel` run the same trusted-invocation check as the administrative commands.
- **Continuity.** Same daemon ID, endpoint and sentinel nonce is continuity. A running recorded canary means the same `daemon_epoch`. An exited canary is a `daemon_epoch` change, soft or hard (`plan.md §8.9`, `plan.md §8.7`). Sentinel missing or different, ID or endpoint changed, or daemon unavailable yields `continuity_lost`. Every affected obligation becomes or stays `unknown` and is never released (`plan.md §8.9`).
- **Limits (stated, M4).** A faithful block-level clone of a Linux node or VM, or of a daemon data root after the sentinel existed, is not distinguishable. A store rolled back from a backup is **detected** (`store_corrupted`, §3 item 8) when an `ops.journal` names an attempt or obligation the store lacks; a rollback that includes the runs root is undetected. macOS hardware binding detects clones onto other Macs only (`plan.md §8.9`, `plan.md §15`).
- **Unverifiable layers.** A layer whose source is UNVERIFIED on the platform reports `unverifiable`, and the autonomous gate fails closed (`plan.md §15`).
- Two Macs are two nodes, each with its own store and runtime. Nodes share no store (`plan.md §8.9`).

### 6. Trusted path to the daemon (`plan.md §6`, `plan.md §5.3`)

The control plane speaks the Docker Engine API directly over an explicit socket path. That path is validated by the closure check (§3, item 7). The client executes no Docker CLI, no CLI plugin, no context and no CLI configuration, and it reads no `DOCKER_*` variable. It uses `http.client` over `AF_UNIX`. Requests carry the pinned prefix `/v1.43/`. The daemon must report `ApiVersion ≥ 1.43` and `MinAPIVersion ≤ 1.43`, and a duplicate network name must return 409. Otherwise the result is `backend_unavailable` (`plan.md §6`). Docker Desktop is reached only for endpoint and ID checks and is never trusted for the autonomous profile (`plan.md §4`).

### 7. Runtime continuity and restart (`plan.md §8.7`, `plan.md §8.9`)

A runtime that is not running yields `continuity_lost` on operations that require it. Restarts are not inferred from the daemon ID alone. The sentinel and the epoch canary decide continuity:

- A **daemon restart** changes `daemon_epoch` (the canary exits). Starts are refused with `epoch_changed` for any container whose `creation_daemon_epoch` differs. No container created in an earlier epoch is ever started; it is removed instead (`plan.md §8.9`).
- A **hard** daemon stop is barrier input only together with a dead issuing controller, and only when the runtime's exit mapping is verified: the **barrier canary** (the epoch canary the verifier observes running after it has verified the controller dead; journaled `barrier.canary`) must exit with 255, observed from a later daemon process (`plan.md §8.7`, barrier (b)). A soft stop, or any other canary exit code, is not a barrier.
- A **node reboot** (`node_boot_session` change) is a barrier on its own (`plan.md §8.7`, barrier (a)).

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a boundary is trusted on the strength of a name, a location or a principal's label, while the code or data that actually runs is reached through a path the check does not cover. The check passes on what it inspects (the owner of a named path, the mode of a socket, the existence of an account, the presence of a VM), and what executes sits behind that path: behind a symlink, inside an extension directory the trusted tool scans on its own, in a binary under a prefix a less-trusted principal can rewrite, or in an account that an administrator can become. Nothing in the success path reports it.

The symmetric cases are where this recurs:

- **Same account, both directions.** A socket with mode 0600, or a directory with mode 0700, is a boundary only against other uids. Processes of the same account can open the protected socket and can rewrite a path so that "not found" reads as "gone" and "found" reads as trusted. Recognise it wherever the adversary and the protected party share an account, or where one of them can administer the other. The plan makes no claim against the host administrator (`plan.md §2`).
- **Named path versus real target.** An `lstat` chain on a named path checks the link, not the file it points to. Recognise it in every trusted chain checked by name. The check must resolve the final target with `realpath` and check every parent of that target (`plan.md §5.3`).
- **Code the trusted tool discovers for itself.** A trusted program that loads plugins, contexts or configuration from directories or environment settings it scans on its own executes code that the closure check never named. Recognise it wherever a trusted helper is invoked on the assumption that it will do only what it was asked. The Engine API client exists so that no such lookup happens (`plan.md §6`).
- **Trusted at install, executed later by another principal.** A binary that was trusted when installed, but that a less-trusted principal can rewrite, is later executed at boot by the service identity. Recognise it in any boot path, daemon start, LaunchDaemon, systemd unit, login item, or "if not reachable, run locally" branch. The mirror is session-scoped: a runtime that exists only while a GUI session is open is available to the operator and absent to the service. Recognise that too (`plan.md §4`, `plan.md §5.3`).
- **Data the trusted process parses as state.** A repository clone, its `.git` with the WF-007 store, and a quarantine input are written by the operator or the worker, and the service identity parses them. The code is protected, but the data is controlled by the less-trusted party. Recognise it wherever a trusted process reads, parses, fsck's or executes from a directory an untrusted party can write (`plan.md §5.3`).
- **Request channel and authority.** A trusted process that accepts runs, grants or `unrestricted` authorizations from a channel whose only authentication is "it came from this machine" or "it was placed in a spool directory" lets a less-privileged party choose what the trusted process does. Recognise it wherever a privileged action is requested by writing to a location rather than by an authenticated caller (`plan.md §5.1`).
- **Outbound and inbound mounts and forwards.** A VM mounted from the operator's home is a read path from the boundary to the operator's secrets. A published port or a forwarded socket is a write path in the other direction. Recognise it in any `--mount`, `-v`, `-p`, `portForwards`, `--network` or socket forward, whichever direction it points. Lima instance configuration must have `mounts: []` and forward only the socket (`plan.md §5.3`, AC 5.8).
- **Control plane location relative to the workers.** Placing the state store and the credential resolver in the same blast radius as the untrusted workers (the VM, the daemon, the shared kernel) moves the protected party into the adversary's reach, even though it hides them from other local processes. Recognise it whenever "isolated" is claimed for a component that shares a kernel, a daemon or a filesystem with the workers (`plan.md §2`).
- **Configuration written into the boundary.** A template that creates a VM, its mounts and its forwards is a write into the boundary performed at provisioning time. A default that is safe for a developer laptop becomes a leak for an unattended worker. Recognise it wherever a generated default is accepted without being checked against the profile (`plan.md §5.3`).

## Options considered

### Option A — Native control plane as `_wellforge`, rootless Lima or rootless Docker, closure checked before every run (chosen)

The control plane runs as a dedicated non-admin identity. Lima runs with `vz`, `--mount-none` and a socket-only forward, under the same identity. Linux uses the same identity with rootless Docker. WF-008B provisions identity, install and autostart. WF-008 checks closure and fails closed (`plan.md §4`, `plan.md §5.3`).

**Pros:**
- A different macOS uid is an OS-enforced separation against a non-administrative operator (`plan.md §4`).
- The WF-007 store and the credential resolver stay outside the VM (`plan.md §2`).
- Rootless Docker keeps the daemon non-root.
- The closure check can be implemented and verified in WF-008 before any provisioning exists (`plan.md §1`).

**Cons:**
- Identity creation, the boot LaunchDaemon and the Virtualization.framework run under a non-GUI user are UNVERIFIED until WF-008B (`plan.md §15`).
- The control plane is a same-uid target for the VM's own owner, and it is trusted for the host administrator (`plan.md §2`).
- Data must be shipped into the VM by copy, not by mount (`plan.md §4`, `plan.md §5.3`).

### Option B — Control plane and workers inside the Linux VM (rejected)

**Pros:** the socket is guest-only, nothing is forwarded, and the macOS home is not visible.

**Cons:** the WF-007 store and the credential resolver then share the workers' runtime. A runtime escape reaches them. Any same-uid macOS process can reach the guest, so the VM does not separate the control plane from the owning uid either. Repository and credential data must be shipped in.

Rejected: the control plane must stay outside the workers' runtime (`plan.md §2`).

### Option C — Docker Desktop as the autonomous runtime (rejected)

**Pros:** already installed on the maintainer's Mac and verified in a logged-in session.

**Cons:** the engine and VM run as user-session processes started by the GUI app. Before login the socket dangles, and it is not available to an unattended service (`plan.md §4`, FE B7). Desktop is a trusted-development runtime only (`plan.md §4`).

### Option D — Mandatory root-owned Homebrew for the control plane and Lima (not required)

**Pros:** a single, familiar package path for administrators.

**Cons:** the closure accepts root-owned or service-owned installations (`plan.md §5.3`). A mandated root-owned package install adds no separation that the closure check does not already provide, and it adds a root-owned install path into the protected chain.

Not required by the plan. The plan accepts root-owned and protected service-owned installations equally.

### Option E — A separate Linux machine for isolated Linux workers on macOS (rejected)

**Pros:** strongest separation from the Mac and its operator.

**Cons:** excluded by the maintainer's platform decision: isolated Linux workers on macOS run through a compatible container runtime (maintainer decision, `spec.md:101-104`).

### Option F — A custom hypervisor or container runtime (rejected)

**Pros:** full control of the isolation boundary.

**Cons:** excluded as a non-goal: "no custom hypervisor or runtime" (`plan.md §1`). WF-008 uses a Docker-compatible daemon behind an explicit endpoint. The closure and daemon-identity rules apply to any Docker-compatible daemon, so the reference does not depend on one product.

## Consequences

**Positive:**
- The protected party (control plane, WF-007 store, credential resolver) is outside the workers' runtime on the reference macOS configuration. Separation from the operator's own uid is claimed only against a non-administrative operator (`plan.md §2`, `plan.md §4`).
- The autonomous profile never falls back to `host`. An isolated request that cannot satisfy the profile fails with a distinct error and launches nothing (AC 1.2).
- The trusted path to the daemon runs no CLI, plugin, context or CLI configuration (`plan.md §6`).
- Linux and macOS share one identity model, one closure check, and one daemon-trust rule: explicit endpoint, daemon ID, node identity and continuity (`plan.md §4`, `plan.md §8.9`).

**Negative / trade-offs:**
- Provisioning is a separate step and belongs to WF-008B. Until it is verified, the autonomous profile is unavailable, and WF-008's closure check fails on an unprovisioned machine (`plan.md §4`).
- FileVault bounds WellForge availability after an unplanned reboot: the Mac waits at pre-boot authentication. This is documented and not bypassed (`plan.md §15`).
- Rootless Lima does not hard-quota disk-backed volumes. Disk is monitored, not prevented (`plan.md §3`, AC 11.4).

**Risks:**
- The Lima boot path, the Virtualization.framework under a non-GUI user, boot recovery and the closure check are UNVERIFIED. Mitigation: the release gate in §1 and WF-008B. No macOS autonomous production claim is made before they are verified (`plan.md §1`, `plan.md §15`).
- Same-uid compromise of the control-plane identity is out of scope and defeats the profile. The closure check detects misplaced files, but it does not prevent a process already running as the control-plane identity from acting (`plan.md §2`).
- Lima's default template mounts `~` and forwards ports. Mitigation: `--mount-none`, no port forwards except the socket, and an assertion of empty `PortBindings` on every run container (`plan.md §4`, AC 2.3, AC 5.8).
- Docker Desktop may run on the same Mac as an unattended worker. Mitigation: Desktop is excluded from the autonomous profile, and its context is never read (`plan.md §4`).
- Restarts are not visible through the daemon ID alone, and a daemon ID is copyable. Mitigation: sentinel volume, epoch canary and binding checks, with `unknown` for every obligation on continuity loss (`plan.md §8.9`, AC 15.2).

## Limitations, evidence status and pending verification

**Evidence status.** The evidence comes from one Mac (Apple silicon, macOS 26.3, FileVault off, Lima 2.3.0 with `vz`, Ubuntu 26.04 guest) and one Docker Engine version (29.10.1) in the guest (`feasibility.md`, E5, E10, A1, A3, B2). Lima rootless with `--mount-none` was verified. Lima rootless as shipped (default template) was not (mounts `~`, forwards ports). The Linux reference was not exercised on a Linux host; rootless behaviour was observed only inside a Lima guest, and rootful parity only on `docker:dind` (`feasibility.md`, E9). Docker Desktop was verified only in logged-in sessions (`feasibility.md`, E5, E10, E11). The plan marks UNVERIFIED items where they occur (`plan.md §4`, `plan.md §8.9`, `plan.md §15`); this ADR adds no claim beyond them.

**Not exercised (UNVERIFIED until WF-008B):** macOS boot-before-login, service identity under Virtualization.framework, and FileVault (`plan.md §15`, item 12); creation of the `_wellforge` user; macOS reboot, sleep and wake, power loss, and `limactl stop --force`.

**Pending verification (checks, not open design questions):**
- **First-stage module set** per shipped CPython version (T3). The module set used by the first stage is observed on two CPython versions only.
- **Closure on a service-owned install** (Lima `share/lima` on the WF-008B installation), reported by `doctor` (`plan.md §15`).
- **macOS identity API names** (boot session via sysctl, APFS volume UUID query) (T3, `plan.md §8.9`).
- **macOS sleep inclusion of `CLOCK_MONOTONIC`** (T3, first check; liveness only, `plan.md §8.5`, `plan.md §15`).
- **Hard-stop exit mapping** (canary exit 255) on Lima rootless (T10 L-check, before barrier (b) is relied on, `plan.md §15`).

The four limitations this ADR carried at its previous revision are resolved by the consolidated plan and no longer open: the closure ordering (first stage before any import, second stage static and read-only), the `node.json` `profile` field, the grant condition for cloud-connected nodes (grants only under `none`/`run-local`, with WF-008C as the gate extension), and the operator rule (`plan.md §4`, S-D3).

## Compliance notes

None. No regulatory or data-residency constraint is stated for this decision.

## Amended 2026-12-09 (final implementation)

- **Roles of the three layers.** WF-008 ships checks and fail-closed refusals. WF-008B provisions: the service identity, the protected installation with its standalone interpreter, the service definition, the runtime install and autostart, `node.json`, worker images and machine credentials. WF-008 does not install anything.
- **`node.json`** (`forgeworker/node.py`, protected, owner-only) is the only source of the profile (`trusted_development` or `autonomous_isolated`), `service_uid`, `operator_uid`, the recorded identity layers and the absolute interpreter and git paths. `node.provision` creates it once (reprovisioning needs `authorized_by`, mints a new node uuid and never transfers attempts or obligations; it cannot change an autonomous node's profile, `service_uid` or `operator_uid`). The binding check runs before every operation; a mismatch is `node_identity_mismatch` (`wrong_node` for an attempt bound to another node). Details: `docs/adr/20261209-node-identity-layers.md`.
- **Closure** is detection, not proof; the root of trust is the protected installation. See `docs/adr/20261209-protected-standalone-python.md`.
- **Docker socket, per profile.** The endpoint rule is owner-only by default. For the **Linux rootful** profile a root-owned 0660 socket is accepted only for a trusted group recorded in the node's endpoint policy (plan 19.2): **Docker group membership is root-equivalent**, so the recorded group members are part of the trusted computing base, and the rootful profile is accepted only on a dedicated host. For **rootless Linux and Lima** the socket must be owner-only; **persistent, non-interactive socket provisioning for them (the mode of the rootless daemon's socket, Lima's forwarded socket) is WF-008B's responsibility**: the CI rootless job and the Lima checklist set the mode to 0600 explicitly as a stand-in and a production deployment must do the equivalent. `docs/adr/20261209-docker-endpoint-verification.md`.
- **What is verified where.** `doctor` and every autonomous negotiation run the closure, identity and continuity checks; a check that cannot run without interaction or root is `unverifiable` and fails the gate. Runtime registration (`forge-worker runtime register`), retirement and cleanup (`runtime retire`, `runtime cleanup`), image verification (`image verify`) and node reprovisioning (`node reprovision`) are commands over the library entry points (`Runtime.register`, `Runtime.retire`, `Runtime.cleanup`, `images.verify`, `node.provision(replace=True)`); initial node provisioning stays a library call that WF-008B makes.
- **Known limitations, stated plainly.** Docker Desktop is development-only. On macOS a `host` run ends `termination_unverified` except across a reboot. macOS boot-before-login, service identity under Virtualization.framework, FileVault and Lima `autostart --condition=boot` are UNVERIFIED until WF-008B. Real unattended harness authentication (AC-3.9) is a WF-008B gate; a cloud-connected harness is unavailable until WF-008C. Block-level clones of a node or daemon data root and store rollbacks that include the runs root are undetected. Accepted residuals are listed in `plan.md` sections 15, 19 and 19.1.

**Real-runtime verification status (2026-12-09).** The library suites run against a fake Engine API server, real `git` and real processes. Real-daemon evidence so far: the T14 suite (`wellforge-plugin/scripts/tests/forgeworker-docker.test.py`) ran 193 passed / 0 failed on a macOS Lima rootless instance, ran against Docker Desktop (development-only; it proves nothing about the reference profiles) and ran against local Docker-in-Docker stand-ins. The two mandatory CI jobs `forgeworker-docker-rootful` and `forgeworker-docker-rootless` passed in GitHub Actions run 48285329759 (commit a6bb2fb): rootless dockerd as the runner user, Docker 29.10.1, 193 passed / 0 failed; rootful dockerd, Docker 28.0.4, 193 passed / 0 failed, its socket accepted through the plan 19.2 trusted group (peer uid 0, pid 1: systemd socket activation); the epoch canary exits 137 on a graceful stop and 255 on a hard stop on both. Docker Desktop is development-only and the Docker-in-Docker runs are local stand-ins; neither is CI evidence. There is no macOS CI run (the Lima rootless 193/0 run is the per-release checklist), and no CI run covers WF-008B provisioning. The macOS Lima checklist (`docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`) is run per release.

## History

- **2026-12-09 - rewritten to the final code (T15).** Aligned to the final node, closure and endpoint code, the F-1 trusted-group rule for the rootful profile and the real-runtime verification status.
- **2026-12-07 — aligned to the fourth-review amendments.** Store-rollback detection added (§3 item 8 and §5); `operator_uid` added to `node.json`; `identity_mismatch` refusals for admin, console and operator uids; the scheduler refused on trusted-development nodes; barrier (b) restated with the barrier canary observed after the controller is verified dead; line citations unchanged.
- **2026-12-07 — aligned to the consistency-pass plan.** Gate table rows restated, including condition (c) and the cloud-connected row (unavailable until WF-008C); `identity_mismatch` separated from `host_not_trusted`; the closure section now states the first stage (before any import, `sys` and `posix` only, exit 3) and the second stage (static, read-only, never executes an inspected binary) with the root of trust as the protected installation launched by its service definition; the git exec-path tree is taken from `node.json`, not discovered by running git; the image provenance files were added to the closure; the operator rule (S-D3) was added to §2; `node.json` `profile` documented; `node_boot_session` and `daemon_epoch` terms used, with barrier (a) and barrier (b) restated per `plan.md §8.7`; the four open limitations were closed; line citations removed.
- **2026-12-07 — consolidated into `specs/20261207-workspace-isolation/plan.md` (normative; status Proposed, consolidated WF-008 plan in review).** The body now states the design of `plan.md` only. Superseded text was removed:
  - The "architecture (1)" label and the "Lima VM owned by that identity" title were replaced by the plan's terms (`plan.md §4`).
  - The platform evidence table was moved to Limitations and cited to `feasibility.md`; it is not a normative statement.
  - "Every failure yields `backend_unavailable` naming the path" was replaced by `closure_unverified` (`plan.md §3`, `plan.md §5.4`).
  - The "non-admin operator preferred" and "dedicated VM as equivalent" text was removed from the Decision, because `plan.md` does not state it (see Limitations).
  - The per-platform restart evidence and the `boot_id` continuity text were replaced by the sentinel and epoch-canary text (`plan.md §8.9`).
- **Earlier revisions (historical evidence, not normative):**
  - Plan revision 3 (status "Proposed (WF-008 plan revision 3 in review)"): provisioning moved to WF-008B, controlled egress to WF-008C, the request channel to WF-009, and policy to WF-010. Source: `spec.md:460-549`, `plan.md` of that revision, `design-rereview.md:7-17` (DR2 F1). The consolidated plan supersedes it.
  - Plan revision 2 and the first design review: `design-review.md:10` (DR1 F1) recorded that the operator's uid reaches the control plane on the native host.
  - The second review (`design-rereview.md:7-17`) recorded the symlinked Docker binary, CLI plugin execution, the operator-writable boot binary, admin escalation, the undesigned request channel, and the unprotected clone and store. These are the counterexamples behind §3 and the Failure shape above.
  - The third review (`design-review-3.md`, DR3 F1) recorded the Homebrew Python and `git` library loads from an operator-writable prefix, which motivated the closure checks in §3.
  - Full superseded design texts and the revision-by-revision responses are in `specs/20261207-workspace-isolation/plan-history.md`. Evidence is in `specs/20261207-workspace-isolation/feasibility.md` (FE) and `specs/20261207-workspace-isolation/auth-research.md`. Maintainer decisions D1–D9 are in `specs/20261207-workspace-isolation/spec.md:460-549`, and the consolidated decisions M1–M9 are in `plan.md`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
