# 20261206 — Three Idempotency Mechanisms, Kept Apart; No Universal Hash Key

**Date:** 2026-12-06  
**Status:** Accepted (WF-007 spec, plan and this ADR approved by the maintainer 2026-12-06)  
**Deciders:** WellForge maintainers (WF-007 owner; the maintainer approved the spec on 2026-12-06)  
**Project:** wellforge (`specs/20261206-durable-run-state/`, `adapters/runtime/wellforge_harness/interface.py`)

---

## Context

A retry after a crash must not repeat an effect (a commit, a dispatch) that already happened, and a duplicate delivery must be harmless (`specs/20261206-durable-run-state/spec.md:25-28`). Three different things need deduplicating, and each has its own issuer and lifetime: runtime events, which WF-005 already identifies by (`execution_id`, `seq`) (`adapters/runtime/wellforge_harness/interface.py:146-153`); state-changing calls to the store, which carry a caller-supplied `request_id` (`specs/20261206-durable-run-state/plan.md:244-245`); and external effects, which the store cannot observe and can only verify after the fact (`spec.md:194-202`). The maintainer rejected a single hash over (run, task, attempt, type), because legitimate distinct events and effects of the same kind in one attempt share those attributes (`spec.md:198-199`; decision D6 at `spec.md:345`).

## Decision

We will use three separate idempotency mechanisms, each with its own key, and never derive one key from the shared attributes of several occurrences. Recording an external effect is at-most-once, not exactly-once: an effect whose outcome cannot be verified is made visible and goes to a human, never to a retry.

1. **Runtime events** are keyed by (`execution_id`, `seq`). An identical repeat is recorded once; the same key with a different payload is `conflict`; `seq` strictly increases per execution; the first harness `session_ended` is the terminal, and anything read after it is protocol evidence, never a second terminal (`spec.md:186-189`; `interface.py:246-249`).
2. **Requests** carry a caller-supplied, stable `request_id`. The store keeps it with a canonical fingerprint of the payload and with the recorded result. An identical repeat returns the recorded result and changes nothing; the same id with a different payload is `conflict` (`spec.md:190-193`; `plan.md:244-245`).
3. **External effects** have a stable `effect_id`, distinct from every other identity. The intent (kind, attempt, verification descriptor) is persisted before the effect is performed; the outcome is confirmed after it. Recovery identifies the named intent and runs a caller-supplied verifier. A result of `unknown`, or no verifier, moves the task to `needs_human` with reason `effect_outcome_unknown`, and the task is not made `ready` (`spec.md:194-202`, `216-219`; `plan.md:271-272`, `285-286`).

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** one key is made to answer several questions at once — "have I already seen this delivery?", "have I already applied this call?", "did this action happen outside the system?" — and the answer to one is taken as the answer to another. A key that is too coarse makes a distinct occurrence look like a repeat, so a real event or effect is silently dropped. A key that is too narrow, or an unknown outcome read as "did not happen", makes a repeat look new, so the same effect is performed again. Both come from treating an identifier as proof of what happened, when it only names something to look up.

This shape is symmetric. **Inbound and outbound:** dropping a duplicate event on ingestion and yielding it twice are the same fault as re-sending a command whose first copy may already have landed. **Check and record:** if the "seen before?" lookup uses one attribute and the "I have now seen this" write uses another, the two disagree and the repeat escapes. **Forward and undo:** a compensating action (reverting a commit, cancelling a dispatch) is a second effect; reusing the original's id makes it look like a repeat of the first. **Intent and confirmation:** a crash between the two is the *unknown* state, not "not done"; the same error appears wherever a missing record is read as absence. **Same id, different payload, in either direction:** accepted silently as a repeat, or a genuinely new occurrence rejected as a repeat. **Fingerprints:** a fingerprint compares payloads under an id; it is never an identity, and a key assembled from fingerprints or from state the caller can change is the same shape again.

Recognise it wherever a retry or a dedupe is keyed on attributes that sibling occurrences share (run, task, attempt, type, timestamp, content), wherever "no record" or "unknown" leads to a retry, and wherever a second writer re-emits a terminal or an effect the first writer may already have produced.

## Options considered

### Option A — Three mechanisms, each with its own key; effects verified, never blindly retried (chosen)

Runtime events keyed by WF-005's (`execution_id`, `seq`); requests keyed by `request_id` plus a payload fingerprint; effects keyed by `effect_id` with an intent recorded before the effect and a verifier after it.

**Pros:**
- Each key has one issuer and one lifetime, so a repeat and a distinct occurrence are never confused.
- A conflicting reuse of a key is loud (`conflict`), not silently accepted.
- An unresolved effect is visible in the store and stays out of `ready` until something settles it: recovery's verifier, or a person from `needs_human` deciding it explicitly. An administrative end (`failed`/`cancelled`/`closed`) settles nothing: the effect stays unresolved and is listed in the journal event (amended 2026-12-06, fix round 2).

**Cons:**
- Callers must supply and persist `request_id` and `effect_id`.
- Every effect kind needs a verifier, or its failures end in `needs_human`.

### Option B — One universal hash of (run, task, attempt, type) (rejected)

**Pros:** one key, one dedupe table, one code path.

**Cons:** two legitimate effects of the same kind in one attempt (for example, two commits) collide and one is dropped. Two distinct runtime events of the same type also collide.

**Rejected** because the attributes are shared by distinct occurrences (`spec.md:198-199`; D6 at `spec.md:345`).

### Option C — Dedupe by timestamp or by content only (rejected)

**Pros:** no identifier has to be issued or stored by the caller.

**Cons:** identical content legitimately recurs, so content alone merges distinct occurrences. A retry is issued later than the original, so a timestamp does not reproduce the first occurrence's key.

**Rejected** because neither value is an identity of the occurrence.

### Option D — Retry an effect whose outcome is uncertain (rejected)

**Pros:** the effect eventually happens without human involvement.

**Cons:** the effect may already have happened, so the retry repeats it. Recovery would be guessing.

**Rejected** because recovery never retries and never guesses (`spec.md:216-219`, Guarantees at `spec.md:351-353`).

## Consequences

**Positive:**
- A duplicate delivery or a repeated request is harmless and changes nothing.
- Each identity has its own issuer and lifetime, and each kind of duplicate is handled where it arises.
- An unverifiable effect is visible as `needs_human` with a reason, rather than becoming a silent retry.

**Negative / trade-offs:**
- Verification is per effect kind and is supplied by the caller; the store cannot verify effects by itself.
- The store claims no exactly-once guarantee for external effects. Only at-most-once recording and visible unresolved intents are guaranteed (`spec.md:200-202`, `354-355`).

**Risks:**
- **A crash after the effect and before its confirmation** leaves an intent with no outcome. Mitigation: recovery verifies the named intent; an inconclusive verifier sends the task to `needs_human`.
- **A verifier that always answers `unknown`** sends every affected task to `needs_human`. This is deliberate and visible; it is not a silent failure.
- **Recovery derives its `request_id` from its input state** (`plan.md:349-352`). That is a request key, not an effect key. It must never be reused as an `effect_id`, which is the shape described above.
- **The canonical form used for fingerprints is shared** (`plan.md:24`). A change to it makes stored fingerprints disagree with an identical repeat, which surfaces as `conflict`. Changes to it must be reviewed as a store-level migration.
- **`needs_human` reason naming.** Settled in implementation (see the amendment): `effect_outcome_unknown` for `needs_human`, `effect_unresolved` only as a `recovery_required` reason.

## Amended 2026-12-06 (implementation)

What the built store (`wellforge-plugin/scripts/forgerun/store.py`, tests `forgerun-idempotency.test.py`, `forgerun-crash.test.py`) does where the plan was silent or narrower. The three mechanisms and their keys are unchanged.

- **A failed call is not recorded.** `requests` holds only calls that succeeded. A call that raised (`stale_lease`, `lease_expired`, `invalid_transition`, `conflict`, ...) leaves no row, and a repeat with the same `request_id` is evaluated again against the state at that moment. A refusal changed nothing and often depended on transient state (an expired lease, a task not yet claimed), so replaying it as a recorded answer would freeze a transient refusal into a permanent one. The cost: a caller cannot learn "this id was refused once" from the store.
- **The request lookup comes first.** It is the first statement of every mutating transaction, before holder, token, expiry or state checks. A repeat of a `complete` that succeeded, sent after the lease was released, returns the recorded result instead of `stale_lease`. A repeat returns the recorded result verbatim (a renew returns the old `expires_at`) and writes nothing. The fingerprint is the operation name plus the arguments as passed (a plan by the digest of its raw bytes; `request_id` excluded); the same id on a different operation, or with a different argument, is `conflict`.
- **`effect_id` is itself an idempotency key.** `record_effect_intent` with an existing `effect_id` and an identical (attempt, kind, intent, verification) under a *new* `request_id` returns the effect as it stands and writes nothing, so a caller that crashed after the effect and lost its request id learns the effect is `done`. Any difference, including another attempt, is `conflict`. This does not merge the two keys: `request_id` still names a call, `effect_id` still names an effect, and a request id is never used as an effect id.
- **`ingest_event` has no `request_id`.** Its idempotency is the (`execution_id`, `seq`) key and nothing else; it returns `{"recorded": bool}` and the `requests` table is untouched. The first `session_ended` is the terminal whatever its `source`; later events, another `session_ended` included, are recorded as `after_terminal` evidence. Sequence gaps are allowed; a lower or equal `seq` with a new payload is `conflict`.
- **`complete` refuses while an effect is unresolved** (`invalid_transition`, `detail.reason=effect_unresolved`, the effect ids listed) when an effect of the attempt is `intended` or `unknown`, whatever the outcome; only a decided effect (`done`, `not_done`) lets the attempt finish. There is no `perform_effect` callback: the caller performs the effect between two store calls, which is what the two-process crash test exercises.
- **`needs_human` reasons.** The reason the Risks section asked the plan to name is settled: an effect whose outcome cannot be verified once its attempt is resolved moves the task to `needs_human(effect_outcome_unknown)`; while the attempt itself is not resolved the reason is `execution_status_unknown`; `effect_unresolved` is a `recovery_required` reason. Recovery derives its own request ids from its input state (`recover:<task>:<fingerprint>`), writes no `requests` row, and a second pass over unchanged state writes nothing.
- **Requests are replayable.** Every recorded request also writes a `request.recorded` journal event (operation, fingerprint, result), so the `requests` table is rebuilt by replay like every other table. Journal volume for mutating calls roughly doubles.
- **No exactly-once claim.** Unchanged: the store guarantees at-most-once *recording* of an effect and a visible unresolved intent. Between the intent and the confirmation a crash leaves the effect `intended`; recovery runs the caller-supplied verifier, and an answer other than a clean `done` or `not_done` is `unknown` and goes to a person.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
