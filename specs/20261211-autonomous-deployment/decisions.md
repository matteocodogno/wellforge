# Decisions: WF-008B autonomous deployment

Maintainer decisions are binding. Agent decisions are routine choices that the 2026-12-11 approval authorized.

## Maintainer (2026-12-11, design approval)

- **D1. Runtime identity.** Lima runs under `_wellforge` (macOS) and rootless dockerd under `wellforge` (Linux). Both are
  trusted infrastructure inside the TCB. There is no separate VM identity and no change to the Docker socket trust policy.
  The residual is documented: a runtime escape is a control-plane compromise. Workers get no runtime socket, no host
  mount, no privileged capability and no control-plane state.
- **D2. macOS credential bootstrap.** Approved conditionally: a minimal privileged bootstrap that reads the System
  Keychain becomes the reference only after the five-part proof (plan §5.3) passes on the real host. Trusting
  `/usr/bin/security` in an ACL is not evidence of caller isolation. There is no persistent root broker and no plaintext
  fallback. If the proof fails, that part stops and the smallest viable alternative is presented. Linux: systemd
  encrypted credentials, subject to verified platform support.
- **D3. Credential type.** `ANTHROPIC_API_KEY` is the reference organizational credential, and the model stays
  provider-independent. No personal OAuth collection or persistence. AC-7 is split into 7.1–7.4; WF-008B verifies 7.1–7.3
  where supported; 7.4 is a mandatory WF-008C/cloud-rollout scenario. Synthetic credentials only, no paid calls, no
  weakening of the capability gate.
- **D4. Host provisioning.** Independent implementation and non-disruptive verification are approved. Real privileged
  provisioning of the Mac Studio is a separate checkpoint (no users, system directories, LaunchDaemons, System Keychain,
  Lima instance, security settings, service restarts, reboot or logout until approved). Lima 4 vCPU / 6 GB / 20 GB is
  accepted for planning. FileVault is preserved and is never a prerequisite to disable; boot recovery classes A/B/C are
  documented.
- **D5. Scope.** One node per host. Images are pulled by authorized digest with provenance. No image build, no general
  toolchain provisioning, no automatic upgrade, no fleet. Upstream artifacts are pinned and verified, and Homebrew copies
  are never trusted. Install goes through an independently verified privileged path. Upgrade requires quiescence, and
  rollback never crosses an incompatible schema.
- **D6. Gateway.** The direction is a dedicated `_wellforge_ops` group and a group-accessible socket in a separate IPC
  directory. Group membership is transport only; authorization comes from the kernel peer uid checked against the
  protected operator configuration. It is implemented only after WF-009 merges.

## Agent (routine, authorized)

- **A1.** Permanent refusals exit 0 with `phase: refused` in the status file. Transient failures exit 75. This is the
  only mapping that stops launchd's `KeepAlive={SuccessfulExit:false}` from restarting a refusal, and it is used on Linux
  too, so there is one rule.
- **A2.** Our own LaunchDaemon for Lima, not `limactl autostart`. The generated plist would name the operator-writable
  Homebrew `limactl`.
- **A3.** Git is not bundled: macOS uses the root-owned CommandLineTools git (the `/usr/bin/git` xcrun shim is refused),
  Linux uses the distro git. Docker packages on Linux are an administrator prerequisite that `doctor` checks.
- **A4.** python-build-standalone `cpython-3.13.18+20261208` (two days old at pin time, the same 3.13.18 the repo's
  mise uses) and Lima 2.3.0. Each sha256 is recorded from two upstream statements: the release `SHA256SUMS` and the
  GitHub asset digest.
- **A5.** `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` are refused as node slots (D3, no personal OAuth).
- **A6.** The writer of the credential hand-off is double-forked, so no root process outlives the payload write and no
  zombie stays under the service.

## Design review (2026-12-11, one independent review, APPROVE WITH CHANGES)

All eight blocking findings were folded into plan.md before implementation. B1: the bundle has no symlinks and the
system-tool step verifies the inventory, not only the hashes. B2: the expected digest comes from CI for the same commit.
B3: root never writes under a service-owned path; refusals go through `service --refused`. B4: deterministic refusals
exit 0. B5: systemd 243 is not restarted and is mapped to `credential_unavailable`. B6: the interpreter path is stable
across releases; an interpreter change is refused until WF-008A gains an update operation (recorded debt). B7: WF-007's
own terminal predicates, one schema version, the point of no return, the scheduler lock. B8: the pinned step order.
Non-blocking N1-N12 were applied, or recorded as T12 notes. N11 renamed the root configuration to `deployment.json`.
