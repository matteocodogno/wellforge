# 20261203 — Headless Session Cost Is the Session's Final Total, Not a Sum Over Invocations

**Date:** 2026-12-03  
**Status:** Accepted (WF-003 spec amendment SA-2, approved 2026-12-03)  
**Deciders:** WellForge maintainers (WF-003 owner, who approves what the pilot measures and reports)  
**Project:** WellForge pilot measurement (`scripts/pilot-evidence.py sessions`, `docs/pilot/data/sessions-*.json`)

---

## Context

Pilot features are built by headless `claude -p` invocations, and a feature's work can be continued with `--resume`, so several invocations share one `session_id`. In each invocation's JSON output, `total_cost_usd` and `modelUsage` are cumulative for the whole session, while `duration_ms` and `num_turns` are per invocation. B-01's own files show it. The four `run-mvp-*.json` files share one session, and their `total_cost_usd` values are 0.68, 2.27, 2.86 and 3.42. The four `run-prod-*.json` files share another, with values rising from 0.91 to 6.23. Summing the mvp values gives $9.22, and summing the production values gives $13.72. Both sums count the same spend several times over. The figures B-01 reports, $3.42 and $6.23, are the final values. The cost of a feature is a spend figure that the pilot's release decision and its budget depend on, so it must not be inflated by counting the same spend several times.

## Decision

We will record the cost of a headless session as the session's final `total_cost_usd`, which is the value in its last invocation. A feature's cost is the sum of that figure over its distinct sessions. Wall time and turns are the sums over invocations of `duration_ms` and `num_turns`, because those two fields are per invocation. Every raw value is kept in the per-run records, so either reading can be recomputed. `scripts/pilot-evidence.py sessions` implements this rule, and exits 2 on a missing field or on a cost that decreases along a chain.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a figure that a tool reports as "so far" is added up as though each report were a separate increment. The same identifier appears on several records, the value rises across them, and adding them counts the early spend several times over. The mirror mistake is just as real: taking one record as the total when the records are in fact increments, which undercounts. Both come from treating one field as having the same meaning in every record, when its meaning depends on what the tool reports. Any tool that writes a running total, including a counter, a usage meter or a retry count, can be misread this way.

This shape is symmetric. It appears on the **read side** in any script or dashboard that sums a field across records without checking whether the field is cumulative, and on the **write side** in a summary that records one of these fields as if it were a per-event value. It appears in **both directions** of the arithmetic: over-counting by summing a cumulative field, and under-counting by taking one record of an increment field as the whole. It appears for **other counters** too: token usage, cache reads and OpenTelemetry counters are reported the same way, and must be read with the same question. Recognise it by looking for one identifier on several records and a value that rises monotonically across them. Then ask, for each field, whether it is the value so far or the value added by this record. If the answer is not stated in the source, the field has this shape until someone has checked it.

## Options considered

### Option A — Final cumulative total per session, summed over distinct sessions; per-invocation fields summed (chosen)

**Pros:**
- Matches the number the tool itself reports at the end of the session.
- Reproduces B-01's stated figures, $3.42 and $6.23, from the same method as the new measurements.
- Works unchanged for sessions that were never resumed.
- Keeps every raw value, so a different reading can be recomputed without re-running anything.

**Cons:**
- A session whose final invocation is missing is undercounted. The rule itself cannot detect that, because the earlier values are still valid. It is visible only from the raw per-invocation values.
- The rule requires a reader to know each field's semantics. A future field whose meaning is not recorded here would need its own decision.

### Option B — Sum over invocations (rejected)

**Pros:** simple; every invocation is counted.

**Cons:** on `--resume`, each invocation's cost already contains the earlier ones. The mvp session would be reported as $9.22 instead of $3.42, and the production session as $13.72 instead of $6.23.

**Rejected** because it double-counts spend, and the cost figure is used to decide whether a run stayed within budget.

### Option C — OpenTelemetry `api_request` sums as the primary figure (rejected)

**Pros:** finer granularity, one record per API request.

**Cons:** it exists only when the telemetry sink is running for the session, and B-01 did not guarantee that. The specification names the JSON output fields as the source. The telemetry stream also carries account identifiers, so it cannot be a committed source of record.

**Rejected** because it depends on a sink that may not have been running, and because the spec names a different source.

## Consequences

**Positive:**
- Cost figures in the evidence record are the session totals that the tool reports, and they are comparable with B-01's figures.
- Future pilots and any tool that totals `claude -p` runs have one rule to follow, and the same rule covers resumed and fresh sessions.

**Negative / trade-offs:**
- Anyone totalling pilot cost by hand must group by `session_id` first. Summing the JSON files directly gives a wrong figure.

**Risks:**
- A chain whose final invocation is absent is undercounted, and the summing rule does not detect it. Mitigation: the per-invocation values are kept, so a reader can see that a chain stopped early, and the evidence record shows the run count per session.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
