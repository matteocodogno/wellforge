# 20261205 — The Security Floor Is Only the Secret Scan; Other Security Checks Are Workflow Checks Recorded Per Tier

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; K1 revised 2026-12-05 after verifying `security-floor.yml`; amended 2026-12-05 (round 5): the validator carries a trusted invariant, see Amendment)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/catalogue.json`, `wellforge-plugin/scripts/workflow.py`)

---

## Context

The prose calls the dependency CVE audit part of the security floor in orchestrate, implement and spike, and says the floor is the secret scan only in rigor-tiers. The CI workflow `security-floor.yml` runs only the secret scanner, and says the CVE promise was never run there. The spec requires one answer, and it requires that no existing security enforcement is weakened. A relaxation of any security check must then be detectable by a rule, not by a reader comparing paragraphs. Absence from a blocking list must never mean advisory.

## Decision

We will record in one catalogue (`catalogue.json`) every check with its `floor` flag (true only for the secret scan), its `security` flag, and `blocking_from`, the lowest tier at which it blocks. The `mode-below-rule` plan rule rejects any tier that makes a check advisory or unmodelled below `blocking_from`. The CVE audit is a workflow security check: `security: true`, `floor: false`, `blocking_from: spike`. Changing that rule is a WF-010 decision, recorded as such.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** the scope of a safety control is inferred from where it happens to be described, not recorded as a fact of its own. The same check is called a floor in one document and an optional step in another, and a tier's table leaves a cell blank that a reader takes as "not required". A relaxation then looks like a wording correction, and a missing mention looks like a decision. The defect is that the scope of a control lives in prose, where a change can be made without anyone noticing that a control has been demoted.

The symmetric cases: **relaxation and tightening** — making a check advisory and making it blocking are both changes to a control, and both must be recorded; only a relaxation is usually reviewed. **Prose to data and data to prose** — a sentence that says X blocks, with no catalogue entry, is as wrong as an entry that no sentence explains. **Tiers** — a control that exists at one tier and not another is an omission at the second tier, not a permission, so the lower tiers' absence is `unmodelled`. **Wording edits** — a change described as "wording only" that alters which checks a sentence names is a behaviour change, and must be checked against the catalogue before it is called one. Recognise it wherever a check is called "part of the floor", "blocking" or "advisory" in a sentence, or where a tier's table cell is blank or says "not run".

## Options considered

### Option A — One catalogue with `floor`, `security` and `blocking_from`; `mode-below-rule` enforces it (chosen)

**Pros:**
- A relaxation of a workflow security check fails a rule, at every tier, without a reviewer comparing prose.
- The floor is one named check, matching `security-floor.yml`.
- The catalogue is the place the prose is checked against.

**Cons:**
- The catalogue must be edited for a legitimate relaxation, which makes the relaxation a visible, reviewed decision.
- Two flags (`floor` and `security`) must be kept distinct in every new entry.

### Option B — Modes with no rule (rejected)

**Pros:** each tier sets its own mode freely.

**Cons:** a relaxation cannot be checked by a rule at all; a review must catch it by reading.

**Rejected** because the failure it causes is the one this decision exists to prevent.

### Option C — The CVE audit inside the floor (rejected)

**Pros:** matches the prose in four commands.

**Cons:** contradicts `security-floor.yml`, which runs only the secret scan and says so; the floor would then claim a CI gate that does not run.

**Rejected** because the floor must describe what CI enforces.

### Option D — Rules hard-coded in the validator (rejected)

**Pros:** no catalogue to keep in step.

**Cons:** the rule is then code, and a change to a check's tier needs a code change rather than a data change.

**Rejected** because the catalogue is the data the rule reads, and the validator must stay generic.

## Consequences

**Positive:**
- The CVE audit still blocks at spike, mvp and production. No existing security enforcement is weakened, and this is checked by `mode-below-rule`.
- The floor's description matches the CI job that enforces it.

**Negative / trade-offs:**
- Any future relaxation of the CVE audit, or of the secret scan, requires a catalogue edit and a WF-010 decision.

**Risks:**
- A check that a tier does not run is recorded as `unmodelled`, which means a gap, not a pass. Mitigation: each gap has a WF-010 id, checked against the plan.
- A tier's blocking CI step is removed without the catalogue being updated. Mitigation: the mode-evidence test checks each blocking entry against its CI step or quote.

---

## Amendment

**Amended 2026-12-05 (round 5).** The original decision above is kept as written. Two statements in it no longer hold as written.

- **Option D ("rules hard-coded in the validator") was rejected, and the validator is now generic except for one trusted invariant.** Eval 1 showed that `mode-below-rule` only compares a definition with the catalogue it is given, so a coordinated edit of the catalogue and the definitions relaxed the CVE audit or the secret scan without any rule firing. Fix round 3 (T19) added `security_invariant_problems` to `workflow.py`: `secret-scan` must exist, be `floor: true` and block from spike (reported as `floor-missing`), and `cve-audit` must exist and block from spike (reported as `mode-below-rule`), for every catalogue entry carrying those ids. The invariant is a minimum, not a closed list: raising another check into the floor, or putting the CVE audit in the floor, still validates. No plan-rule id changed (35 rules). The rest of the validator still reads tiers and rules from the catalogue.
- **"Relaxing the secret scan or the CVE audit needs only a catalogue edit" is no longer true.** It needs the catalogue edit, the definitions edit, **and** a change to the validator's invariant and its tests, which is a code change reviewed as one, besides the WF-010 decision.

The negative trade-off therefore reads: any future relaxation of the CVE audit, or of the secret scan, requires a catalogue edit, a change to the invariant in `workflow.py`, and a WF-010 decision. A coordinated edit of another check's tier rule in the catalogue and the definitions still passes the shipped validator; the compat suite catches it.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
