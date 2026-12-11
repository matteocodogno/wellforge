---
id: 20261205
slug: workflow-as-code
status: done
approved: 2026-12-05
approved_by: maintainer
rigor: production
created: 2026-12-05
done: 2026-12-05
---

# Workflow as Code (WF-006)

## Problem

The WellForge pipeline — which stages run at each rigor tier, which role runs each stage,
what each stage needs and produces, where the human gates are, which gates block, how many fix
rounds are allowed — exists only as prose, at `06e2dc7`:

- **The authority is spread over ten documents.** `skills/rigor-tiers/SKILL.md` declares the
  tier semantics, `skills/spec-driven/SKILL.md` the lifecycle and artifacts, and
  `commands/{orchestrate,implement,spike,promote,done,spec,plan,tasks,design,eval}.md` each
  restate the part they run. Parts are machine-read (`forge-state.py`'s `GATE_CONDITIONS`,
  `spec-frontmatter.schema.json`, `rigor-budgets.yml`, `model-routing.yml`,
  `security-triggers.yml`, `post-spec-guard.sh`), but no file says "this is the mvp pipeline".
- **The prose contradicts itself.** A read-only map of the checkout found these conflicts
  (cited in the plan):
  - K1: the security floor is "secret scan only; CVEs are not in the floor" in rigor-tiers,
    but "secret scan + critical-CVE audit" in orchestrate, implement and spike.
  - K2: smoke tests are "blocking at mvp" in one rigor-tiers row and absent from every explicit
    mvp blocking list.
  - K3: `security-triggers.yml` says spike reviews on a match; `/wellforge:spike` spawns no
    subagents and has no trigger step.
  - K4: the security review runs before QE, in parallel with QE, after QE (mvp) or after the
    eval (promote), depending on the command.
  - K5: eval remediation is "the same bounded 2-round loop" in orchestrate and promote, and
    uncapped in eval.md.
  - K6: `/wellforge:eval` accepts "all or nearly all tasks checked"; the done gate needs all.
  - K7: an mvp security review is dispatched and its FAIL routed as a defect, but the done gate
    ignores the security verdict below production.
  - K8: done.md says its gate table is generated from `forge-state.py --explain-gate`; nothing
    generates or checks it.
  - K9: refactor, redesign and infra add human gates the tier table does not count.
- **Nothing validates a pipeline.** No script checks that stage dependencies are acyclic,
  that a stage's role exists and holds the tools the stage needs, that a tier keeps the
  security floor, or that a definition cannot lower rigor or let an agent approve its own gate.

## User stories

### US-1: One versioned workflow definition per tier
As a maintainer, I want the spike, mvp and production pipelines written once, as versioned
data, so that the tier semantics have one machine-checkable source.

**Acceptance criteria:**
- AC-1.1: A minimal, versioned workflow schema (`workflow/0.1`, not stable until a later
  approved migration) and one definition per tier describe: the stages in order with their
  dependencies; the role that runs each stage; the artifacts each stage reads and writes; the
  gates — human approval gates, and verification gates with their blocking or advisory mode
  per tier; the retry policy (the per-feature fix-round cap, the debugging attempt limit, and
  how an extension is granted); and the closing step (the done gate).
- AC-1.2: The definitions reproduce today's tier semantics as the rigor-tiers skill states
  them, once the conflicts in US-5 are settled: spike = main loop only, 0 human gates,
  advisory checks plus the security floor; mvp = product owner, one gate (spec), tasks with
  architecture notes, dev agents, QE-light, security on match; production = the full team, two
  gates (spec, plan), design for UI, QE, security on every batch, eval, done.
- AC-1.3: Nothing in a definition restates a value that already has a canonical source: roles
  reference `wellforge-plugin/agents/*.md` by name; the done gate references
  `forge-state.py`'s gate conditions; budgets reference `rigor-budgets.yml`; model tiers
  reference `model-routing.yml`; security dispatch references `security-triggers.yml`;
  statuses and tiers reference `spec-frontmatter.schema.json`. A test fails if a definition
  names a role, tier, status, gate condition or budget key those sources do not define.
- AC-1.4: Verification outcomes are separate from enforcement decisions. A verification
  gate records an outcome (pass, fail, blocked, absent); whether that outcome blocks, is
  advisory, or is ignored at a tier is a separate per-tier policy field. Changing advisory
  versus blocking later is a policy edit, not a schema redesign. (Maintainer constraint, K7.)
- AC-1.5: Evidence carries provenance: every verification outcome a definition consumes (QE,
  security, eval) names the code revision it was produced against, and stages that run in
  parallel (QE and the security review, K4) must reference the same immutable revision. The
  schema can express that evidence is invalidated when the revision changes; WF-006 does not
  implement an invalidation engine. (Maintainer constraint, K4.)
- AC-1.6: The workflow schema is independent of any concrete harness: it names roles, stages,
  artifacts, gates and policies, never a harness, adapter, model provider or runtime API. It may
  reuse the WF-005 validation infrastructure (the stdlib schema-subset validator) without
  depending on the harness contract's schemas.

### US-2: Invalid definitions are rejected
As a maintainer, I want a definition that breaks the rules to fail validation, so that a
workflow change cannot weaken the pipeline by accident.

**Acceptance criteria:**
- AC-2.1: Unknown keys anywhere are rejected (closed schema), as are an unknown schema version,
  a missing required field, and a malformed value.
- AC-2.2: Dependency cycles between stages are rejected, naming the cycle; so is a dependency
  on a stage that does not exist.
- AC-2.3: Illegal privilege changes are rejected: a stage that writes artifacts or code
  assigned to a role whose agent file cannot write (for example `scout`); a stage that grants a
  role tools beyond its agent file; any stage that lets an agent pass a human approval gate
  (approval is always the main loop asking the person); a review or evaluation stage assigned
  to the role whose work it reviews.
- AC-2.4: Illegal rigor changes are rejected: a tier without the security floor; a higher tier
  that drops a gate, stage or blocking check a lower tier has; a blocking gate made advisory
  below its tier rule; a fix-round cap above the rule; a definition that would let a feature's
  recorded rigor go down (rigor is raise-only, as `post-spec-guard.sh` enforces today).
- AC-2.5: Each rejection names the rule, the location in the definition and the expected value.

### US-3: Golden fixtures for the three tiers
As a reviewer, I want golden fixtures that pin each tier's pipeline, so that a change to a tier
is a visible diff, not a silent drift.

**Acceptance criteria:**
- AC-3.1: The committed spike, mvp and production definitions are golden: a deterministic
  rendering of each (the stage graph, roles, gates and their modes, artifacts, retry policy)
  is committed, and a test fails when a definition changes without its golden.
- AC-3.2: A set of invalid fixtures, one per rule in US-2, each rejected with the expected
  message; a fixture that should be valid but is rejected also fails the suite.
- AC-3.4: A check's mode distinguishes `blocking`, `advisory`, and `unmodelled` (not stated by
  any source, absent, or not exercised). Absence from a blocking list is never encoded as
  advisory; each encoded mode is validated against actual behaviour by the compatibility tests,
  and every unresolved gap is recorded for WF-010.
- AC-3.3: The canonical prose is generated from, or checked against, the definitions: the tier
  table in the rigor-tiers skill becomes a generated block with a drift check, and the done.md
  gate table is generated from `forge-state.py --explain-gate` with a drift check (closing K8).

### US-4: Compatibility with existing commands
As a user, I want my existing commands to behave as before, so that adopting workflow-as-code
changes nothing I depend on.

**Acceptance criteria:**
- AC-4.1: Every command keeps its current behaviour; no command is rewritten to read the
  definitions at run time in this feature.
- AC-4.2: A compatibility test checks the definitions against the commands and the machine
  sources: every command a definition names exists (`adapters/canonical.py`); the gate tiers
  agree with `post-spec-guard.sh`'s task-creation gate and `forge-state.py`'s done gate; the
  tier set and status set agree with the frontmatter schema; the human gate count per tier
  agrees with the rigor-tiers skill.
- AC-4.3: Any command or skill prose changed to settle a conflict (US-5) is regenerated into
  the adapters with the generators (Codex package never edited by hand), and the existing
  adapter, codex-plugin, forge-state and hook suites stay green.

### US-5: The conflicts are settled, once
As a maintainer, I want each prose conflict decided and written in one place, so that the
definitions encode a single truth.

**Acceptance criteria:**
- AC-5.1: For each of K1–K7 and K9 the definitions encode one answer (see Open questions), the
  prose that disagreed is corrected or derived, and the decision is recorded.
- AC-5.2: Any answer that changes behaviour (not only wording) is an approved migration: it is
  listed in `PLUGIN-MIGRATIONS.md` with the reason and how to keep the old behaviour, and it is
  not applied without the maintainer's approval at the spec gate.

### US-6: A compiled, immutable execution plan
As the future WF-009 scheduler, I want a validated workflow compiled into a deterministic,
immutable, machine-readable execution plan, so that orchestration semantics never have to be
reinterpreted from prose by a model.

**Acceptance criteria:**
- AC-6.1: A compile operation turns a definition into an execution plan with its own explicit
  schema version, distinct from the definition schema.
- AC-6.2: The plan represents the steps and their dependencies as a validated DAG; it resolves,
  or immutably identifies (by path and content hash), every canonical reference it relies on;
  it lists the abstract harness capabilities each step requires; and it carries the applicable
  gate references, their enforcement semantics and the execution limits (fix-round cap,
  attempt limit, extensions).
- AC-6.3: Output is canonical and deterministic (same inputs, byte-identical plan) and carries
  a content hash over that canonical form.
- AC-6.4: Compilation refuses a definition that is invalid or only incompletely validated
  (validation exit 3): an execution-ready plan is never produced from a partial check.
  Rendering for documentation may still work on an incompletely validated definition, and
  says it is not execution-ready.
- AC-6.5: The plan is consumable without Markdown interpretation: nothing in it requires
  reading a command or skill body. The semantic rules that compare definitions with prose are
  migration and consistency safeguards in the repository's tests, not a runtime dependency of
  the plan or of a future control plane.
- AC-6.6: WF-006 implements no scheduling, persistence, execution or runtime policy
  enforcement.

## Note on the conflict identifiers
K8 (the done.md gate table claimed as generated) has a single correct answer and is closed by
AC-3.3, so it is not an open decision. The read-only map also listed K10 (security verdict
"absent, not null" — found consistent, no conflict) and K11 (a historical design document,
superseded by the current skill); neither needs a decision. The gaps in numbering are
intentional.

## Amendment (2026-12-11, operator-approved): one read-only consumer of the compiled plan

WF-009 (`specs/20261211-headless-runner`) is the "future WF-009 scheduler" that US-6 names as the consumer of the compiled plan. The
repository guard behind AC-4.1 and AC-6.6 (`run_time_problems` in `scripts/tests/workflow-compat.test.py`) said that no plugin script
other than `workflow.py` refers to a compiled plan. The operator approved ("option A") this amendment:

- `scripts/forgesched/request.py` is the one authorized read-only consumer of a compiled plan. The exemption is the exact path, not
  the `forgesched` package and not any directory; every other command, agent, hook, skill and script stays flagged.
- It is read-only. The guard re-checks the exempted file on every run and reports any write or alteration that may name a compiled plan,
  and any reach for the plan writer (`workflow.py`, `compile_tier`, `plan_bytes`). Only `workflow.py` writes a plan (AC-6.3 is unchanged).
- Plan validation is not restated: the plan's schema, `plan_sha256` integrity and immutable identity are checked by the WF-007 store's
  `create_run` with `workflow.py`'s own validators, and the run stays bound to that hash.
- AC-6.6 is unchanged for WF-006 itself: it implements no scheduling. The scheduler is WF-009's.

## Follow-ups (backlog, created by this feature)
- **WF-010: stricter security enforcement** — e.g. a recorded security FAIL blocking the mvp done
  gate, expressed as a policy change on top of AC-1.4.
- Evidence invalidation when the code revision changes (AC-1.5 makes it expressible; the
  engine is future work).
- **WF-011: diagnostic evaluations** that run before every task is checked and are never read
  by the done gate.
- WF-010 also receives: unmodelled check modes (AC-3.4), the missing security step in
  spike→mvp promotion, and any proposed relaxation of a workflow-specific security check.
- **WF-009: scheduler** consumes the compiled execution plan (US-6).
- Recorded separately, out of scope: rigor-tiers says "7 agents" (there are 11); Groma has no
  `agent-scout` component (pre-existing).

## Non-goals
- A workflow engine, scheduler, runner or evidence-invalidation engine; commands keep running
  from their prose.
- Changing gate thresholds, the security floor's CI implementation, the CLI or generated
  projects.
- Workflow definitions for the bugfix / refactor / redesign / infra goal types beyond recording
  their extra human gates (K9) as data; their full pipelines can follow.
- Per-project custom workflows (a project overriding the tiers).

## Open questions — decided by the maintainer on 2026-12-05 ("approvo con i consigli": every recommendation accepted; K7 option A)
- [x] **K1 security floor.** Decided (revised 2026-12-05): the global security floor is the
  secret scan only (verified: `.github/workflows/security-floor.yml` runs betterleaks only and
  says the CVE promise was never run there). Workflow-specific security checks are distinct from
  the floor and may still block in a given workflow: `/wellforge:spike` keeps its blocking local
  critical-CVE audit, and mvp QE keeps blocking on the CVE audit through an explicit rule. No
  existing security enforcement is weakened; any relaxation is a future WF-010 policy decision.
  Prose that calls the CVE audit part of the floor is corrected to call it a workflow check.
- [x] **K2 smoke tests at mvp.** Recommended: not blocking (every explicit list agrees); fix the
  one rigor-tiers row. Wording only.
- [x] **K3 spike security review.** Recommended: `/wellforge:spike` does not dispatch a reviewer
  (no subagents); `/wellforge:implement` on a spike feature runs it as mvp and reviews on match.
  Fix `security-triggers.yml`'s comment. Wording only.
- [x] **K4 security review order.** Recommended: one rule — after implementation, in parallel
  with QE, before the eval, at every tier where it runs; promote's "after the eval" aligned to
  it. Changes promote's order (behaviour, small). Decided, with the constraint that QE and the
  security review run against the same immutable revision (AC-1.5). Intentional behaviour
  change, documented and covered by focused regression tests.
- [x] **K5 eval remediation cap.** Recommended: eval remediation shares the per-feature 2-round
  cap (as orchestrate and promote say); eval.md states it. Wording plus consistency.
- [x] **K6 eval precondition.** Decided (amended 2026-12-05 after eval 1, option A): the
  **official** evaluation — the one the done gate reads — requires every engineering task
  checked, **excluding the single canonical closing task** that moves the feature to done (the
  task `/wellforge:tasks` always appends: "all gates green, spec status → done"). The closing
  task is identified structurally, never by position alone; a missing, duplicate or ambiguous
  closing task exempts nothing. The done gate still requires every task checked, the closing
  task included. Diagnostic evaluations are not implemented (WF-011). Intentional behaviour
  change, documented and covered by focused regression tests. The earlier rationale ("an early
  report could never close the feature") was wrong — the done gate ignores changes under
  `specs/` when judging eval staleness — and is corrected in the ADR and the migration entry.
- [x] **K7 mvp security verdict.** Option A (recommended): keep today's gate (mvp ignores the
  security verdict) and say so plainly in the definition and the prose — no behaviour change.
  Option B: a recorded security FAIL also blocks mvp's done gate (absent stays fine) — a gate
  behaviour change, needing a migration entry. Decided: **A**; stricter mvp security
  enforcement is a follow-up for **WF-010**, made possible by AC-1.4.
- [x] **K9 goal-type gates.** Recommended: recorded as data on the goal types (refactor and
  redesign: +1 human gate; infra: +1 for production-like infra only), not counted in the tier.
- [x] **Groma pin (2026-12-05, after eval 1).** The pinned `groma.md` moves from 0.6.6 to 0.8.0
  (the version the map was curated with), after a review of its breaking changes; the map is
  regenerated through the tool and WF-006's components are mapped. If the upgrade needs
  substantial unrelated changes, it stops and reports the blocker.
- [x] **Security invariants (2026-12-05, after eval 1).** Editing `catalogue.json` cannot silently
  remove mandatory protections: the validator holds a minimal trusted invariant — the secret
  scan is in the global floor and blocking at every tier; the critical-CVE audit stays blocking
  where it is required today (spike's local audit, mvp and production QE) — without making the
  CVE audit part of the floor and without duplicating the catalogue.
- [x] **Fix-round extension (2026-12-05).** The maintainer authorized exactly one additional fix
  round for WF-006 (a feature-specific exception; the global two-round policy is unchanged). Scope:
  the K6 lifecycle correction, tests for the surviving mutants and the two missing planned tests,
  the security invariants, the run-trace completion, the Groma upgrade and mapping, and final
  verification and evaluation. If it fails, no further rounds are authorized.
- [x] **Closing-task contract (2026-12-05, after official eval 2).** Release-blocking: WellForge
  must not generate a closing task its own official evaluation rejects. `commands/tasks.md`
  states the canonical closing-task format forge-state enforces (title phrase, `refs: all ACs`,
  `touch:` confined to the feature's own `specs/<feature>/`), unambiguously; a producer-consumer
  contract test pins the two together; the existing guard-degraded-mode T8 example is covered.
  The fail-closed behaviour and the exemption's narrowness are not weakened to accommodate
  malformed tasks. plan.md and the floor ADR are brought in line with the final implementation,
  history preserved.
- [x] **Validator distribution and Groma (2026-12-05).** The plugin's copy of the WF-005
  validator is a generated distribution artifact: one canonical source, a deterministic sync
  command, and a CI drift check. Orchestration (the definitions and plan), canonical skills and
  canonical policies stay distinct. The Groma architecture map is updated for the components
  WF-006 introduces, through the Groma tooling.
- [x] **Location.** Recommended: definitions and schema under `wellforge-plugin/config/workflows/`
  (they ship with the plugin, like the other configs), validator as a plugin script that the
  adapters ship through `deterministic.py`; reuse the WF-005 stdlib schema-subset validator
  rather than writing a second one (the plan decides how it is shared).
