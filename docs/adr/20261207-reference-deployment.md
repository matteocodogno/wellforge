# 20261207 — Reference Deployment: Two Deployment Profiles, a Dedicated Service Identity, and a Lima VM Owned by That Identity for Isolated macOS Workers

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 2 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; the maintainer set the profile and platform directions on 2026-12-07, and the reference configuration is to be approved with plan revision 2)  
**Project:** wellforge (WF-008 workspace and credential isolation, `specs/20261207-workspace-isolation/`)

---

## Context

WF-008 must let unattended workers run model-generated actions with no human at the host, on the Mac Studio and Mac mini that already serve as remote execution machines. The isolation guarantees in the guarantee matrix hold only when the control plane, the credential resolver, the WF-007 store and the container runtime sit outside the reach of the untrusted worker, and the design review showed that the operator's own uid reaches all of them on the native host (`design-review.md:10`, F1). Docker Desktop, the first candidate runtime, runs its engine as a user-session process started by the GUI app, so it is not available before login and cannot be the backend of an unattended service (`feasibility.md:830`, A6; `feasibility.md:979`, B7).

## Decision

We will ship two deployment profiles and one reference per platform. **Trusted development** (the operator's own account, the `host` backend and/or any local container runtime, including Docker Desktop) makes no claim that untrusted host processes cannot tamper with the control plane. **Autonomous isolated** is the only profile for unattended untrusted workers. It requires (a) a dedicated service identity — `_wellforge` on macOS, a system user on Linux — created at provisioning by an administrator, which owns the control-plane installation, its state directory, the repository clones and the container runtime, and under which no untrusted workload ever runs; and (b) protected paths: before every run, `doctor`/negotiation `lstat`-checks the executable, configuration, state and runtime-socket paths and every parent directory, which must be owned by the service identity or root and not group- or other-writable, and any failure yields `backend_unavailable` naming the offending path (`plan.md:324-338`; `spec.md:93-100`).

The macOS reference is **architecture (1)**: a native control plane running as the service user drives isolated workers inside a Lima ≥ 2.2 VM owned by that same user, using `vz`, rootless Docker, `--mount-none`, and a boot-started Lima autostart LaunchDaemon (`autostart --condition=boot --user _wellforge`) installed once at provisioning. The control plane reaches the VM's Docker socket through an explicit `-H unix://…` path. The Linux reference is the control plane as the service user with that user's **rootless** Docker, run as a systemd user service with linger enabled. Rootful Docker with the service user in the `docker` group is accepted only on a dedicated host and is recorded as root-equivalent. Docker Desktop is a trusted-development runtime only. With FileVault enabled, WellForge availability after an unplanned reboot is bounded by pre-boot authentication; this is documented and never bypassed. Service installation, boot recovery, real-harness verification and controlled egress are WF-009 prerequisites before the macOS autonomous profile is declared production-ready (`plan.md:355-358`; `spec.md:109-119`).

### Platform compatibility matrix (macOS Apple silicon unless stated)

Status vocabulary: **VERIFIED** (exercised by a recorded experiment, with the stated scope), **PARTIAL** (some of the property observed, the rest not), **UNVERIFIED** (not exercised; analysis or documentation only), **NOT SUPPORTED** (known to fail or excluded by decision).

| Capability | Status | Evidence |
|---|---|---|
| Native trusted macOS execution (`host` backend) | VERIFIED — runs without a TTY; no isolation by design | `feasibility.md:985` (E6, E8a) |
| Docker Desktop as isolated runtime, logged-in session | VERIFIED for logged-in sessions only | `feasibility.md:986` (E5, E10, E11 A1–A6) |
| Docker Desktop before login or unattended | NOT SUPPORTED — engine starts in the GUI session | `feasibility.md:830`, `feasibility.md:979` (A6, B7) |
| Lima rootless (`vz`, Ubuntu 26.04, Docker 29.10.1) with `--mount-none` | VERIFIED — E5 profile and enforced limits, E10 pod, A3 PostgreSQL, A1 volume | `feasibility.md:903-931`, `feasibility.md:987` (B2) |
| Lima rootless as shipped (default template) | PARTIAL — mounts `~` read-only (`~/.ssh` visible) and forwards published ports to the macOS loopback | `feasibility.md:928-929` (B2 items 1–2) |
| Lima rootful | VERIFIED — same checks; `--internal` reaches VM-host listeners, so `none` or pod networking is the rule | `feasibility.md:922`, `feasibility.md:988` (B2) |
| Architecture (1): native control plane + Lima workers | VERIFIED technically (socket 0600, explicit `-H`, empty `--config`); isolation from the operator's uid UNVERIFIED until the service identity exists | `feasibility.md:989`, `feasibility.md:952` (B2, B3) |
| Architecture (2): control plane and workers inside the VM | VERIFIED technically; trust gain over (1) limited; rejected (see Options) | `feasibility.md:937-952`, `feasibility.md:990` (B3) |
| Headless, no TTY | VERIFIED — nothing prompted; explicit error in 0.01 s when the VM is stopped | `feasibility.md:956-957`, `feasibility.md:991` (B4) |
| Headless, no GUI session / before login | UNVERIFIED — LaunchDaemon not installed; runs happened in a GUI session | `feasibility.md:896-899`, `feasibility.md:992` (B1) |
| Boot-before-login with FileVault on | UNVERIFIED; after an unplanned reboot, OS availability gates WellForge | `feasibility.md:901`, `feasibility.md:995` (B1) |
| Dedicated service identity (`_wellforge`) | UNVERIFIED — analysis only; mechanism documented by Lima (`--user`, `LIMA_HOME`) | `feasibility.md:967-975`, `feasibility.md:993` (B6) |
| Protected-path chain check before every run | UNVERIFIED — specified, not implemented | `plan.md:335-338`; no experiment |
| Runtime restart and recovery | PARTIAL — VM stop/start, volumes and daemon ID persist; restarts are detectable from container state, not from daemon ID; macOS reboot, sleep/wake and power loss not tested | `feasibility.md:958-961`, `feasibility.md:994` (B4) |
| Non-interactive credential provisioning | PARTIAL — `env` and `fd` sources verified on the host and stdin hand-off on Desktop and dind; system keychain, service keychain and `launchd` context UNVERIFIED | `feasibility.md:996` (E3, E8b, B6) |
| arm64 digest-pinned worker images | VERIFIED — native `aarch64`, no emulation | `feasibility.md:965`, `feasibility.md:997` (B5) |
| amd64-only images | NOT SUPPORTED — fails closed (`exec format error`); Rosetta UNVERIFIED | `feasibility.md:965`, `feasibility.md:998` (B5) |
| Linux rootless Docker as systemd user service with linger | UNVERIFIED on a Linux host — systemd user-slice delegation of `cpu memory pids` observed only inside the Lima guest | `feasibility.md:919` (B2); `design-review.md:35` (rootless untested) |
| Linux rootful Docker, service user in `docker` group | PARTIAL — daemon-level parity observed on `docker:dind` (overlay2, Linux kernel), not on a Linux host; root-equivalent by design | `feasibility.md:293-330` (E9); `plan.md:351-352` |
| Controlled egress for cloud-connected autonomous workers | UNVERIFIED — not evaluated; `unrestricted` is not an approved production profile | `spec.md:114-119`; `plan.md:493` (AC-4.5); `feasibility.md:921` (B2 positive control) |

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** an isolation or availability property is attributed to a boundary that does not stand between the adversary and the asset. The boundary is drawn around the name an operator can see ("the WellForge account", "the socket", "the VM", "the daemon on this Mac") rather than around the principal that can actually act on the protected thing. A process running under the protected party's own uid, a daemon or mount that reaches across the line, or a dependency on a user session that the unattended path silently inherits, each defeats the claim, and nothing in the success path reports it.

The symmetric cases are where this recurs:

- **Same uid, both directions:** a socket with mode 0600 or a 0700 directory is a boundary only against other uids. The operator's own processes can open the daemon socket (read of the identity and control path) and can rewrite a socket path so that "not found" reads as "gone" and "found" reads as trusted (`design-review.md:10`, F1; `design-review.md:14`, F5). Recognise it wherever the adversary and the protected party are the same account.
- **Inbound and outbound mounts and forwards:** a VM mounted from the operator's home is a read path from the boundary to the operator's secrets; a published port or a forwarded socket is the write path in the other direction (`feasibility.md:928-929`, B2). The template's default `~` mount and `portForwards` are both instances of the same shape. Recognise it in any `--mount`, `-v`, `-p`, `portForwards`, `--network` or socket forward, whichever direction it points.
- **Control plane location relative to the workers:** placing the state store and the credential resolver inside the same blast radius as the untrusted workers (the VM, the daemon) moves the protected party into the adversary's reach, even though it hides them from other local processes (`feasibility.md:948`, B3). Recognise it whenever "isolated" is claimed for a component that shares a kernel, a daemon or a filesystem with the workers.
- **Session-scoped dependencies:** a runtime that exists only while a GUI session is open is available to the operator and absent to the service. The mirror failure is a fallback: when the isolated runtime is missing, run on the trusted host instead. Both turn "unavailable" into a silent change of profile. Recognise it in any boot path, daemon start, login item, or `if not reachable, run locally` branch.
- **Configuration written into the boundary:** the template that creates a VM, its mounts and its forwards is a write into the boundary performed at provisioning time; a default that is safe for a developer laptop becomes a leak for an unattended worker. Recognise it wherever a generated default is accepted without being checked against the profile.

## Options rejected

### Option A — Architecture (1) with a service identity, and rootless Lima (chosen)

Native control plane as `_wellforge`; rootless Lima VM owned by `_wellforge`, `vz`, `--mount-none`, LaunchDaemon autostart at boot; Linux uses the same identity with rootless Docker.

**Pros:** Only a different macOS uid is an OS-enforced boundary (`feasibility.md:952`, B3). The WF-007 store and the credential resolver stay outside the VM. Rootless keeps the daemon non-root in the guest and avoids the VM-host listener reach observed for rootful `--internal` networks (`feasibility.md:930`, B2 item 3).

**Cons:** Requires a root-provisioned service user and LaunchDaemon, which are UNVERIFIED. Data must be shipped into the VM by copy, not by mount. The control plane is still a same-uid target for the VM's own owner until the service identity exists.

### Option B — Architecture (2): control plane and workers inside the Linux VM (rejected)

**Pros:** Socket is guest-only, nothing forwarded, the macOS home is not visible.

**Cons:** The WF-007 store and the credential resolver live in the same blast radius as the workers' daemon, so a runtime escape reaches them (`feasibility.md:948`, B3). Any macOS process of the same uid can still `limactl shell` as the guest user with passwordless sudo, so the VM does not isolate from the owning uid either (`feasibility.md:945`). Adds data-shipping work for repositories and credentials.

### Option C — Docker Desktop as the autonomous runtime (rejected)

**Pros:** Already installed on the maintainer's Mac; verified in a logged-in session (`feasibility.md:986`).

**Cons:** The engine and VM are user-session processes started by the GUI app; before login the `/var/run/docker.sock` symlink dangles (`feasibility.md:979`, B7). Survival across logout and cold-start behaviour were not observed (`feasibility.md:830`). The `desktop-linux` context cannot be relied on under explicit endpoints (`design-review.md:14`, F5). Kept as a trusted-development runtime only.

### Option D — Mandatory root Homebrew for the control plane and Lima (rejected)

**Pros:** A single, familiar package path for administrators.

**Cons:** Not needed. Lima installed as a user-level Homebrew formula with no sudo (`feasibility.md:880`, B1), and the plan does not mandate any package manager or root installation when equivalent separation is achieved (`plan.md:338`; `spec.md:98`). Mandating it would add a root-owned install path into the protected chain without adding isolation.

### Option E — A separate Linux machine for isolated Linux workers (rejected)

**Pros:** Strongest separation from the Mac and its operator.

**Cons:** Excluded by the maintainer's platform decision: isolated Linux workers on macOS run through a compatible container runtime, with no separate Linux machine (`spec.md:101-104`).

### Option F — A custom hypervisor or container runtime (rejected)

**Pros:** Full control of the isolation boundary.

**Cons:** Excluded as a non-goal; WF-008 uses a Docker-compatible daemon behind an explicit endpoint and does not build its own runtime (`spec.md:500`; `spec.md:491`, D5). The protected-path and daemon-identity rules apply to any Docker-compatible daemon, so the reference does not depend on a specific product.

## Consequences

**Positive:**
- The protected party (control plane, WF-007 store, credential resolver) is outside the workers' runtime on the reference macOS configuration, and only a different macOS uid is claimed as an OS-enforced boundary.
- Profiles are explicit: an isolated request that cannot satisfy the autonomous profile fails with `backend_unavailable` and never falls back to `host` (`plan.md:485`, AC-1.2).
- The Linux and macOS references share one identity model, one daemon-trust rule (explicit endpoint, daemon ID recorded) and one protected-path check.

**Negative / trade-offs:**
- Provisioning requires an administrator, one sudo step for the boot LaunchDaemon, and a service user. This is a human step by design (US-12 allows provisioning with a human; `spec.md:446-458`).
- FileVault and macOS availability bound WellForge availability. After an unplanned reboot with FileVault on, the Mac waits at pre-boot authentication until a person types a password (`feasibility.md:901`).
- Rootless Lima on macOS does not hard-quota disk-backed volumes; disk is monitored, not prevented (`plan.md:467-472`; AC-11.4).

**Risks:**
- The LaunchDaemon, the Virtualization.framework run under a non-GUI service user, and boot recovery are UNVERIFIED. Mitigation: WF-009 prerequisite; no macOS autonomous production claim before they are verified.
- Same-uid compromise of the service identity is out of scope and defeats the profile; the protected-path check detects misplaced files but does not prevent a process already running as the service user from acting (`spec.md:83-86`).
- Lima's default template mounts `~` and forwards ports. Mitigation: `--mount-none`, no `portForwards` except the socket, and an assertion of empty `PortBindings` for every run container (`plan.md:476-479`; AC-5.8).
- Docker Desktop may be started by an operator on the same Mac as an unattended worker. Mitigation: Desktop is excluded from the autonomous profile and its context is never read (`design-review.md:14`).
- Restarts are not visible through the daemon ID. Mitigation: restart is inferred from container state; a changed or unavailable daemon yields `unknown`, never verified termination (`plan.md:408-417`; AC-7.6).

## Limitations

- Evidence comes from one Mac (Apple silicon, macOS 26.3, FileVault off, Lima 2.3.0 with `vz`, Ubuntu 26.04 guest) and one Docker Engine version (29.10.1) in the guest. Other Lima drivers (`qemu`, `krunkit`), other guest distributions, Rosetta and multi-VM concurrency were not exercised (`feasibility.md:1010`).
- The Linux reference was not exercised on a Linux host. Rootless behaviour was observed only inside a Lima guest; rootful parity was observed only on `docker:dind` (`feasibility.md:293-330`, E9).
- macOS reboot, sleep/wake, power loss, `limactl stop --force`, FileVault-on behaviour, a LaunchDaemon running Virtualization.framework for a non-GUI user, and creation of the `_wellforge` user were not exercised (`feasibility.md:961`, B4; `feasibility.md:1010`).
- No real harness (Claude Code or Codex) has run under the autonomous profile. AC-3.9 keeps this as a blocking prerequisite before WF-009 rollout (`plan.md:490`).
- Controlled egress is not evaluated. `unrestricted` is a reduced-guarantee profile and is not approved for untrusted cloud-connected workers (`spec.md:114-119`; `plan.md:493`).
- Protected-path checks are specified in this ADR but not implemented or tested.
- The isolation claim against the operator's own uid is not made for any configuration; it holds only once the service identity is provisioned and verified.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
