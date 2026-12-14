---
id: 20261211
slug: autonomous-deployment
status: done
done: 2026-12-13
approved: 2026-12-11
approved_by: maintainer (WF-008B design approval and bounded implementation, decisions D1-D6, 2026-12-11)
rigor: production
risk: critical
profile: full
created: 2026-12-11
envelope:
  preauthorized:
    - local commits on branch wf008b-autonomous-deployment
    - push of branch wf008b-autonomous-deployment to origin and reading its CI, after a secret and unintended-artifact check
    - non-privileged staging-root tests and fake-engine tests on this node
    - GitHub-hosted Linux CI jobs that install into the ephemeral runner (systemd, sudo), synthetic credentials only
  budgets:
    fix_rounds: 2
    review_rounds: 1
    usd: 0
---

# WF-008B: autonomous deployment

## Goal

Turn a Linux host into a protected WellForge execution node that runs and recovers with nobody at a terminal. (The
original goal also named macOS Apple-silicon hosts; see the scope amendment below.) Humans govern it (provisioning, credentials, approvals); they do not operate it. WF-008A already
checks a node and refuses when it is not protected; WF-008B creates what those checks require.

## Problem

WF-008A's autonomous gate fails on every real machine. Nothing creates the service identity, the protected
installation, the service definitions, the boot-started runtime, the `node.json`, or the credentials an unattended
service can read (ADR `20261207-reference-deployment` §4). WF-009 runs only in the foreground, under the operator's uid,
and leaves service installation to WF-008B. On the reference Mac, `/opt/homebrew` is writable by the operator, so no
Homebrew binary can be part of the trusted closure.

## Scope amendment (maintainer, 2026-12-12, decision A19)

- **Linux** is the supported autonomous target for this milestone.
- **macOS** remains a supported **trusted-development** platform.
- **Native macOS autonomous deployment is deferred**: an outstanding capability, not a passed acceptance criterion. On
  the real host the Virtualization.framework VM service, spawned by launchd outside the verified privilege drop, carried
  the directory groups `[12, 61, 100, 309, 701]`, so the identity boundary did not hold. That failed acceptance evidence
  is retained as FAIL (evidence.md) and is not re-marked. The macOS implementation (A16, A18) and its evidence are kept,
  disabled by the platform gate (AC-13).
- macOS cells of AC-1 to AC-7 below are therefore historical: they were exercised up to the failure and are not part of
  this milestone's pass criteria. Follow-ups (QEMU/HVF feasibility, a Linux guest on a Mac as an externally managed node)
  are recorded in decisions.md and are not in scope.

## Runtime amendment (operator, 2026-12-14; recorded by WF-008C)

The Linux worker runtime's deployment contract is amended: the node's dedicated rootless dockerd runs the **classic
image store** (containerd snapshotter disabled, `overlay2`), from a root-owned daemon configuration passed with
`--config-file`, so no user configuration can override it. Install, verify, doctor and service readiness enforce the
store the daemon actually reports; an existing node holding resources under another store is never switched
automatically and needs the explicit migration. The image-identity model (config-digest Ids), provenance, pinning and
the A1 checks are unchanged; Docker Desktop and the Mac host are untouched. It is a bounded compatibility decision:
containerd-aware image identity is a future requirement. Decision and context:
`specs/20261211-controlled-egress/decisions.md` ("Docker image-store compatibility") and its integration.md §7.16;
operations: `docs/NODE-DEPLOYMENT.md` ("Image store").

## Definitions

- **Node.** One host, one node: exactly one control-plane service and one worker runtime (D5).
- **Service identity.** `_wellforge` on macOS, `wellforge` on Linux. A dedicated, non-admin account with no shell and
  no GUI session. The control plane and the worker runtime (the Lima VM or rootless dockerd) both run as this identity (D1).
- **TCB.** The host administrator, the kernel, the service identity, the protected installation, and the worker runtime
  (VM, hypervisor integration, container daemon). Workers and repository content are outside it.
- **Protected installation.** A release tree that is root-owned and not writable by group or other. It comes from pinned
  upstream artifacts and the WellForge sources of one commit, and is installed only from a copy whose digest was verified
  with a system tool (D5).
- **Credential slot.** A named credential (`ANTHROPIC_API_KEY` is the reference slot) that the node configuration
  declares. Its value is never on disk in plaintext, never in argv or environment, and never in logs, traces, the store or git.
- **Privileged provisioning** vs **normal operation.** Provisioning is a separate, operator-authorized administrative
  act (sudo). Normal operation needs no human input, no TTY, no GUI and no Keychain unlock. The only privileged code in
  normal operation is the macOS credential bootstrap (D2), which ends when it drops privileges.

## User stories and acceptance criteria

The canonical source for each requirement is this list. Each AC names its evidence in `plan.md` §9.

### US-1: Repeatable protected deployment (AC-1, AC-3)

- **AC-1.** `forge-node stage` assembles a release bundle from pinned artifacts (two independent sha256 sources each) and
  the WellForge sources, deterministically, with a `SHA256SUMS` and one bundle digest. `install` runs only from a
  root-owned copy whose `SHA256SUMS` a system tool (`/usr/bin/shasum` or `sha256sum`) verified against the expected
  digest. `plan` prints every privileged operation before any is performed. `install` is idempotent; `verify` and
  `uninstall` exist; there is no automatic upgrade. Evidence: staging-root tests (both platforms), the Linux CI install
  job, and the macOS provisioning window.
- **AC-3.** After installation, every executable, library and configuration file of the release, the service definitions
  and the node configuration pass the WF-008A path rule (owner root or service, not group/other-writable, no ACL, the whole
  parent chain). The complete native closure is checked by WF-008A's static parser (`closure.second_stage`), including
  dynamically resolved libraries and search-order directories. A worker-writable or operator-writable path anywhere in the
  closure fails `verify` and `doctor`. A copied Homebrew binary is never accepted as trusted.

### US-2: Separated identities (AC-2)

- **AC-2.** The service identity exists, is not in an admin group, has no login shell, owns no console session and is
  not the operator. WF-008A `check_invocation` passes for it and refuses the operator. Workers run only in containers in
  the worker runtime. They receive no runtime socket, no host mount, no privileged capability, and nothing from the
  control-plane state. The `_wellforge_ops` (macOS) / `wellforge-ops` (Linux) group gives an operator transport access
  to the IPC directory only: no access to the state directory, logs or credentials.

### US-3: Unattended start, restart and recovery (AC-4, AC-5, AC-8)

- **AC-4.** The service definitions start the control plane and the runtime at boot without a login (LaunchDaemons;
  systemd system unit plus a lingering user unit). Startup is bounded. A transient prerequisite (runtime not yet up) exits
  with 75 and is restarted at a throttled rate (≥ 30 s). A permanent refusal (closure, identity, configuration, missing
  credential) exits with 0 and records `phase: refused` plus its reason in the status file, so the service manager does not
  restart it. The real launchd and systemd behaviour is observed, not assumed.
- **AC-5.** A running service and its runtime survive the operator's SSH session ending (macOS: the real host; Linux: CI).
  Logout and reboot tests run only in a separately authorized window.
- **AC-8.** After a restart the service hands over to the existing recovery: WF-007 `recover` and WF-008A `reconcile`,
  through WF-009's scheduler once integrated. WF-008B adds no second recovery state machine. A boot-session change is a
  barrier input only; it never marks a remote resource or an external effect reconciled. No task is dispatched before
  recovery. Fault injection (SIGKILL mid-attempt, then restart) leaves no duplicated effect.

### US-4: Explicit prerequisites (AC-6)

- **AC-6.** A missing, locked, unreadable or oversized credential; an unregistered runtime; a closure finding; an
  identity mismatch: each fails within a bounded time, with a named code and an operator action. Nothing waits
  indefinitely, prompts, or falls back to another credential source, the host backend or a weaker policy.

### US-5: Non-interactive credentials (AC-7, amended under D3)

- **AC-7.1 Protected non-interactive provisioning.** An administrator stores a slot through `forge-node credential set`.
  The value is read from a pipe or a no-echo prompt, never from argv. At rest it sits in the macOS System Keychain or a
  systemd encrypted credential. The service obtains it at start with no GUI, TTY or authorization prompt. Missing, locked
  or inaccessible fails with `credential_unavailable`. The macOS mechanism is the reference only after the D2 proof
  (plan §5.3) passes on the real host.
- **AC-7.2 Delivery to the authorized harness.** For each authorized attempt, the slot's value reaches only the granted
  worker, through WF-008A grants (`fd`), and stays available for later attempts without re-reading the source (plan §5.4).
  Verified by digest comparison inside a worker with a synthetic value; never by echoing it.
  - *Amended 2026-12-13 (maintainer, D3 amendment in decisions.md):* the worker-delivery and in-worker verification
    part of this criterion is transferred to WF-008C AC-6.2 / I15. WF-008B keeps the protected provisioning, storage,
    access and integrity obligations of the slot, including its availability for later attempts without re-reading
    the source. The text above is the original criterion.
- **AC-7.3 Local harness readiness, where supported.** Readiness is checked through the harness's local status
  command inside the worker. It is reported `not_exercised` when the verified worker image carries no harness.
  A local status command is never treated as proof that a model API accepted the credential.
- **AC-7.4 Authenticated model execution.** Not in WF-008B. It is a mandatory integration scenario for WF-008C or the
  later authorized cloud rollout. No paid call, no network enablement and no change to the WF-008A capability gate is made
  to approximate it.
- Personal OAuth tokens (`CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`) are refused as node slots. Slot names are
  otherwise provider-independent and subject to the WF-008A name rules.

### US-6: No regression, no premature cloud execution (AC-9, AC-10)

- **AC-9.** Trusted-development execution is unchanged. The existing forgeworker, forgerun and native/full profile
  suites stay green, and nothing in WF-008B is loaded on a trusted-development path.
- **AC-10.** Nothing in WF-008B can enable an `unrestricted` or egress-bearing policy on an autonomous node.
  `doctor` reports `cloud_connected: unavailable (WF-008C)`. A test pins that no installer, configuration or service path
  writes or accepts one.

### US-8: Platform scope and Linux runtime identity (AC-13, AC-14; scope amendment 2026-12-12)

- **AC-13. Fail closed outside the supported platform.** One policy table (`forgeworker/support.py`) decides where
  autonomous execution is supported. Every entry point that can provision, start or dispatch an autonomous node refuses on
  an unsupported platform before reading a bundle, configuration, account or credential: the `forge-node` autonomous
  commands, the root bootstrap and launcher, the node service, and WF-008A `check_invocation`. `install` and `doctor` name
  the code (`unsupported_platform` / `capability_unavailable`, reason `autonomous_deferred`), the scope amendment and the
  action (deploy on Linux). No flag, environment variable or configuration key can enable it. Trusted development on
  macOS is unaffected.
- **AC-14. Linux runtime identity from kernel credentials.** The node verifies the actual kernel credentials (all four
  uids and gids, supplementary groups, capabilities, cgroup, user-namespace maps) of the node service, the user manager,
  rootlesskit and its helpers, rootless dockerd and containerd and the processes they start, accepting only the service
  identity on the host and only the account's subordinate ranges inside its user namespace. An unexpected identity, group
  or process fails closed before `ready` (and is re-checkable before every dispatch). Configuration or account metadata
  is never accepted as proof. Real evidence: an independent `/proc` reader agrees; actual file access is probed with
  negative controls (foreign, root and `adm` groups) and a positive control; a group added to the account makes the node
  refuse. Restart, recovery, isolation, credential and protected-runtime guarantees are unchanged.

### US-7: Integration and evidence (AC-11, AC-12)

- **AC-11.** After WF-009 merges: the control-plane service runs WF-009's scheduler in a `scheduler` session on the
  autonomous node. Its gateway socket lives in the separate IPC directory, with explicitly verified owner, group and mode.
  Operators reach it through `_wellforge_ops` transport. Authorization comes only from the kernel peer uid checked against
  the root-owned operator configuration. Workers cannot reach it, and WF-009's disconnected-peer fix is preserved. This is
  implemented only after WF-009's merged contracts have been inspected.
- **AC-12.** `docs/NODE-DEPLOYMENT.md` states the platform limitations: FileVault and preboot, the same-uid runtime
  residual, and Keychain caller isolation. A reproducible evidence record names, per AC, the environment where it was
  exercised. An AC not exercised in its required environment is reported as such, never as passed.

## Non-goals

- WF-008C egress enforcement, WF-010 policy and approvals, WF-011 attestation, WF-016 fleet management.
- Image building (images are pulled by authorized digest), general worker toolchain provisioning, automatic upgrades,
  more than one node per host, a separate VM identity, any change to the Docker socket trust policy.
- A second scheduler, a second recovery state machine, a persistent root broker, a plaintext credential file.
- Native macOS autonomous deployment in this milestone (deferred, A19), a QEMU/HVF driver, or a Linux guest VM on a Mac
  as a node: recorded follow-ups, each needing its own authorization and evidence.
- Disabling FileVault, changing Tailscale or Remote Login, or any host-level change outside an authorized provisioning window.

## Open questions

- Can a QEMU/HVF VM on macOS run with every host process inside the identity boundary? Decided only by the minimal
  feasibility experiment (decisions, follow-ups), not assumed.
- Trust boundary for a Linux guest on a Mac Studio operated as an externally managed node.

None blocking this milestone. Outcomes that the real-host window decides are named in plan §11 (D2 proof, Lima under launchd as a
non-GUI user, the Lima host socket mode).
