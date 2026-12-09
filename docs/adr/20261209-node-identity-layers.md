# 20261209 - A Node Is Bound by Layered Identity; Reprovisioning Never Transfers Attempts

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/node.py`, `runtime.py`)

---

## Context

Attempts, obligations and fences refer to a specific node. If a state directory or a disk is copied (Migration Assistant, Time Machine, rsync, a VM clone) a second machine could act on the first machine's obligations, or a restored daemon could be taken for the original.

## Decision

The node is identified by **layers**, each compared with the record in the protected `node.json` and with the attempt binding before every operation (`node_identity_mismatch`; `wrong_node` for an attempt bound to another node uuid):

- a random node uuid and the state file's identity (macOS device, inode, birth time; Linux device, inode);
- the physical host (macOS `gethostuuid` / IOPlatformUUID; Linux a root-owned copy of the DMI product uuid written by WF-008B, absent is `unverifiable`);
- the OS installation (macOS APFS volume uuid of `/`; Linux `/etc/machine-id`, copyable and stated);
- the Lima instance disk identity bound to the host layer;
- per runtime: the daemon id, the endpoint and a sentinel volume nonce, and the `daemon_epoch` (the id of the running epoch canary).

`node_boot_session` is **not** a binding layer: it is a barrier input. On macOS it is `kern.bootsessionuuid` only; `kern.boottime` is diagnostic and never establishes a boot epoch (plan 19 B1), so a stepped system clock is not a reboot. `node.json` is the only source of the profile, service uid and operator uid. **Reprovisioning** mints a new node uuid and binding with a mandatory `authorized_by` and **never transfers** attempts or obligations: those bound to the old binding can only be retired, never reconciled from the new node. An unavailable layer is `unverifiable` and fails the autonomous gate.

## Failure shape

An identity that can be copied with the thing it identifies authorizes the copy. A single layer (machine-id, a file) is a label, not a binding.

## Options considered

### Option A - Layered binding with a barrier-only boot session (chosen)

### Option B - Machine-id-only identity (rejected)

**Rejected.** `/etc/machine-id` and a state file are copied with the machine's contents; a clone would pass.

### Option C - A central identity service or TPM attestation (rejected)

**Rejected** as scope: no distributed coordination, centralized attestation or TPM in WF-008 (M scope freeze).

## Consequences

**Positive:** file-level copies and moves onto other Macs are detected; a rebooted node is distinguished from a different node.

**Negative / limitations:** a faithful block-level clone of a Linux node or VM or of a daemon data root after the sentinel existed is not distinguishable; macOS hardware binding detects clones onto other Macs only; the state-file identity is copyable; a store rollback is detected only when the runs root survives it (`store_corrupted` when a journal names an attempt or obligation the store lacks), a rollback that includes the runs root is undetected; cross-node migration is WF-016.

## History

- **2026-12-09.** Written from plan.md section 8.9, 15, 19 B1 and the final code (T15). Block-level clones remain undetected and are stated, not claimed away.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
