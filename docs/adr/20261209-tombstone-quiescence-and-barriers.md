# 20261209 - Uncertainty About a Create Ends by Nonce Adoption, a Tombstone or a Barrier, Never by Elapsed Time

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/quiesce.py`, `fence.py`, `runtime.py`)

---

## Context

A mutating request to the Docker daemon can time out, reset or lose its reply and still execute. A controller can be paused between its last `may_execute` and the daemon's processing. Recovery must decide whether a resource may still appear without reading absence of evidence as absence of the resource.

## Decision

- **Nonce adoption first.** For a create with an unknown outcome the verifier lists by the obligation's nonce, run and attempt labels: exactly one match is adopted (`present`), none is no conclusion, more than one or a look-alike with other labels is `ownership_mismatch` and stays `unknown`.
- **Tombstone.** With no conclusion, the verifier creates a tombstone with the same name (container `Cmd [true]`, never started, no mounts or capabilities; network `Internal: true`, never connected). A 201 means the original can never be created while the tombstone exists; a 409 is decided by the existing object's labels; anything else is `tombstone_not_established` and stays `unknown`. Volumes cannot be tombstoned and are **quarantined**.
- **Removal by id.** Anything created is removed by its recorded id and verified by a 404 by id; labels are re-read immediately before a volume `DELETE`.
- **Barrier.** A tombstone or quarantined volume is released only after a barrier for the runtime and controller: (a) the `node_boot_session` changed (a reboot ended every process), or (b) the controller is verified dead and the **barrier canary** (observed running after that verification, journaled `barrier.canary`) is seen exited with code **255** from a later daemon process. Any other canary exit code (137 after a graceful stop) is not a barrier. Tombstones are never timed out.
- **Unused tombstones.** A tombstone becomes terminal `unused` only with journal proof it was not acquired and cannot materialize (plan 19 C2); it is not `removed`.
- **Never concluded without evidence:** `never_created` for a volume needs `barrier_ref`; `never_sent` excludes volumes; no absence of a daemon object is read as proof it was never created.
- A **frozen controller** keeps its tombstones and quarantined volumes until a reboot; this is the accepted liveness cost.

## Failure shape

A wait window is read as proof that an in-flight effect completed or cannot happen. Sleep, wake, a slow daemon or a drain window make the window lie in exactly the case that matters. Recognise it wherever a timeout, a grace period or "enough time has passed" releases a resource.

## Options considered

### Option A - Nonce adoption, tombstones, removal by id, barriers (chosen)

Every release rests on an observation of the daemon by recorded identity or on an event (reboot, canary exit 255) that ended all earlier requests.

### Option B - Elapsed-time settle window (rejected)

**Rejected.** After a sleep or wake a wall-clock window produced a false `never_created` and an untracked resource (DR3 F3).

### Option C - Graceful-stop exit codes as barriers (rejected)

**Rejected.** A graceful daemon stop (exit 137) still drains in-flight requests, which can complete afterwards (FE E12 T5). Only 255 (SIGKILL or VM stop) proves the old daemon's requests are gone, and only for the canary observed after the controller's death.

## Consequences

**Positive:** a lost reply never leaves an untracked container, network or volume under our nonce, and nothing is released on a guess.

**Negative:** uncertainty persists until a reboot or a verified barrier; `docker prune` and manual removal of WellForge-labelled objects are forbidden on WellForge runtimes; a pruned tombstone is `tombstone_lost`, detected and not prevented.

**Limitations:** the 255 mapping is verified on Docker 29.10.1 and 28.0.4 only and on a runtime where it is not observed barrier (b) is unavailable; bytes held by an untracked fd or a snapshot-restored host can arrive after a barrier; a delayed volume create can leave an empty orphan with our nonce name; a macOS pid-reuse race exists between verification and `kill`.

## History

- **2026-12-09.** Written from plan.md section 8.6, 8.7, 8.8, 15, 19 C2 and the final code (T15). Barrier (b) depends on the daemon's exit-255 mapping verified on Docker 29.10.1 and 28.0.4 only (CI run 48285329759).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
