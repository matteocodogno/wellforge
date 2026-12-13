# 20261211 - A Node Is Deployed from a Verified Bundle by an Independent Privileged Path; Credentials Reach the Service Without a Prompt, a Broker or a Plaintext File

**Date:** 2026-12-11  
**Status:** Accepted (WF-008B implemented for Linux nodes, with WF-009's scheduler as the node's target, decision A21; unattended macOS nodes are deferred, decision A19, and the paused macOS installation stays out of scope)  
**Deciders:** WellForge maintainer (WF-008B owner; design approval 2026-12-11, decisions D1–D6 in `specs/20261211-autonomous-deployment/decisions.md`; routine agent decisions A1–A21 under that approval)  
**Project:** wellforge (`wellforge-plugin/scripts/forge-node.py`, `forgenode/`: `bundle.py`, `manifest.py`, `install.py`, `identity.py`, `lifecycle.py`, `services.py`, `bootstrap.py`, `secrets.py`, `proof.py`, `service.py`, `images.py`, `doctor.py`)

---

## Context

WF-008 checks a node and fails closed: its container guarantees hold only on an `autonomous_isolated` node whose protected installation, identity, runtime and images exist (`docs/adr/20261209-protected-standalone-python.md`, `docs/adr/20261207-reference-deployment.md`). Nothing built them. WF-008B is the code that does, on one macOS (Apple silicon) or Linux host, unattended across reboots, with an organizational credential that must reach the service with no GUI, TTY or authorization prompt — and without weakening a single WF-008A check.

## Decision

- **D1. Identities and the TCB.** The control plane and its runtime run as one service identity: `_wellforge` on macOS (Lima runs under it), `wellforge` on Linux (rootless dockerd runs under it). Both are trusted infrastructure inside the TCB; there is no separate VM identity and no change to the Docker socket trust policy. **The residual is stated, not claimed away: a VM, hypervisor or rootlesskit escape is a control-plane compromise.** Workers get no runtime socket, no host mount, no privileged capability and no control-plane state. `doctor` reports this residual on every run. Ids are explicit and chosen from 300–499 (A10), so `plan` prints them before anything is created; a pre-existing account is reused only with exactly the required attributes, otherwise `identity_conflict`.
- **D2. macOS credential bootstrap — conditional.** A minimal privileged bootstrap (`forge-node.py bootstrap`, launched as root by `dev.wellforge.node.plist`) reads the declared slots from the System Keychain through `/usr/bin/security`, hands them over a pipe written by a double-forked root writer (A6: no root process outlives the payload write), drops to the service identity and execs the service. There is no persistent root broker and no plaintext fallback, and root never writes under a service-owned path (review B3). **It becomes the reference mechanism only after the five-part proof of plan §5.3 passes on the real host** (no prompt; unauthorized caller denied with the same binary; no leak; explicit failure; no redirection). Trusting `/usr/bin/security` in an item ACL is not evidence of caller isolation. **Named fallback if the caller-isolation row fails:** that part stops, and the smallest viable alternative is presented — a dedicated file keychain in a root-only 0700 directory, opened by the bootstrap, whose isolation rests on file permissions and which must pass the same table. The proof tooling (`forgenode/proof.py`) exists and is exercised with fakes only. `credential set` cannot name the keychain in argv (A9: `security` prompts for a value only when `-w` is last), so it writes root's default keychain and then requires the item in `/Library/Keychains/System.keychain` (`not_in_system_keychain` otherwise). **Linux:** systemd encrypted credentials (`systemd-creds encrypt --name=<NAME>`, `LoadCredentialEncrypted=`), read once from `$CREDENTIALS_DIRECTORY`, subject to verified platform support.
- **D3. Credential type and AC-7.** `ANTHROPIC_API_KEY` is the reference organizational slot; slots stay provider-independent and follow the WF-008A name rules. Personal OAuth is never collected or persisted: `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` are refused as node slots (A5, `slot_refused`). AC-7 is split: 7.1 protected non-interactive provisioning, 7.2 delivery to the authorized worker through WF-008A grants, 7.3 local harness readiness where supported — verified by WF-008B where the platform supports them; **7.4 authenticated model execution is not in WF-008B** and is a mandatory WF-008C/cloud-rollout scenario. Synthetic credentials only, no paid calls, no weakening of the capability gate. A value lives in a service-memory `Vault`, filled once at start and never consumed; it never reaches argv, environment, logs, errors, the status file or the store.
  **Amended 2026-12-13 (maintainer, D3 amendment in `specs/20261211-autonomous-deployment/decisions.md`):** the worker-delivery and in-worker verification part of 7.2 (the value reaching only the granted worker through WF-008A grants, checked by digest inside it) moved to WF-008C AC-6.2 / I15, after the official evaluation at `c5b90fb` failed on it (65.5, kept as history). WF-008B keeps the protected provisioning, storage, access and integrity of a slot, including the vault keeping the value for later attempts without re-reading the source. The text above is the original decision.
- **D4. Host provisioning is a separate checkpoint.** Independent implementation and non-disruptive verification are approved; privileged provisioning of the real Mac (users, system directories, LaunchDaemons, System Keychain, Lima instance, security settings, restarts, reboot) needs its own approval. Lima 4 vCPU / 6 GB / 20 GB. FileVault is never changed and never a prerequisite to disable; `doctor` reports boot-recovery class A/B/C.
- **D5. Scope; the bundle and its root of trust.** One node per host; no image build, no general toolchain provisioning, no automatic upgrade, no fleet. Upstream artifacts are pinned (A4: python-build-standalone `cpython-3.13.18+20261208`, Lima 2.3.0, each sha256 from two upstream statements) and Homebrew copies are never trusted. `forge-node stage` builds a **deterministic** bundle from committed, git-tracked sources only (regular files and directories, canonical modes, no symlinks: B1); its digest is `sha256(SHA256SUMS)`, so the same commit, artifacts and platform give the same digest anywhere. **The root of trust is the CI-published digest for the same commit (B2)**: the operator copies the bundle into a root-only `incoming/` and verifies inventory and hashes with sealed system binaries before the bundle's own interpreter runs `install --expect-digest`. A digest computed only on the operator's machine is not accepted. Images are pulled by authorized digest only (`name@sha256:…`; a tag is refused) and get the WF-008A provenance record, which `forgeworker.images.verify` must accept. Upgrade requires quiescence, and rollback never crosses an incompatible store schema.
- **D6. Gateway direction.** A dedicated ops group (`_wellforge_ops` on macOS, `wellforge-ops` on Linux) and a group-accessible socket in a separate IPC directory (service-owned, group ops, 0750, not writable by operators). Group membership is transport only; authorization is the kernel peer uid checked against the protected operator configuration. **Implemented only after WF-009 merges (T12)**; today the IPC directory holds only the status file.
- **Recovery is reused, not re-implemented.** Attempt, obligation and runtime recovery stay WF-007's and WF-008A's; WF-008B's service hands over to WF-009's scheduler (target `scheduler`, T12, A21), whose serving sequence runs recovery before any dispatch, and its quiescence check opens each WF-007 store read-only and judges it with WF-007's own terminal predicates (B7).
- **A1. One exit rule, no restart storm.** A permanent refusal exits **0** with `phase: refused` in the status file; a transient failure exits **75**; an unexpected internal error exits 70. launchd's `KeepAlive={SuccessfulExit:false}` restarts every non-zero exit, so this is the only mapping that keeps a deterministic refusal from being restarted forever; Linux uses the same rule (and additionally does not restart 3 or 243, systemd's credential-load failure, mapped to `credential_unavailable`: B5).
- **A2.** Lima starts from our own LaunchDaemon, not `limactl autostart` (whose plist would name an operator-writable Homebrew `limactl`). Since A18 that LaunchDaemon runs a root launcher (`forge-node lima-launch`) that performs the same verified drop as the bootstrap and then execs `limactl` with a fixed argv and environment: launchd's `UserName` with `InitGroups=false` never calls setgroups(), so the job kept the account's directory groups. No root process outlives the exec.
- **A3.** Git is not bundled: macOS uses the root-owned CommandLineTools git (the `/usr/bin/git` xcrun shim is refused), Linux the distro git; Linux Docker packages are an administrator prerequisite that `doctor` checks.
- **A4–A10** (recorded in `decisions.md`): the artifact pins; the refused OAuth slots; the double-forked writer; `getgroups()` after the drop tolerated `everyone` and `localaccounts` on macOS (A7, superseded by A16: the drop reads the process credential's groups and tolerates none); the root bootstrap's larger-than-needed import surface through `forgeworker/__init__` (A8, recorded debt, same protected release); the keychain write path (A9); explicit Linux ids and subordinate ranges from 1000000000, a pending or ready task blocking quiescence, `deployment.json` kept across uninstall unless `--purge-state` (A10).
- **A11 (new). Restart-when-idle and the upgrade CLI are deferred to T12.** Plan §4 and §5.4 name `forge-node restart --when-idle` and an upgrade command; both need a drain through WF-009's gateway (ask the scheduler to stop dispatching, wait until idle), which does not exist before WF-009 merges. They are not implemented. Until T12, credential rotation and upgrade are: confirm quiescence with the lifecycle rules (`lifecycle.check_quiescent` and `sched_lock`), then stop the service through the service manager, and start it again after the change. A running service never re-reads its credential source, and a SIGTERM mid-attempt is never how a node becomes quiescent (N12).

- **A21 (T12, 2026-12-13). The WF-009 scheduler on the node, decided on the merged code (plan §10 N10).**
  - The target `scheduler` runs WF-009's scheduler in the `scheduler` session, unattended, as the service identity. The
    `runner` session stays refused on an autonomous node.
  - Both sessions share one serving sequence (`forgesched/serve.py`: lock, store, supervisor, recovery and reconcile,
    then the gateway, then the loop). The autonomous entry (`forgesched/autonomous.py`) only builds the configuration and
    checks the session.
  - The A20 kernel-credential check is the scheduler's `before_dispatch`. A refusal declines the task (no attempt is
    recorded), stops the loop and is re-raised, and the service writes `phase: refused`.
  - The gateway moves to `<ipc>/sched.sock`: service-owned, ops group, 0660, in the 2750 IPC directory. The group comes
    from the setgid directory, never from chown (the service identity is in no supplementary group). Owner, group, mode,
    one name and the bound inode are verified at bind and before every accepted connection.
  - WF-009's owner-only `operators.json` rule is replaced on the node by the root-owned file (root 0644, read with
    `read_protected`), in WF-009's `{uid, roles}` shape. Authorization stays the kernel peer uid; the group is transport.
  - The node gets no execution adapter. A credential may reach a harness only from the vault, and authenticated model
    execution is WF-008C's (AC-7.4), so nothing is dispatched until then.
  - A held `sched.lock` is transient (exit 75). The other scheduler refusals map to the node's closed codes.
  - B-1, the compiled-plan double read, was fixed in WF-009 (operator decision D1, 2026-12-13). T12 verified the
    invariant on the merged code: one bounded read, the same bytes persisted, WF-009's swap regression failing on the
    old code.
  - WF-009 security note L3 (approval scope digest without `plan_sha256`) needs no change: an approval names its run,
    and the store's `runs_binding_immutable` trigger keeps a run's `plan_sha256` fixed. On the node the store belongs to
    the service identity, which no operator runs as.

## Failure shape

A deployment that trusts what it is deploying: an installer that verifies a bundle with the bundle's own code, a credential path "protected" by an ACL that names a shared binary, a root helper that stays alive to serve secrets, or a service manager that restarts a deterministic refusal forever. Each looks like automation and is an unverified trust decision.

## Options considered

### Option A - Verified deterministic bundle, independent privileged path, minimal bootstrap conditional on a real-host proof (chosen)

### Option B - A persistent root credential broker (rejected)

**Rejected.** A long-lived root process that hands out secrets on request is a standing privileged attack surface; the bootstrap does one hand-off and no root process outlives it.

### Option C - A plaintext credential file as fallback (rejected)

**Rejected (D2).** If the Keychain proof fails, the fallback is a dedicated root-only file keychain proved by the same table, never a plaintext file.

### Option D - `limactl autostart` and Homebrew tools (rejected)

**Rejected (A2, D5).** Both point root-launched jobs at an operator-writable prefix.

### Option E - Personal OAuth tokens as node credentials (rejected)

**Rejected (D3, A5).** A node runs on an organizational API key; personal tokens are refused as slots.

### Option F - Non-zero exit for refusals (rejected)

**Rejected (A1).** launchd would restart a deterministic refusal in a loop; exit 0 with `phase: refused` stops it and leaves a readable reason.

## Consequences

**Positive:** the install is reproducible and checkable against CI; the credential never appears in argv, environment, logs or files written by WellForge; refusals are visible in the status file and `doctor` instead of a restart storm; WF-008A's checks are satisfied without being relaxed.

**Negative / limitations:** no real-host macOS evidence exists yet — the D2 proof and the plan §11 outcomes (Lima `vz` start under a LaunchDaemon, socket mode, the `limactl` entitlement, `getgroups()` after the drop, a cold boot) are pending the provisioning window, and **Keychain caller isolation is unproven until the D2 proof runs**; the same-uid runtime residual (D1) remains; no cloud-connected execution before WF-008C; no execution adapter runs on a node, so the integrated scheduler (A21) dispatches nothing before WF-008C, and a SIGKILL mid-attempt was exercised only on the shared serving core (WF-009 scenario s04), not on a real node; there is no published worker image to pull by digest yet; an interpreter change between releases is refused until WF-008A gains an update operation (B6, recorded debt); restart-when-idle and upgrade draining stay manual (A11; the upgrade refuses a non-quiescent store).

## History

- **2026-12-12, scope amendment (decisions A19, A20).** The real-host acceptance of the macOS path failed: the
  Virtualization XPC service that runs the Lima VM is spawned by launchd outside the verified privilege drop and keeps the
  account's directory groups. Linux becomes the autonomous target for this milestone; native macOS autonomous deployment
  is deferred (outstanding, not passed; the failure stays recorded) and gated off by one platform table at every
  autonomous entry point; macOS stays a trusted-development platform. On Linux the runtime identity is verified from kernel
  credentials (`/proc`), because an empty systemd `SupplementaryGroups=` keeps the groups `initgroups()` gives. The
  macOS Keychain bootstrap (Option A's macOS half) is kept in code but not adopted.
- **2026-12-11.** Written from `decisions.md` (D1–D6, A1–A10), plan.md §3–§8, §10–§12 and the implemented `forgenode` modules (T1–T8). A11 added: the drain-dependent restart and upgrade commands wait for WF-009.
- **2026-12-13.** A21: the WF-009 scheduler integrated on the node (T12), after WF-009 merged at 161a856.
- **2026-12-13.** D3 amended by the maintainer: AC-7.2's worker delivery and in-worker verification transferred to WF-008C (AC-6.2 / I15); WF-008B keeps provisioning, storage, access and integrity.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
