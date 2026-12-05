# 20261205 — The Official Eval Requires Every Engineering Task Checked, Excluding the Canonical Closing Task

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; K6 decided, amended 2026-12-05 after eval 1 to option A; amended 2026-12-05 (round 5) with the canonical closing-task format; intentional behaviour change in plugin 2.79.0)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/commands/eval.md`, `wellforge-plugin/config/workflows/production.json`, `forge-state.py`)

---

## Context

`/wellforge:eval` writes `eval-report.md`, which `/wellforge:done` reads. Its precondition said "all or nearly all tasks checked", while the done gate requires every task checked and more than zero tasks, so an official report could be written while engineering work was still open. The spec decided that only the official evaluation is in WF-006's scope, and that diagnostic or intermediate evaluation is a follow-up (WF-011), not a flag added now.

The first version of this decision made the official eval require *every* task, with the reason that an earlier report "could never close the feature". That reason was wrong: `forge-state.py`'s `last_code_change()` ignores changes under `specs/` and `.forge/`, so ticking a box in `tasks.md` does not make an eval stale. The rule also deadlocked the standard flow. `/wellforge:tasks` always appends a closing task, "all gates green, spec status → done", which can only be ticked after the eval has passed, so an eval that needed it checked first could never run. Eval 1 found this, and the maintainer chose option A below on 2026-12-05.

## Decision

We will make the official evaluation, the one `/wellforge:done` reads, refuse to run unless `tasks.md` exists and has at least one engineering task, and every **engineering** task is checked: every task except the single canonical closing task. `forge-state.py` identifies the closing task structurally and reports it (`tasks.closing`, `tasks.closing_status`, `tasks.engineering_unchecked`, `tasks.official_eval_ready`). A task is the closing task only when exactly one task title carries the phrase "all gates green" followed by "→ done", its `refs:` say `all ACs`, and every `touch:` path lies inside the feature's own `specs/<feature>/` directory. A missing, duplicate or ambiguous closing task, or one that fails those checks, exempts nothing. The done gate is unchanged: it needs every task checked, the closing task included. The production definition records the precondition on the evaluate stage with `for: "official"` and `except: "closing-task"`. WF-006 adds no `--diagnostic` flag, no `eval-diagnostic.md` and no evaluator diagnostic mode.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a guard is tightened to match the next step's condition without asking what that step's own output is, so the guard requires something that only the guarded step can produce and the flow cannot finish. The reverse mistake is a guard looser than the gate that reads its output, so a record is written under a condition the consumer will not accept. Both come from stating a precondition without tracing the whole lifecycle (what each step needs, and what each step makes possible), and from giving a reason for it that nobody checked against the code (here, that ticking a box staled the eval).

The symmetric cases: **producer and consumer**, where the command that writes a record and the gate that reads it must state the same condition from the same source, except for the one item that depends on the record itself, which is named and identified structurally. **Official and intermediate**, where an early report with the same verdict field and a similar name is taken for the official one; the official report must be distinguished by what makes it official, not by its name. **Command and skill prose**, where a sentence that describes the guard and the code that enforces it must agree, or the prose is the thing that runs. **Exemptions**, where an exemption that is matched by position or by count ("the last task") exempts the wrong thing as soon as the list changes; identify it by structure, and when the structure is ambiguous exempt nothing. Recognise it wherever a precondition mentions a step that comes later in the same lifecycle.

## Options considered

### Option A — Official eval requires every engineering task, excluding the canonical closing task (chosen)

**Pros:**
- The standard lifecycle has no cycle: engineering tasks done, official eval, PASS, then the closing task is ticked and the done gate passes.
- The exemption is one structurally identified task, never a position, a count or "nearly all".
- The precondition is recorded as data with `for: "official"` and `except: "closing-task"`.

**Cons:**
- A user who wants an early read on the feature must wait until every engineering task is checked, or stay on plugin 2.78.x (the migration entry says so).
- No early evaluation is offered until WF-011.
- A hand-written closing task that departs from the canonical phrase is not recognised, and then every task must be checked. That is the safe direction.

### Option B — "All or nearly all" (the previous behaviour, rejected)

**Pros:** lets the eval run during implementation.

**Cons:** an official report is written while engineering work is still open, and "nearly" is not checkable.

**Rejected** because the report the done gate reads should describe finished work, and the exemption has no definition.

### Option C — Every task checked, closing task included (the first version, rejected)

**Pros:** the eval and the done gate state the same condition.

**Cons:** the closing task can only be ticked after the eval passes, so the standard flow cannot finish. The reason given for it was also wrong, because ticking a box under `specs/` does not stale an eval.

**Rejected** because it deadlocks every feature built by the standard tasks derivation.

### Option D — A `--diagnostic` flag inside `eval-report.md` (rejected)

**Pros:** one command for both uses.

**Cons:** the done gate would have to learn to tell the two reports apart, and a report that is correct for one reader is wrong for the other.

**Rejected** because it makes the done gate responsible for a distinction the eval should carry; the diagnostic evaluation is deferred to WF-011, where it can be a separate artifact.

## Consequences

**Positive:**
- An official eval PASS describes a feature whose engineering tasks are all done, and the lifecycle can finish without a cycle.
- The behaviour change is recorded in `PLUGIN-MIGRATIONS.md` with the reason and how to keep the old behaviour.

**Negative / trade-offs:**
- The eval waits for implementation to finish, so the "early read" some users wanted is not available.

**Risks:**
- A user runs the eval early and reads the report as final. Mitigation: the command refuses until every engineering task is checked, so the report it writes is always the official one.
- A feature with two tasks that look like the closing task exempts none of them. Mitigation: `closing_status` says `duplicate` or `malformed`, with a reason, in `forge-state.py`.
- A future diagnostic evaluation reuses the official file name. Mitigation: WF-011 must write a separate artifact; this ADR is cited when it is designed.

---

## Amendment

**Amended 2026-12-05 (round 5).** The decision above stands (option A, chosen after eval 1 FAIL 72.7 and shipped, eval 2 PASS 84.5). This records the producer side of it, which the ADR left implicit.

**The gap.** `forge-state.py` recognised the closing task by three conditions (the title phrase, `refs: all ACs`, every `touch:` path inside the feature's spec directory), but `/wellforge:tasks`, the command that writes that task, stated only the phrase. WellForge could therefore generate a closing task that its own official eval rejected, and the real `specs/20261202-guard-degraded-mode` T8 (which also touches `.forge/runs/*`) is classed `malformed`. This is the failure shape above (producer and consumer stating different conditions) on the one item both sides name.

**The canonical closing task**, now stated in `commands/tasks.md` with a literal example and in the spec-driven skill's tasks.md block:

- title: the phrase `all gates green` … `→ done` (case-insensitive, `->` also parses);
- `refs: all ACs`, exactly;
- `deps:` on the other tasks;
- `touch:` confined to the feature's own spec directory: `` `specs/<id>-<slug>/*` ``, nothing else. A task that must also touch another path is an engineering task, not the closing task.

**What did not change.** The rule is not weakened and the exemption is not broadened: a wrong shape is still `malformed`, exempts nothing, and the official eval refuses until every task is checked. The guard-degraded-mode T8 stays `malformed` (fail closed), and a test pins that. Only the explanation changed: `closing_reason` now names the task, the offending field or path and the canonical format.

**Guarding the contract.** A test extracts the closing-task example from `commands/tasks.md` and from the spec-driven skill and runs it through `forge-state.py`, so a documented format that drifts from the parser fails; the same task rewritten to the canonical format is `single`. `PLUGIN-MIGRATIONS.md` (2.79.0) tells a user whose existing closing task does not match how to bring it to the canonical format before the official eval. The Option A "Cons" entry about a hand-written closing task is thereby answered: the safe direction remains, and the way out is documented and its reason actionable.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
