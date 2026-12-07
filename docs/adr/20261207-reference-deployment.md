# 20261207 — Reference Deployment: Two Deployment Profiles, a Dedicated Service Identity, and a Lima VM Owned by That Identity for Isolated macOS Workers

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 3 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; the maintainer set the profile and platform directions on 2026-12-07, and the decomposition and decisions D1–D9 are in `specs/20261207-workspace-isolation/spec.md:460-549`)  
**Project:** wellforge (WF-008 workspace and credential isolation, `specs/20261207-workspace-isolation/`)

---

## Context

WF-008 must let unattended workers run model-generated actions with no human at the host, on the Mac Studio and Mac mini that already serve as remote execution machines. The isolation guarantees in the guarantee matrix hold only when the control plane, the credential resolver, the WF-007 store and the container runtime sit outside the reach of the untrusted worker. The first design review showed that the operator's own uid reaches all of them on the native host (`design-review.md:10`, F1). The second review showed that a service identity alone does not close the trusted chain: a root-owned Docker symlink into an operator-owned app, Docker CLI plugins executed by `docker info`, a Lima binary in an operator-writable prefix run as the service at boot, admin-account escalation, an undesigned request channel, and an unprotected repository clone and WF-007 store (`design-rereview.md:7-17`). Docker Desktop, the first candidate runtime, runs its engine as a user-session process started by the GUI app, so it is not available before login and cannot be the backend of an unattended service (`feasibility.md:830`, A6; `feasibility.md:979`, B7).

## Decision

We will ship two deployment profiles and one reference per platform. **Trusted development** (the operator's own account, the `host` backend and/or any local container runtime, including Docker Desktop) makes no claim that untrusted host processes cannot tamper with the control plane (`spec.md:90-92`). **Autonomous isolated** is the only profile for unattended untrusted workers. WF-008 implements and verifies the closure check and the fail-closed behaviour; the provisioning that makes the check pass is WF-008B. The profile requires:

- **(a) Operator and identity (D3, `spec.md:496-502`).** Untrusted host workloads never run under an administrator identity or under the control-plane identity. The control plane runs under a dedicated identity — `_wellforge` on macOS, a system user on Linux — or in a dedicated VM as an accepted equivalent separation. The operator may remain an administrator for administration, but untrusted execution never inherits those privileges. A non-admin operator identity is preferred for dedicated autonomous machines. The operator needs no direct access to the privileged Docker socket.
- **(b) Closure (D2, `spec.md:488-494`; Q6, `plan.md:688-695`).** Every component of the trusted execution chain must not be modifiable by untrusted principals: resolved executable targets and their symlink chains, parent directories, the Python interpreter and imported modules, git and its exec path, Lima binaries and `share/lima`, service definitions, configuration, the runs root, the repository `.git` including the WF-007 store, and the Docker socket path. Root-owned and protected service-owned installations are both acceptable. No package manager and no root-owned Homebrew is imposed. Routine execution never needs sudo, Keychain unlock, passwords or GUI authorization; provisioning is separate and is WF-008B. `doctor` (read-only) verifies the closure and every failure yields `backend_unavailable` naming the offending path.
- **(c) Trusted path to the daemon (Q1, `plan.md:560-580`).** The control plane speaks the Docker Engine API directly over an explicit, validated Unix socket path. It executes no Docker CLI, no CLI plugin, no context and no CLI configuration (`design-rereview.md:9-10`).
- **(d) Node identity (D7, `spec.md:537-542`; Q4, `plan.md:663-669`).** Each host is an independent node with a durable node identity. The single-owner-host assumption is enforced and recovery from a different host is refused. Two Macs are two nodes, each with its own store and runtime; no SQLite file is shared or synchronized.
- **(e) Release gate (`spec.md:474-477`).** No autonomous cloud-connected untrusted profile may be declared production-ready before the WF-008B, WF-009/WF-010, WF-008 and WF-008C prerequisites have passed verification.

Mac Studio and Mac mini remain first-class autonomous targets (`spec.md:101-102`). The macOS reference is **architecture (1)**: a native control plane running as the service identity drives isolated workers inside a Lima ≥ 2.2 VM owned by that same identity, using `vz`, rootless Docker and `--mount-none`. The boot-started Lima autostart LaunchDaemon, the service definitions and the protected installation are provisioned in WF-008B (`spec.md:464-467`); `limactl` and `share/lima` are part of the closure (`design-rereview.md:11-13`). The Linux reference is the control plane as the service identity with that identity's **rootless** Docker, run as a systemd user service with linger enabled; its provisioning is WF-008B. Rootful Docker with the service user in the `docker` group is accepted only on a dedicated host and is recorded as root-equivalent. Docker Desktop is a trusted-development runtime only. With FileVault enabled, WellForge availability after an unplanned reboot is bounded by pre-boot authentication; this is documented and never bypassed (`spec.md:109-111`).

Ownership of each item after plan revision 3:

| Item | Deliverable | Source |
|---|---|---|
| Closure verification (`doctor`), fail-closed checks, AC-12.5 (`doctor` part) | WF-008 | `spec.md:488-494`; `plan.md:688-695`, `plan.md:717` |
| Service identity, protected installation, Lima boot autostart, service definitions, non-interactive machine credentials, boot recovery, real unattended harness verification | WF-008B (provisional) | `spec.md:464-467`; `plan.md:697-721` |
| Controlled egress (enforced outbound boundary) | WF-008C (provisional) | `spec.md:468-470`; `plan.md:707-708` |
| Operator→service request channel (authentication, caller authorization, transport) | WF-009 | `spec.md:471-473`; `spec.md:504-510`; `plan.md:678-686` |
| Advanced policy and approval enforcement | WF-010 | `spec.md:471-473` |
| Cross-node migration and fleet coordination | WF-016 | `spec.md:471-473`; `spec.md:537-542` |

### Platform compatibility matrix (macOS Apple silicon unless stated)

Status vocabulary: **VERIFIED** (exercised by a recorded experiment, with the stated scope), **PARTIAL** (some of the property observed, the rest not), **UNVERIFIED** (not exercised; analysis or documentation only), **NOT SUPPORTED** (known to fail or excluded by decision).

| Capability | Status | Evidence |
|---|---|---|
| Native trusted macOS execution (`host` backend) | VERIFIED — runs without a TTY; no isolation by design | `feasibility.md:985` (E6, E8a) |
| Docker Desktop as isolated runtime, logged-in session | VERIFIED for logged-in sessions only; trusted development only, excluded from the autonomous profile | `feasibility.md:986` (E5, E10, E11 A1–A6) |
| Docker Desktop before login or unattended | NOT SUPPORTED — engine starts in the GUI session | `feasibility.md:830`, `feasibility.md:979` (A6, B7) |
| Docker CLI on the trusted path (symlinked binary, CLI plugins, contexts) | NOT SUPPORTED — replaced by the minimal Engine API client (Q1) | `design-rereview.md:7-10` (F1, PROVEN) |
| Lima rootless (`vz`, Ubuntu 26.04, Docker 29.10.1) with `--mount-none` | VERIFIED — E5 profile and enforced limits, E10 pod, A3 PostgreSQL, A1 volume | `feasibility.md:903-931`, `feasibility.md:987` (B2) |
| Lima rootless as shipped (default template) | PARTIAL — mounts `~` read-only (`~/.ssh` visible) and forwards published ports to the macOS loopback | `feasibility.md:928-929` (B2 items 1–2) |
| Lima rootful | VERIFIED — same checks; `--internal` reaches VM-host listeners, so `none` or pod networking is the rule | `feasibility.md:922`, `feasibility.md:988` (B2) |
| Architecture (1): native control plane + Lima workers | VERIFIED technically (socket 0600, explicit endpoint, empty `--config`); isolation from the operator's uid UNVERIFIED until the service identity is provisioned (WF-008B); an administrator account can become the service user, so a non-admin operator is preferred | `feasibility.md:989`, `feasibility.md:952` (B2, B3); `design-rereview.md:14-16` |
| Architecture (2): control plane and workers inside the VM | VERIFIED technically; trust gain over (1) limited; rejected (see Options) | `feasibility.md:937-952`, `feasibility.md:990` (B3) |
| Headless, no TTY | VERIFIED — nothing prompted; explicit error in 0.01 s when the VM is stopped | `feasibility.md:956-957`, `feasibility.md:991` (B4) |
| Headless, no GUI session / before login | UNVERIFIED — LaunchDaemon not installed (WF-008B); runs happened in a GUI session | `feasibility.md:896-899`, `feasibility.md:992` (B1) |
| Boot-before-login with FileVault on | UNVERIFIED (WF-008B); after an unplanned reboot, OS availability gates WellForge | `feasibility.md:901`, `feasibility.md:995` (B1) |
| Dedicated service identity (`_wellforge`) | UNVERIFIED — provisioning moves to WF-008B; mechanism documented by Lima (`--user`, `LIMA_HOME`) | `feasibility.md:967-975`, `feasibility.md:993` (B6) |
| Protected closure check (`doctor`, Q6) before every run | UNVERIFIED — specified, not implemented; no experiment | `plan.md:688-695`; `design-rereview.md:7-13` |
| Runtime restart and recovery | PARTIAL — VM stop/start, volumes and daemon ID persist; restarts are detectable from container state, not from daemon ID alone; macOS reboot, sleep/wake and power loss not tested; continuity evidence (daemon ID, sentinel volume, `boot_id`) specified, not implemented | `feasibility.md:958-961`, `feasibility.md:994` (B4); `plan.md:670-676`; `design-rereview.md:35-37` (F5) |
| Non-interactive credential provisioning | PARTIAL — `env` and `fd` sources verified on the host and stdin hand-off on Desktop and dind; system keychain, service keychain and `launchd` context UNVERIFIED; provisioning moves to WF-008B | `feasibility.md:996` (E3, E8b, B6) |
| arm64 digest-pinned worker images | VERIFIED — native `aarch64`, no emulation | `feasibility.md:965`, `feasibility.md:997` (B5) |
| amd64-only images | NOT SUPPORTED — fails closed (`exec format error`); Rosetta UNVERIFIED | `feasibility.md:965`, `feasibility.md:998` (B5) |
| Linux rootless Docker as systemd user service with linger | UNVERIFIED on a Linux host — systemd user-slice delegation of `cpu memory pids` observed only inside the Lima guest; provisioning WF-008B | `feasibility.md:919` (B2); `design-review.md:35` (rootless untested) |
| Linux rootful Docker, service user in `docker` group | PARTIAL — daemon-level parity observed on `docker:dind` (overlay2, Linux kernel), not on a Linux host; root-equivalent by design | `feasibility.md:293-330` (E9); `plan.md:351-352` |
| Controlled egress for cloud-connected autonomous workers | UNVERIFIED — not evaluated; WF-008C; `unrestricted` is not an approved production profile | `spec.md:114-119`; `plan.md:707` (AC-4.5); `feasibility.md:921` (B2 positive control) |

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a boundary is trusted on the strength of a name, a location or a principal's label, while the code or data that actually runs is reached through a path the check does not cover. The check passes on what it inspects (the owner of a named path, the mode of a socket, the existence of an account, the presence of a VM), and what executes sits behind that path: behind a symlink, inside an extension directory the trusted tool scans on its own, in a binary under a prefix a less-trusted principal can rewrite, or in an account that an administrator can become. Nothing in the success path reports it.

The symmetric cases are where this recurs:

- **Same uid and admin, both directions:** a socket with mode 0600 or a 0700 directory is a boundary only against other uids. The operator's own processes can open the daemon socket and can rewrite a socket path so that "not found" reads as "gone" and "found" reads as trusted (`design-review.md:10`, F1; `design-review.md:14`, F5). An administrator account can become any other uid, so a different uid is a boundary only against non-administrative principals (`design-rereview.md:14-16`). Recognise it wherever the adversary and the protected party share an account, or where one of them can administer the other.
- **Named path versus real target:** an lstat chain on the named path checks the link, not the file it points to. `/usr/local/bin/docker` was a root-owned symlink into an operator-owned application, so the chain passed while the executed binary was writable (`design-rereview.md:7-8`). Recognise it in every trusted chain that is checked by name: the check must resolve the final target (realpath) and every parent of that target.
- **Code the trusted tool discovers for itself:** a trusted program that loads extensions, plugins, contexts or configuration from directories or environment settings it scans on its own executes code that the closure check never named. A planted CLI plugin ran on `docker info`, including the daemon-identity check (`design-rereview.md:9-10`). Recognise it wherever a trusted helper is invoked on the assumption that it will do only what it was asked.
- **Trusted at install, executed later by another principal:** a binary that was trusted when it was installed, but that a less-trusted principal can rewrite, is executed at boot by the service identity. Lima's `limactl` in an operator-writable prefix ran at boot, and the guest agent is installed into the VM as root on every start (`design-rereview.md:11-13`). The mirror is session-scoped: a runtime that exists only while a GUI session is open is available to the operator and absent to the service. Recognise it in any boot path, daemon start, LaunchDaemon, systemd unit, login item, or `if not reachable, run locally` branch.
- **Data the trusted process parses as state:** a repository clone, its `.git` with the WF-007 store, and a quarantine input are written by the operator or the worker, and the service identity parses them. The data is then controlled by the less-trusted party even though the code is protected (`design-rereview.md:16-17`). Recognise it wherever a trusted process reads, parses, fsck's or executes from a directory that an untrusted party can write.
- **Request channel and authority:** a trusted process that accepts runs, grants or `unrestricted` authorizations from a channel whose only authentication is "it came from this machine" or "it was placed in a spool directory" lets a less-privileged party choose what the trusted process does (`design-rereview.md:15-16`). Recognise it wherever a privileged action is requested by writing to a location rather than by an authenticated caller.
- **Outbound and inbound mounts and forwards:** a VM mounted from the operator's home is a read path from the boundary to the operator's secrets; a published port or a forwarded socket is the write path in the other direction (`feasibility.md:928-929`, B2). The template's default `~` mount and `portForwards` are both instances of the same shape. Recognise it in any `--mount`, `-v`, `-p`, `portForwards`, `--network` or socket forward, whichever direction it points.
- **Control plane location relative to the workers:** placing the state store and the credential resolver inside the same blast radius as the untrusted workers (the VM, the daemon) moves the protected party into the adversary's reach, even though it hides them from other local processes (`feasibility.md:948`, B3). Recognise it whenever "isolated" is claimed for a component that shares a kernel, a daemon or a filesystem with the workers.
- **Configuration written into the boundary:** the template that creates a VM, its mounts and its forwards is a write into the boundary performed at provisioning time; a default that is safe for a developer laptop becomes a leak for an unattended worker. Recognise it wherever a generated default is accepted without being checked against the profile.

## Options rejected

### Option A — Architecture (1) with a service identity, and rootless Lima (chosen)

Native control plane as `_wellforge`; rootless Lima VM owned by `_wellforge`, `vz`, `--mount-none`; Linux uses the same identity with rootless Docker. Provisioning (identity creation, protected installation, LaunchDaemon autostart, service definitions) is WF-008B; the closure check is WF-008.

**Pros:** A different macOS uid is an OS-enforced boundary against a non-administrative operator (`feasibility.md:952`, B3). The WF-007 store and the credential resolver stay outside the VM. Rootless keeps the daemon non-root in the guest and avoids the VM-host listener reach observed for rootful `--internal` networks (`feasibility.md:930`, B2 item 3). The closure check can be verified in WF-008 before any provisioning exists.

**Cons:** Requires a service user and a boot LaunchDaemon, both UNVERIFIED and deferred to WF-008B. An administrator operator can become the service user (`design-rereview.md:14-16`), so the profile needs a non-admin operator or a dedicated VM (D3, `spec.md:496-502`). Data must be shipped into the VM by copy, not by mount. The control plane is still a same-uid target for the VM's own owner until the service identity is verified.

### Option B — Architecture (2): control plane and workers inside the Linux VM (rejected)

**Pros:** Socket is guest-only, nothing forwarded, the macOS home is not visible.

**Cons:** The WF-007 store and the credential resolver live in the same blast radius as the workers' daemon, so a runtime escape reaches them (`feasibility.md:948`, B3). Any macOS process of the same uid can still `limactl shell` as the guest user with passwordless sudo, so the VM does not isolate from the owning uid either (`feasibility.md:945`). Adds data-shipping work for repositories and credentials.

### Option C — Docker Desktop as the autonomous runtime (rejected)

**Pros:** Already installed on the maintainer's Mac; verified in a logged-in session (`feasibility.md:986`).

**Cons:** The engine and VM are user-session processes started by the GUI app; before login the `/var/run/docker.sock` symlink dangles (`feasibility.md:979`, B7). Survival across logout and cold-start behaviour were not observed (`feasibility.md:830`). The `desktop-linux` context cannot be relied on under explicit endpoints (`design-review.md:14`, F5). Kept as a trusted-development runtime only.

### Option D — Mandatory root Homebrew for the control plane and Lima (rejected)

**Pros:** A single, familiar package path for administrators.

**Cons:** Not needed. Lima installed as a user-level Homebrew formula with no sudo (`feasibility.md:880`, B1), and the spec does not mandate any package manager or root installation when equivalent separation is achieved (`spec.md:98`; D2, `spec.md:488-494`). Mandating it would add a root-owned install path into the protected chain without adding isolation.

### Option E — A separate Linux machine for isolated Linux workers (rejected)

**Pros:** Strongest separation from the Mac and its operator.

**Cons:** Excluded by the maintainer's platform decision: isolated Linux workers on macOS run through a compatible container runtime, with no separate Linux machine (`spec.md:101-104`).

### Option F — A custom hypervisor or container runtime (rejected)

**Pros:** Full control of the isolation boundary.

**Cons:** Excluded as a non-goal (`spec.md:591`); D5 rejects a custom runtime (`spec.md:582`). WF-008 uses a Docker-compatible daemon behind an explicit endpoint and does not build its own runtime. The closure and daemon-identity rules apply to any Docker-compatible daemon, so the reference does not depend on a specific product.

## Consequences

**Positive:**
- The protected party (control plane, WF-007 store, credential resolver) is outside the workers' runtime on the reference macOS configuration. Only a different macOS uid is claimed as an OS-enforced boundary, and only against a non-administrative operator (`spec.md:496-502`; `design-rereview.md:14-16`).
- Profiles are explicit: an isolated request that cannot satisfy the autonomous profile fails with `backend_unavailable` and never falls back to `host` (`plan.md:485`, AC-1.2).
- The trusted path to the daemon executes no Docker CLI, plugin, context or CLI configuration (Q1, `plan.md:573-574`; `design-rereview.md:9-10`).
- The Linux and macOS references share one identity model, one closure check (Q6), and one daemon-trust rule: explicit endpoint, daemon ID, node identity and `boot_id` continuity (Q4, `plan.md:663-676`).

**Negative / trade-offs:**
- Provisioning is a human step by design (US-12 allows provisioning with a human; `spec.md:446-458`) and now belongs to WF-008B. Until it is verified, the autonomous profile is unavailable, and WF-008 ships a closure check that is expected to fail on an unprovisioned machine (D4, `spec.md:504-510`).
- The autonomous profile on a machine the operator also uses needs a non-admin operator account or a dedicated VM (D3, `spec.md:496-502`). This is an operational constraint on the Mac Studio and Mac mini, not a code change.
- FileVault and macOS availability bound WellForge availability. After an unplanned reboot with FileVault on, the Mac waits at pre-boot authentication until a person types a password (`feasibility.md:901`).
- Rootless Lima on macOS does not hard-quota disk-backed volumes; disk is monitored, not prevented (`plan.md:467-472`; AC-11.4).

**Risks:**
- The LaunchDaemon, the Virtualization.framework run under a non-GUI service user, boot recovery, and the closure check are UNVERIFIED. Mitigation: WF-008B and the release gate (`spec.md:474-477`); no macOS autonomous production claim before they are verified.
- Each counterexample in the second review is a risk until its negative test passes: the symlinked binary, the CLI plugin execution, the operator-writable boot binary, admin escalation, the undesigned request channel, and the unprotected clone and store (`design-rereview.md:7-17`). Mitigations are the closure check (Q6), the Engine API client (Q1), WF-008B provisioning, the D3 operator rule, WF-009 authentication, and the closure of the repository clone and WF-007 store. A documented mitigation alone does not resolve a finding (`spec.md:547-549`); the negative tests are D9 (`plan.md:726-744`).
- Same-uid compromise of the service identity is out of scope and defeats the profile; the closure check detects misplaced files but does not prevent a process already running as the service user from acting (`spec.md:83-86`).
- Lima's default template mounts `~` and forwards ports. Mitigation: `--mount-none`, no `portForwards` except the socket, and an assertion of empty `PortBindings` for every run container (`plan.md:476-479`; AC-5.8).
- Docker Desktop may be started by an operator on the same Mac as an unattended worker. Mitigation: Desktop is excluded from the autonomous profile and its context is never read (`design-rereview.md:14`).
- Restarts are not visible through the daemon ID alone, and a daemon ID is a copyable file (for example a `limactl clone` or a restored disk; `design-rereview.md:35-37`, F5). Mitigation: a per-daemon sentinel volume with a nonce and the guest `boot_id` are recorded; a missing sentinel, a changed ID or an endpoint change yields `unknown` for every resource obligation, never verified termination (`plan.md:670-676`; AC-7.6, `plan.md:507`).

## Limitations

- Evidence comes from one Mac (Apple silicon, macOS 26.3, FileVault off, Lima 2.3.0 with `vz`, Ubuntu 26.04 guest) and one Docker Engine version (29.10.1) in the guest. Other Lima drivers (`qemu`, `krunkit`), other guest distributions, Rosetta and multi-VM concurrency were not exercised (`feasibility.md:1010`).
- The Linux reference was not exercised on a Linux host. Rootless behaviour was observed only inside a Lima guest; rootful parity was observed only on `docker:dind` (`feasibility.md:293-330`, E9).
- macOS reboot, sleep/wake, power loss, `limactl stop --force`, FileVault-on behaviour, a LaunchDaemon running Virtualization.framework for a non-GUI user, and creation of the `_wellforge` user were not exercised. They are WF-008B verification items (`feasibility.md:961`, B4; `feasibility.md:1010`; `spec.md:464-467`).
- No real harness (Claude Code or Codex) has run under the autonomous profile. Real unattended harness authentication is a WF-008B item and a release-gate prerequisite (AC-3.9; `plan.md:704`).
- Controlled egress is not evaluated and is WF-008C. `unrestricted` is a reduced-guarantee profile and is not approved for untrusted cloud-connected workers (`spec.md:114-119`; `plan.md:707`).
- The closure check (Q6) is specified in this ADR and in `plan.md:688-695`, but is not implemented or tested.
- The request channel from operator to service is not designed in WF-008. WF-008's trusted caller is a process running as the control-plane identity, invoked through the CLI or library only; no listening socket is exposed (Q5, `plan.md:678-686`). Remote submission is WF-009.
- The isolation claim against the operator's own uid is not made for any configuration. It holds only once the service identity is provisioned and verified (WF-008B), and against an administrator operator it does not hold at all (`design-rereview.md:14-16`).

## History

- **2026-12-07 — revised for WF-008 plan revision 3 (status: Proposed (WF-008 plan revision 3 in review)).** Sources: `spec.md:460-549` (decomposition and D1–D9), `plan.md:554-744` (plan revision 3, Q1–Q6, AC → deliverable, D9 tests), `design-rereview.md:7-17` (F1 counterexamples).
  - Provisioning moved to WF-008B (provisional): service identity, protected installation, Lima boot autostart, service definitions, non-interactive machine credentials, boot recovery, and real unattended harness verification (`spec.md:464-467`; `plan.md:697-721`). The Decision, Options A, the platform matrix, Consequences and Limitations were updated to match.
  - Controlled egress moved to WF-008C (`spec.md:468-470`). The request channel moved to WF-009, policy to WF-010, and fleet coordination and migration to WF-016 (`spec.md:471-473`).
  - WF-008 keeps the closure verification by `doctor` (Q6, `plan.md:688-695`) and the fail-closed checks (AC-12.5, `plan.md:717`).
  - The closure requirement is stated per D2: resolved targets and symlink chains, parents, the interpreter and imported modules, git exec path, Lima binaries and `share/lima`, service definitions and configuration; root-owned and protected service-owned installations are both acceptable; no package manager is imposed (`spec.md:488-494`; `plan.md:690-695`). This replaces the revision-2 rule that `lstat`-checked named paths only.
  - The trusted path to the daemon is the minimal Engine API client, with no CLI, plugin, context or configuration (Q1, `plan.md:560-580`; `design-rereview.md:9-10`).
  - D3 (operator identity) added: untrusted workloads never run under an administrator or the control-plane identity; a non-admin operator is preferred; the operator needs no privileged Docker socket access; a dedicated VM is an accepted equivalent (`spec.md:496-502`). The same-uid isolation claim is qualified against administrators (`design-rereview.md:14-16`).
  - D7 (node identity) added: durable node identity, single-owner host enforced, two Macs are two nodes, no shared SQLite (`spec.md:537-542`; `plan.md:663-669`).
  - Release gate added (`spec.md:474-477`). Mac Studio and Mac mini kept as first-class autonomous targets (`spec.md:101-102`).
  - The Failure shape was revised with the second-review counterexamples: named-path versus real target, code discovered by a trusted tool, trusted-at-install binaries executed later by another principal, data parsed as state, and the request channel (`design-rereview.md:7-17`). The mechanism-level text was removed from this section.
  - Citation corrections: Option F previously cited `spec.md:500` and `spec.md:491` for the custom-runtime non-goal and D5; these now cite `spec.md:591` (non-goal) and `spec.md:582` (D5). Revision-2 citations for the AC text (`plan.md:485`, `plan.md:507`) were kept because the revision-3 mapping does not change those criteria.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
