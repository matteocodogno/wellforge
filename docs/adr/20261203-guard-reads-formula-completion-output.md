# 20261203 — The Release Guard Reads a Completion Output From a `continue-on-error` Job, Not Its `needs` Result

**Date:** 2026-12-03  
**Status:** Accepted (WF-003 AC-5.3; observation: run 47167993493; verification by re-dispatch is checkpoint H1b)  
**Deciders:** WellForge maintainers (WF-003 owner)  
**Project:** `matteocodogno/wellforge` — `.github/workflows/ci.yml` (`formula`, `release-guard`)

---

## Context

`formula` is `continue-on-error: true` so that a 10x macOS runner never holds up an ordinary push, and `release-guard` was written on the belief that it could still read the job's real result from `needs.formula.result`. On 2026-12-03 a stand-in job with the same `continue-on-error`, on an ubuntu runner, with `exit 1` as its first step, was dispatched on a throwaway branch with `simulate_release_tag` (run 47167993493). The jobs API reported it as `failure`; the guard's log printed `formula                success`, the `needs` dump held `"result": "success"`, and the guard and the run concluded `success`. A failed formula therefore did not block a `cli-v*` tag, and nothing said so. Related evidence: on `plugin-v2.78.0` (run 47083726130) a cancelled formula reached the guard as `abandoned`, so `needs` carries more than the documented values for this job.

## Decision

We will make a completed formula observable through `needs` without calling the API. `formula` declares `outputs: { completed: ${{ steps.completed.outputs.ok }} }`, set by its final step (`id: completed`, default `if: success()`, so it runs only when every earlier step succeeded or was skipped). The guard reads `.value.outputs.completed` and treats `formula` = `success` without `completed == true` as FAILED, on every tag and on a simulated run. `skipped` on a non-`cli-v` tag stays accepted; every other result stays a failure. The change is strictly stricter. `release-guard.test.py` pins the verdicts and the wiring (the output is declared and the last step is `completed`).

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a check reads a status that a different setting has already rewritten. `continue-on-error` exists to make a job's failure not count, and it does so at the exact place the guard reads, so the guard sees the rewritten value and reports what the setting made it say. The guard was proven against synthetic `needs` payloads that the author wrote, which contained the value the author expected. Nothing had ever shown what the platform actually delivers. Recognise it by taking any check that "reads the real result of" something, and finding the run in which that something failed and the check was shown to see it.

## Options considered

### Option A — A job output written by the last step, read by the guard (chosen)

**Pros:**
- Needs no new permission, network access or tool in the guard.
- Strictly stricter: nothing that failed before passes now.
- Testable from synthetic payloads and by a structural assertion on the workflow.

**Cons:**
- The contract depends on `completed` staying the last step of `formula`; a step added after it is uncovered. A structural test pins this.

### Option B — A jobs-API lookup inside the guard (rejected)

**Pros:** reads the true conclusion.

**Cons:** the guard needs `actions: read`, `gh` and the network, and gains a new way to fail on the one check that must not be flaky.

### Option C — Remove `continue-on-error` (rejected)

**Pros:** `needs.formula.result` becomes truthful.

**Cons:** every push waits on a 10x macOS runner, which VERSIONING.md rejects.

## Consequences

**Positive:**
- A failed formula blocks a release tag; the guard's claim in VERSIONING.md is now observed, not assumed.

**Negative / trade-offs:**
- One more step and output in `formula`; the `completed` step must stay last.

**Risks:**
- The fix itself is verified only by synthetic payloads until the H1b re-dispatch shows the real platform value. Mitigation: that re-dispatch is a named checkpoint of WF-003 T6 and is recorded in the evidence.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
