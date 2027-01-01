# 20270101 — One Trusted Policy in the Installed Plugin Root, Checked Against a Digest Manifest; Repository Files Are Reported, Never Read as Policy

**Date:** 2027-01-01  
**Status:** Accepted (WF-004 plan approved by the operator on 2027-01-01, plan commit `7fb66f4`; spec revision 3a, commit `4cd0e25`)  
**Deciders:** WellForge maintainers (WF-004 owner; the operator approves the plan)  
**Project:** wellforge (`wellforge-plugin/config/trust/policy.json` and `policy.sha256` in S1; `adapters/trust/` contract in S0)

---

## Context

WF-004 decides whether an agent call, a delegated profile or an MCP call may cause an effect, so the rules that decide it are the security boundary itself (spec US-1, AC-1.1 to AC-1.5). The repository under work is written by the agent and by anyone who contributes to it, so any rule read from it is a rule the agent can rewrite. The WF-002 degraded contract already defines what happens when a policy cannot be trusted (ask interactively, deny unattended and on Codex), and the release pipeline already pins `forge-state.sha256` in the installed plugin for the same reason.

## Decision

We will hold exactly one authoritative policy: the file `config/trust/policy.json` inside the installed plugin root, with `policy_ref = {id, version, digest}` where `digest` is the sha256 of its bytes. A `policy.sha256` manifest generated at release time sits beside it and is verified before every decision; a mismatch, a schema failure or an unreadable file yields an integrity reason code and the WF-002 degraded outcome, never an allow. The binding never reads a policy, an authorization or a profile from the checkout; such files are reported as ignored repository configuration. Operator configuration is told apart from project configuration by location and ownership (outside the repository root and owned by the invoking user, or inside it), never by content or name.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** the party being governed can write the source of the rule that governs it, or can write the reference that the rule's integrity is checked against. A check that compares a file with a hash stored next to it proves only that the two agree. If the same writer can change both, the check passes for whatever it was given. The same holds for a rule that is read from a location the governed code can reach, and for a missing rule that quietly becomes "no rule, so allow".

This shape is symmetric. On the **read side**, any configuration the checker loads from the repository it is checking is the agent's own input. On the **write side**, the agent is one writer and the operator's account is another: a path writable by the invoking user is writable by the agent, whatever its name. On the **create and delete** sides, a policy that is absent, deleted or renamed must fail closed exactly as a corrupted one does, not fall back to a default. On the **inbound and outbound** sides, a report that lists a repository file as ignored must not be the same as an allowance for it, and an operator file imitated by a project file must be classified by where it is, not by what it says. Recognise it by asking, for any rule or integrity reference: who can write this location, where is the expected value stored, and what happens when the file is missing?

**Residual, stated as part of the shape:** this integrity check detects corruption and accidental edits. It does not stop an attacker who can write the installed plugin, because that attacker can rewrite the policy and the manifest together. Defence against that writer is outside WF-004 and is the boundary of WF-011 (signing and verification of the artifact). Any future reader who relies on the digest check as tamper-proofing is wrong about this residual.

## Options considered

### Option A — One policy file in the installed plugin root with a sha256 manifest beside it; repository files only reported (chosen)

The location, the digest and the handling of a mismatch are in the plan's "Policy identity and integrity" section. The manifest follows the pattern of the 2.84.1 `forge-state.sha256`, verified by the preflight guard. Operator authorizations are read separately from `$XDG_CONFIG_HOME/wellforge/trust-authorizations.json`, the user settings scope or the environment (AC-1.4, AC-3.x); they are authorizations, not the policy.

**Pros:**
- One authority, with a location a reviewer can name (AC-1.1).
- A stale or edited policy is refused by digest, not by reviewer vigilance.
- Repository files cannot change any decision, so the agent cannot widen its own rules by editing the project (AC-1.3).

**Cons:**
- The policy changes only by a release; a local operator cannot tune it without a new plugin version.
- The digest guards against accidental change only; the residual above applies.

### Option B — A policy inside the repository (`.claude/`, `.codex/`, `.mise.toml`, or a repository-level trust file) (rejected)

**Pros:** per-project tuning; visible next to the code it governs.

**Cons:** the repository is written by the agent and by contributors, so the governed party authors its own rules. It also gives every checkout a different policy identity, and the decision record could not name one stable policy.

**Rejected** because it lets the governed code change the rule that governs it.

### Option C — A user-level policy file as the authority (rejected)

**Pros:** survives plugin upgrades; an operator can edit it.

**Cons:** it is writable by the same account that runs the agent, so it carries the same residual as a repository file under a different path; a second authority also means two policy identities per machine.

**Rejected** as the authority for the policy. Operator authorizations remain read from user-scope locations under the location and ownership rule; they do not define the policy.

### Option D — Sign the policy and the plugin artifact in WF-004 (rejected for this feature)

**Pros:** would close the residual above against an attacker who can write the install.

**Cons:** needs key custody, rotation and a verification root that the plugin does not yet have; it belongs to the attestation boundary.

**Rejected for WF-004** because signing is WF-011's boundary; WF-004 records the residual instead of claiming a guarantee it cannot provide.

## Consequences

**Positive:**
- Every decision record names `policy_ref`, so an outcome can be traced to the exact policy bytes that produced it.
- A corrupted, missing or unreadable policy produces the degraded outcome, not an allow.
- The rule that operator and project configuration are separated by location and ownership is testable with a fixture that imitates an operator file (AC-1.4).

**Negative / trade-offs:**
- Policy changes need a release and a regenerated manifest; the manifest generator becomes a release step that must run before publication.
- Repository configuration is only reported, so a legitimate project setting has no effect until it is moved to an operator location.

**Risks:**
- **A stale manifest blocks every decision after a policy edit.** Mitigation: the degraded outcome is explicit and names the integrity reason code; the manifest is generated by the same release step that writes the policy.
- **Operators treat the digest as tamper-proof.** Mitigation: the residual is stated in the policy documentation and in `SECURITY.md` when S6 lands.

## Compliance notes

- GDPR / data-protection impact: none — the decision record carries the policy digest and targets, not tool input or secrets (plan "Data model").
- Data residency: not applicable.
- Audit trail: the decision record names the policy id, version and digest it used (AC-1.1).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
