# 20261209 - Autonomous Capability Gate: Profile From the Node, Verifier Necessary Not Sufficient, Grants Only Under `none` and `run-local`

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/authz.py`, `policy.py`)

---

## Context

An unattended autonomous node must decide, in code, whether a request may carry a credential or an unrestricted network. A boolean in the request ("the caller authorized this") is the caller's own claim.

## Decision

- **The profile is a property of the node** (`profile` in the protected `node.json`), never a request parameter: `policy.Request` has no such field.
- **Credential grants on an autonomous node need all of:** (a) a registered authorization verifier (`authz.register`, once per process, in process, by WF-009/WF-010) that approves each grant for this run and attempt, (b) the deployment prerequisites verified now (closure, identity, runtime continuity, self-tests) and (c) a policy of `none` or `run-local` whose enforcement self-test passed. A registered verifier is **necessary, not sufficient**.
- **`unrestricted` is refused on autonomous nodes** whatever the authorization (`capability_unavailable`); `allowlist` is `network_policy_unsupported` until WF-008C.
- **No bypass:** no flag, environment variable or configuration key. Tests register a verifier through the same API inside the test process, with synthetic values.
- **Order:** the matrix cell is evaluated first and is pure (a U cell sends nothing), then the invocation boundary, store schema, capability checks, the grant and `unrestricted` gates, and last the mandatory duplicate-name probe.
- **Consequence.** A cloud-connected harness that needs model-API egress and its API credential **cannot be run isolated in WF-008**: grants are allowed only under `none`/`run-local`, which provide no model egress. It is refused with `network_policy_unsupported` or `capability_unavailable` until WF-008C adds an enforced controlled-egress policy value and extends (c) to it after verification.
- Trusted-development nodes keep the caller's authorization record as evidence, never proof.

## Failure shape

A privilege granted because the party asking for it says it is allowed. Authorization must be an independently registered mechanism and must never substitute for an isolation mechanism that is absent.

## Options considered

### Option A - Verifier necessary, isolation sufficient condition, no bypass (chosen)

### Option B - Caller authorization flag as sufficient (rejected)

**Rejected** (S-D4; DR3 F2). A flag proves nothing about the node, and authorization can never create an isolation the policy does not enforce.

### Option C - Allow grants under `unrestricted` for cloud harnesses before WF-008C (rejected)

**Rejected.** It would put a credential in a worker that has an unrestricted network path, the very exposure the isolation exists to prevent. The cost is real: no unattended cloud harness until WF-008C.

## Consequences

**Positive:** the gate is code with tests (the matrix as data: every U cell refused before any daemon request).

**Negative:** autonomous cloud-connected execution is unavailable in WF-008; real unattended harness authentication (AC-3.9) is a WF-008B gate; WF-009/WF-010 own the verifier and credential governance.

**Limitations:** WF-008 revokes no credential; exposure records describe delivery only.

## History

- **2026-12-09.** Written from plan.md section 3, 10.4, 11, 19 and the final code (T15). The consequence for cloud-connected harnesses is deliberate and stated in the user documentation.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
