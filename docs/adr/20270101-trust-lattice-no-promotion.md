# 20270101 — Three Ordered Trust Classes, Derived Artifacts Take the Minimum, and No Label, Path or Producer Can Raise a Class

**Date:** 2027-01-01  
**Status:** Accepted (WF-004 plan approved by the operator on 2027-01-01, plan commit `7fb66f4`; spec revision 3a, commit `4cd0e25`)  
**Deciders:** WellForge maintainers (WF-004 owner; the operator approves the plan)  
**Project:** wellforge (`adapters/trust/vocabulary.json` in S0; `wellforge-plugin/scripts/trustpolicy/` classifier in S1)

---

## Context

WF-004 must say, for every input and every artifact the boundary produces, how far it can be relied on (spec US-7, AC-7.1 to AC-7.5). Today's gate records are written by workers on nodes WF-004 knows about, and a run trace that records a decision is also written by the code it judges. If a record's own label, file name, directory or author string could raise its trust, a worker could write its way to trusted evidence, and a derived artifact could present untrusted text with a trusted wrapper. WF-004 has to classify without creating evidence: turning a claim into evidence is WF-010's and WF-011's work (AC-7.4).

## Decision

We will classify every origin into one of three ordered classes, `untrusted` < `claim` < `trusted`, using the closed map in `vocabulary.json`: `trusted_policy` and `operator_config` are `trusted`; `gate_record` is `claim`; `repository_content`, `tool_output`, `mcp_result`, `web_result` and `unknown` are `untrusted`. An artifact derived from several inputs takes the minimum class of its inputs, and nothing raises a class. The function that computes the class takes the origin and the derivation only, with no label, path, file name or producer input, so the classifier cannot consult those fields. A controlled-effect decision is recorded as a claim (AC-7.5).

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** trust is read from a property of the carrier (its name, its location, the author it names, or the wrapper around it) instead of from the origin of the bytes that carry the content. The carrier is written by the party whose output is being judged, so the party can set the trust by setting the carrier. A trusted template filled with untrusted text is the same mistake in a derived artifact: the wrapper's trust is copied onto content it did not produce.

This shape is symmetric. On the **write side**, a worker that writes a record with a trusted-looking label, path or producer string has written a claim, and the record must stay a claim. On the **read side**, a reader that sees a record under a trusted directory must not treat it as trusted; the directory is a place, not an origin. On the **derivation side**, a trusted template containing untrusted text is untrusted where the text appears, so the artifact takes the lower class. On the **copy and rename side**, moving a claim into a trusted location, or renaming it to look trusted, does not change its class. On the **record side**, a decision written to the run trace is a claim about what the boundary did, not evidence that the decision was right. Recognise it by asking, for any value that carries a trust or reliability judgement: what field, path or wrapper set it, and did the party being judged write that field?

## Options considered

### Option A — Three ordered classes, origin-mapped by a closed vocabulary, minimum over derivations, no raising input (chosen)

The lattice, the origin map and the absence of any label input are in the plan's "Trust lattice and propagation" section. The three classes and the rule that a gate record is `claim` are in AC-7.1 to AC-7.3 of the spec. The promotion to evidence is deferred to WF-010 and WF-011 (AC-7.4); this feature changes no done-gate condition.

**Pros:**
- The class of a value is decided by its origin, which the producer cannot alter.
- A derived artifact can only fall in class, so a wrapper cannot launder its content.
- An unknown origin is `untrusted`, so a new input source is refused trust until it is classified.

**Cons:**
- Existing gate records on a `trusted_development` node remain claims, so some outputs that look authoritative stay unable to satisfy a trust requirement until WF-010 and WF-011 land.
- Every new origin needs a vocabulary entry and a contract version decision (AC-10.3).

### Option B — Per-record trust flags (rejected)

**Pros:** explicit; easy to read in a record.

**Cons:** a flag is a field the producer writes. A worker that can write a record can write `trusted: true`, so the flag is the attack.

**Rejected** because the class must come from the origin, not from a field the judged party sets.

### Option C — Trust from the producer string (rejected)

**Pros:** the producer already names the tool that wrote the record, so no new field is needed.

**Cons:** the producer string in a worker-writable gate record is set by the worker. Any code that trusts the name of the writer trusts the writer.

**Rejected** because the producer string is a claim by the party it describes.

### Option D — Trust from the path (rejected)

**Pros:** simple to state and to check; matches how the repository is organized.

**Cons:** the paths under a checkout are writable by the agent in the same checkout; a record moved or copied to a trusted path changes its class without any change in its origin.

**Rejected** because a path is a location, and locations are written by the party being governed.

## Consequences

**Positive:**
- A worker-written record cannot become trusted by any property it sets on itself (AC-7.3 is structural: the classifier cannot see those fields).
- Derived artifacts cannot launder untrusted text through a trusted template (AC-7.2).
- Adding an origin requires a vocabulary decision, not a code path.

**Negative / trade-offs:**
- The classifier is less expressive: a reviewer who wants a record treated as trusted has no flag to set; the route is WF-010's evidence mechanism.
- A consumer that needs a `trusted` input has no way to accept a `claim` by exception; every such requirement must wait for the evidence path in AC-7.4.

**Risks:**
- **A future derivation path takes the maximum instead of the minimum.** Mitigation: the derivation rule is stated in the vocabulary and pinned by the negative test required by AC-7.2 (a trusted template filled with untrusted text).
- **A label or path is added to the classifier's inputs later for convenience.** Mitigation: the function's signature is the contract; adding an input is a contract change that the versions ledger records (AC-10.3), and a test shows that a worker-writable label does not raise the class (AC-7.3).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
