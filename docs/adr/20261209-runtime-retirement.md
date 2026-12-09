# 20261209 - A Lost Runtime Is Retired by Classified Evidence and Audit, Never by Time or a Human Statement Alone

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/runtime.py`)

---

## Context

If the Docker runtime that holds a task's resources is destroyed, its obligations can never be observed released and the task is blocked forever. Something must let a person decide, without fabricating a claim that the resources were removed.

## Decision

An administrator retires a runtime (`Runtime.retire`, non-interactive, `authorized_by`, an evidence class and reference, `confirm_runtime`) with one of three closed evidence classes: `decommissioned_by_control_plane` and `state_destroyed_observed` (the control plane itself observes no runtime process and the recorded persistent-state identity absent) and `attested_loss` (administrator attestation, the weakest class).

- **`attested_loss` is refused** (`retirement_refused`) while the recorded daemon is reachable with the same identity, even with its sentinel missing. Permission denied, a timeout, socket unavailability, a missing sentinel and an identity mismatch never independently establish loss (plan 19 C1).
- **Insufficient alone:** an unreachable daemon, a missing socket, a changed daemon id, elapsed time, a statement with no class.
- **Effects:** the runtime is `retired` in the node ledger (operations refused as `runtime_retired`), each store gets a `runtime_retirements` audit row and every non-terminal obligation of the runtime becomes `retired`. Retirement **discharges only** the "may still exist" release obligation for administrative task end and run close. It does not authorize a new attempt (G1 and G4 refuse retired obligations; the work is re-planned in a new run), does not resolve ordinary effects, does not erase credential exposures and is not observed termination.
- **Printed remaining uncertainties:** copies of the runtime (clones, backups, snapshots) may still run resources, external operations with granted credentials may continue, credentials stay valid until revoked.
- **Cleanup of a retired runtime that still answers** with the recorded daemon id (`Runtime.cleanup`) is administrative: removal by recorded id or by the nonce label of a recorded obligation, journaled `admin_cleanup`, never an observation and never release evidence.

## Failure shape

Unavailability read as decommissioning, or a person's say-so read as evidence that something stopped. The state "released" must come from an observation; the only human-attested path is a separate, weaker, audited state.

## Options considered

### Option A - `retired` with evidence classes, audit and a distinct state (chosen)

### Option B - Human or time-based release (rejected)

**Rejected.** A human `resolve` that sets `released`, or a timeout after which a lost runtime counts as gone, fabricates the one fact the gates exist to protect. Unavailability is also read as decommissioning by this shape (the daemon being down for a minute is not its destruction).

## Consequences

**Positive:** a destroyed runtime stops blocking its tasks without any resource being declared removed; the audit says who attested what.

**Negative:** a task whose resources lived on a retired runtime is re-planned in a new run, never resumed.

**Limitations:** retirement does not revoke credentials; WF-008 revokes none (WF-008B/WF-009, governance WF-010).

## History

- **2026-12-09.** Written from plan.md section 7.7, 19 C1 and the final code (T15). Retirement and cleanup are the library calls `Runtime.retire` and `Runtime.cleanup`, and also the commands `forge-worker runtime retire` and `runtime cleanup` (argument mapping only; the command line supplies no observers, so classes 1 and 2 are refused there as `evidence_unverifiable` and `attested_loss` is the reachable class).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
