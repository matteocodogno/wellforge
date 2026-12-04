# 20261204 — The Adapter Reports Only the Terminal It Observed, Exactly Once; The First Terminal Wins

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; settled as SI-4 on the same day)  
**Deciders:** WellForge maintainers (WF-005 owner; SI-4 settled by the maintainer on 2026-12-04)  
**Project:** wellforge (`adapters/contract/runtime.schema.json`, `adapters/runtime/wellforge_harness/interface.py`)

---

## Context

A runtime adapter reads a harness's event stream and yields events to its consumer. Harness streams end in several ways: a terminal event, end-of-file before any terminal, a final line that cannot be parsed, a deadline, or a stop the adapter itself requested. A stream can also contain lines after its terminal, or a second terminal. The spec requires that an interrupted run is never reported as a success, that no event is fabricated, and that every consumer can rely on exactly one terminal. The WF-003 pilot's `claude -p` runs show that a stream's final line is not always the line one expects.

## Decision

We will make every event carry `source: harness | adapter`. An adapter reports only what it observed: EOF before a terminal, an unparseable final event, a deadline, or its own cancel. It reports each of these as a `session_ended` with `source: adapter` and a structured `reason` (`stream_closed`, `malformed_terminal`, `deadline` or `cancel_requested`), and `source: adapter` is allowed only on `error` and `session_ended`. The adapter reads the harness stream to its close before it yields the terminal. The first harness terminal wins; anything read after it is never yielded, and is reported as one `error{protocol_violation}`, with `source: adapter`, placed immediately before the terminal. An interrupted stream ends in `interrupted`, which is never `succeeded`.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** an observer reports a conclusion it did not reach, or reports one conclusion twice. When a stream ends, its end is interpreted (end-of-file becomes "done", an unreadable last line becomes "fine"), and that interpretation is written in the same voice as the source's own record. The consumer cannot tell what was observed from what was inferred. A second end-marker, or a line after the end, is then either dropped or yielded again, and the consumer sees a sequence that the source never produced.

This shape is symmetric. On the **read side**, a line after a terminal is a violation, not an extra event to pass along. On the **write side**, an adapter that writes a terminal for the harness is fabricating it, and two writers each emitting "done" for one resource is the same fault in the outbound direction. A missing event is a state too: when an adapter process crashes, a `session_started` with no `session_ended` must be read as **unresolved**, not as any terminal. Recognise it by taking any "ended", "done" or "finished" marker and asking who observed it, whether it can occur twice, and whether anything can come after it. If the answers are "the wrapper inferred it", "yes" and "yes", the marker has this shape.

## Options considered

### Option A — Adapter-sourced terminal for what it observed; first harness terminal wins; later lines become one `protocol_violation` before the terminal (chosen)

**Pros:**
- Exactly one terminal is yielded, and nothing follows it.
- Nothing read is silently dropped, and nothing the harness did not say is presented as what it said.

**Cons:**
- The terminal is held until the stream closes, so a harness that keeps its pipe open after its end event delays the terminal until the deadline applies.
- Provenance on every event is one more field for consumers to honour.

### Option B — No terminal event on an interrupted stream (rejected)

**Pros:** nothing invented.

**Cons:** breaks "exactly one terminal event", so a consumer cannot tell an interruption from a stream that is still running.

**Rejected** because an interruption must be observable as an interruption.

### Option C — Synthesise a harness-looking event for the interruption (rejected)

**Pros:** consumers that only understand harness events need no change.

**Cons:** the event says something the harness did not say, and it is indistinguishable from one it did.

**Rejected** because it lies about what was observed.

### Option D — Last terminal wins, or yield duplicates (rejected)

**Pros:** the most recent word is the one a consumer reads.

**Cons:** the first terminal is the one the harness reported first; a later one may be a protocol bug, and yielding it breaks "exactly one terminal".

**Rejected** because it breaks the one-terminal guarantee.

### Option E — Map end-of-file to `failed` or `succeeded` (rejected)

**Pros:** every stream then has a terminal state without a new reason code.

**Cons:** end-of-file is not evidence of either outcome. Mapping it to `succeeded` makes an interruption a success.

**Rejected** because an interrupted run must never be reported as a success.

### Option F — Adapter-side crash recovery (rejected)

**Pros:** orphaned executions would be closed automatically.

**Cons:** a dead adapter process cannot observe anything, so any terminal it wrote afterwards would be invented.

**Rejected** because reconciliation belongs to the control plane, which reads the persisted log.

## Consequences

**Positive:**
- A consumer can assert one terminal per execution, with nothing after it.
- An interrupted stream is visible as `interrupted` with a reason, and `process_succeeded` is `false`.

**Negative / trade-offs:**
- Holding the terminal until the stream closes adds latency, and makes the deadline the only bound on a harness that never closes its pipe.
- Consumers must treat `source` as part of every event, not as optional metadata.

**Risks:**
- **An adapter process crash leaves an execution with no terminal.** This is accepted and documented. A consumer must treat a `session_started` with no `session_ended` as unresolved. There is no runtime workaround; reconciliation is the control plane's job.
- **A harness emits a terminal and then keeps writing.** Mitigation: the `protocol_violation` error carries the first such line as its `cause`, truncated to 4096 characters, and is not copied into committed evidence.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
