---
spec: 20261210
status: approved
approved: 2026-12-10
---

# Plan: factory performance (WF-024)

The spec is the requirement source; this file is the only design source. No section is
repeated in an ADR: the one ADR (`docs/adr/20261210-revision-bound-evidence.md`) records
only the gate-migration decision and points here.

## 1. Evidence (Phase A, 2026-12-10, accepted)

| WF-008A wall time 61.1 h | share |
|---|---|
| design before code (4 reviews, 3 plan revisions) | 15% |
| first-pass implementation | ~24% |
| checkpoint-1 QE + 2 remediation rounds + approvals | 28% (10.3 h of it confirmed or inferred operator wait) |
| real-runtime verification, CI, final rounds, eval | 22% (CI itself 47 min) |
| acceptance → merge | 10% |

Operator waits: confirmed from the transcript (F-1 5.3 h, preflight 0.45 h, acceptance
5.4 h) vs inferred from commit gaps on 12-07/12-08 (~14 h). Tokens per task (input-
equivalent): WF-006 2.6M, WF-007 6.3M, WF-008 17M. Normative corpus 146k words; plan.md
read 46 times by subagents. 64 full `check --quick` runs in the WF-008 window.

## 2. P1 — envelope, materiality, non-blocking questions

- **Frontmatter** (`config/spec-frontmatter.schema.json`, `skills/spec-driven`):
  `risk` enum `low|standard|critical`; `envelope` object: `preauthorized` (array of
  strings), `budgets` (object; keys `fix_rounds`, `review_rounds`, `benchmark_runs`:
  integer ≥ 0; `usd`, `tokens`, `benchmark_tokens`: number ≥ 0; no other keys).
  `risk` is a lifecycle field for drift (raising it is not drift); `envelope` is not
  (a changed authorization re-syncs tasks, visibly). The post-spec guard refuses widening
  the envelope (a new `preauthorized` item, a raised or removed budget, adding or removing
  the block on an existing spec) and fails closed when it cannot compare (R-B4).
- **Materiality** (canonical text: `skills/spec-driven/SKILL.md` § Governance; the
  commands link it): the four classes of AC-1.2. Delegated decisions go to decisions.md.
  A question in a material class is recorded as a pending decision and the run continues.
- **tasks.md grammar** (parse in `forge-state.py`):
  - task line: `- [ ] T3: title — refs: … — deps: T1, Q1 — completes-after: T2`
    (`completes-after` optional; ids are `T…` or `Q…`).
  - section `## Pending decisions`, one line each, not a checkbox:
    `- Q1 (open): <question> — class: <material class> — blocks: T4, T5`
    `- Q1 (answered 2026-12-10): <question> — answer: <one line>`
  - Fail closed (R-B3): a `- Qn` line elsewhere, or with a state other than `(open)` /
    `(answered …)`, reads as open and is a problem; a `Qn` named in an edge but not defined
    fails the gate. Legacy `deps:` prose is ignored; ranges `T1–T5` expand.
  - A `Qn` in `deps:` blocks the start; in `completes-after:` only completion. `blocks:`
    names the tasks for the reader; the edges are what forge-state uses, and a `blocks:`
    task without the matching edge is reported as a problem.
- **forge-state** feature output gains `schedule`:
  `{startable: [ids], waiting_start: {id: [blockers]}, waiting_completion: {id: [blockers]},
  open_questions: [ids], problems: [str]}`. Done-gate conditions added: "no open
  question" (every tier) and "completes-after satisfied" (every tier: a checked task
  whose completes-after blocker is unchecked or open fails).
- **implement/orchestrate**: Step 2 reads `schedule`; an open question removes only the
  tasks it blocks from the batch; completion-blocked tasks may be implemented and are
  checked only when the blocker clears. No new scheduler.
- **Design review** (`skills/rigor-tiers` § Risk): count by effective risk (AC-1.5).

## 3. P2 — revision-bound evidence

- **Policy** `wellforge-plugin/config/evidence-policy.yml`:
  ```yaml
  version: evidence-v1
  enabled: false            # shadow until T5 proves the replay; T5 flips it
  classes:                  # first match wins; unmatched = input to every kind
    trace:        { paths: [".forge/**"] }
    own-outputs:  { paths: ["{feature}/eval-report.md", "{feature}/qe-report*.md",
                            "{feature}/security-report*.md"] }
    other-specs:  { paths: ["specs/*/**"] }          # after own-outputs; own dir excluded
    roadmap:      { paths: ["docs/plans/**"] }
  kinds:
    eval:     { not_inputs: { trace: "...", own-outputs: "...", other-specs: "...", roadmap: "..." } }
    qe:       { not_inputs: { trace: "...", other-specs: "...", roadmap: "..." } }
    security: { not_inputs: { trace: "...", other-specs: "...", roadmap: "..." } }
  ```
  Each `not_inputs` entry carries its reason. `own-outputs` (the feature's eval, QE and
  security reports) is a non-input of every kind, and an own-directory edit classified
  `lifecycle` by `_classify` (only checkboxes or lifecycle frontmatter changed) is too —
  otherwise ticking the closing task after the eval would stale the eval forever (R-B1).
  Otherwise the feature's own spec directory (spec, plan, task text, decisions) is an
  input to every kind; so are tests, docs/adr,
  README, site, agent instructions, dependencies and config. `other-specs` never matches
  the feature's own directory.
- **Recording**: eval-report.md frontmatter gains `revision:` (full sha judged) and
  `environment:`. Every kind records an environment id (R-B7): `<plugin version>` plus,
  for eval, `/<rubric version>`; the current id comes from the running plugin's
  plugin.json and the resolved rubric. Missing, `unknown`, or not computable → stale. Trace `verdicts` stays PASS/FAIL; a new optional trace
  key `evidence: {qe|security|eval: {revision, environment, policy, scope}}`.
- **Applicability** (`forge-state.py evidence_applies(kind, record, feature, root)`):
  stale unless `revision` resolves (`git cat-file -e`), `policy` equals the current
  version, `environment` equals the current one, and every path in
  `git diff --no-renames --name-only <revision> HEAD` plus dirty paths (status with
  `--no-renames`) is in a `not_inputs` class (R-B6: a rename lists both paths).
  Returns `{applies, changed_inputs[:20], reason}`.
- **Gate**: with `enabled: false` the eval-staleness condition stays legacy and the
  output carries `evidence_shadow` (new result + agreement flag). With `enabled: true`:
  eval freshness = `evidence_applies(eval)` when eval-report has `revision`, else legacy
  (old reports keep working, conservatively); QE/security evidence with a `revision` must
  apply; evidence without one is judged as today. The gate reads the NEWEST verdict of
  any scope and needs PASS and `scope: full`; a missing scope counts as full only in a
  trace started before the policy's `enabled_since` date (R-B2).
- **Replay test** (T5): legacy vs new on synthetic repos and on this repository's
  WF-005…WF-008 eval commits; assertion: whenever legacy says stale, new says stale
  unless every changed path is in a declared non-input class; list the cases where new
  is stricter (expected: spec/plan edits after the eval).
- **PERF-11**: `verdicts.eval` comes from eval-report.md (verdict, score, revision) when
  present; traces become `history` (all entries, ordered). The trace score is the last
  evaluator entry, not the first. A trace eval FAIL fails the gate unless the report's
  `revision` strictly descends from the FAIL's revision; without both revisions, unless
  the report changed after the FAIL run finished (R-N1).
- **Process** (QE agent, `skills/rigor-tiers` § Routing a QE FAIL, `systematic-debugging`):
  fix rounds run the failing checks plus the touched modules' tests (`scope: targeted`),
  then one final full gate (`scope: full`). Generated-artifact drift (e.g. the Codex
  package) is regenerated and re-run before any environment attribution. No heuristic
  override of a deterministic failure.

## 4. Risk axis

- `config/risk-policy.yml` (`version: risk-v1`): `critical_paths` globs (the done gate,
  gate configs, guard hooks, forgerun/forgeworker) plus "any security-trigger path rule".
- forge-state `risk: {declared, derived, effective, assessed, reasons}`; derived from the
  union of tasks' `touch:` via `security-triggers.py`'s matcher (imported) and
  `critical_paths`. `touch: unknown`, or a missing/empty `touch:` (R-B5) →
  `assessed: false`, effective ≥ standard.
- `hooks/scripts/post-spec-guard.sh`: refuse `risk` lowering (absent counts as standard).
- What risk changes (rigor-tiers § Risk, one table): design reviews (0/0/1), effort cue
  (low: moderate; standard: per tier; critical: full + owasp at frontier), mid-feature
  checkpoints only at critical and only when authorized. Mandatory gates: unchanged.
- *Amendment 2026-12-10 (operator decision, US-6).* Superseded in part by **risk-v2**: ordinary
  HTTP surfaces derive standard, while every other trigger, critical path or critical content
  stays critical. The normative source is `config/risk-policy.yml`; the decision is recorded in
  ADR `docs/adr/20261210-native-profile-and-risk-v2.md`. The text above is risk-v1, kept as
  history.

## 5. P3 — context packs and compact records

- `wellforge-plugin/scripts/context-pack.py <feature> <task>` (stdlib + forge-state's
  parser via importlib): sections Task, Acceptance criteria (full text of each `AC-x.y`
  in refs, continuation lines included), Plan sections (every `§n[.m]` in the task text →
  that heading's section of plan.md), Dependencies (deps / completes-after / questions
  with state), Security invariants (spec `## Security`/`Invariants` and plan
  `## Security` sections, if any), Authorized scope (touch:), Retrieve on demand (other
  headings of spec/plan, ADRs named in the plan, `normative: false` files listed as
  non-normative). Missing AC id → listed under "Unresolved references", exit 0.
- `commands/implement.md` / `orchestrate.md`: pass the pack in the dispatch prompt;
  agents (`backend-dev`, `frontend-dev`, `devops`) read it first, retrieve more on
  demand, never skip an AC.
- `skills/spec-driven`: § Canonical sources (one source per requirement/decision; ADR
  only for cross-feature decisions; history/feasibility files carry `normative: false`);
  § decisions.md compact rule (AC-4.4). Agent prompts updated to match.
- Observability: `agents[].model` (exists) and new optional `agents[].effort`
  (string; `unknown` when not reported). `run-report.py` accepts it.

## 6. Benchmark (progressive, after implementation)

- Arms: A = plugin at `e8491d3` (era process: plain command), B = `ced58f3` + the
  WF-series operator directive preamble (checkpoints, reviews, approvals), C = WF-024
  branch + an envelope. A process comparison, not a plugin-only one. The exact plugin
  version of the operai reference run is unknown.
- Corpus (each from a fresh single-commit repo built with `git archive <base>`, held-out
  tests removed, no other refs): 1 bug fix `b2c57b0`; 2 low-risk feature in the
  `hono-react` preset; 3 WF-002 follow-ups subset; 4 F-1 trusted-group socket check.
- Same model, harness (`claude -p --plugin-dir`), budgets per task across arms:
  6M / 10M / 22M / 28M input-equivalent tokens (cache read 0.1×, write 1.25×, output 5×,
  priced with `config/model-pricing.yml`); 2 h wall per run. Stage 1: tasks 1–2 × A,B,C
  (max 48M); Stage 2: tasks 3–4 × B,C (max 100M); Stage 3 only within what remains.
  Hard stops: 150M aggregate, 16 runs, USD 100 of confirmed charges — if charges cannot be
  established, only confirmed included usage, else stop before paid execution.
- Interventions: questions attempted in headless mode are counted (scripted responder,
  zero wait). Acceptance: the held-out tests, run by the harness, never by the agent.
- Report: per run time, tokens, interventions, acceptance, residual defects, cap/fail
  status; no significance claims.

### 6.1 Amendments (operator decisions, 2026-12-10)

The design above is the original approved plan, kept unchanged. The operator changed the
executed scope in three decisions, each made after the evidence before it. The record of every
run is `benchmark/benchmark.md`.

| When (UTC) | Operator decision | Effect on the matrix |
|---|---|---|
| 09:20 | After interim T1 results: add **D** (native Claude Code, no plugin: plan, approval, implement, test, review) on T1 before any T2 run. Let the running A and B finish within their limits, with no budget extension or restart | Arm D added |
| 11:16 | T1 accepted as **directional evidence, not a conclusive controlled benchmark**. Run only **T2-C and T2-D**, sequentially | T2 × A, B **omitted** |
| 12:52 | Native-profile directive (spec US-6): validate with **T2-E** (`--profile native`) and **T1-E** (enforcement tests plus one execution smoke, AC-6.8) | Arm E added (T2 run, T1 smoke) |
| 15:31 | Native and T2-E accepted as directional evidence. **No T3, T4 or further benchmarks** | Stage 2 (T3–T4 × B, C) and Stage 3 **omitted** |

Executed scope, by classification (benchmark.md):

| Classification | Runs |
|---|---|
| Completed | t1-D, t2-D, t2-E |
| Incomplete | t1-A, t1-B (harness credential fault), t1-C (token cap), t2-C (QE BLOCKED) |
| Invalid | t1-D-auth-fault (credential failure at start; rerun as t1-D) |
| Outside the run budget | t1-E deterministic smoke; read-only external security checks |
| Deliberately omitted | t2-A, t2-B, all of T3 and T4 |

8 of 16 runs were used: 11.16M of 150M tokens, $0 of confirmed charges ($26.61 API-equivalent).

What this does not establish, kept from the results:
- The original matrix was not completed. A and B were compared only on T1, where all three
  A/B/C runs are incomplete.
- There is one run per arm (no variance), on two small tasks, and no critical or larger work.
- T2-E met the time target (1.8× D to gate acceptance, target ≤2×) and **missed the token
  target** (3.1× D).
- T2-E's "accepted" holds only under the local Semgrep ruleset (t2e-summary.md).
- The T2 arms ran under different risk policies (C and D risk-v1, E risk-v2).

## 7. Test strategy

| AC | test |
|---|---|
| 1.1, 3.1 | forge-state.test.py schema cases; check-docs enum sync |
| 1.2, 1.5, 4.3, 4.4 | check-docs / grep contract tests on skill + command text |
| 1.3, 1.4 | forge-state.test.py: schedule fixtures (deps vs completes-after, Q open/answered, mismatched blocks) |
| 2.1–2.4 | forge-state.test.py: evidence fixtures in temp git repos; replay test (T5) |
| 2.5 | forge-state.test.py: report PASS + older trace FAIL; trace FAIL newer than report; score = last |
| 3.2 | forge-state.test.py: trigger/critical path/unknown fixtures |
| 3.3 | post-spec-guard.test.sh: lowering refused, raising/adding allowed |
| 4.1, 4.2 | context-pack.test.py: real WF-008 task + fixtures (missing AC, § refs, unknown touch) |
| 4.5 | run-report tests accept `effort` |
| 5.1 | benchmark report |
| 5.2 | `mise run check -- --quick`, Codex regeneration, CI on the branch when authorized |

## 8. Risks

- Evidence relaxation hides a real input → mitigated by unmatched = input, reasons per
  class, shadow + replay before enabling, policy version binding.
- Materiality misclassified → the four classes are fixed text; anything unclear is asked.
- Context pack omits a requirement → referenced items are copied in full, unresolved ids
  listed, full documents always retrievable.

## 9. Security

YES: changes the done gate and the spec guard (governance controls). One independent
design review (risk critical) on this plan; owasp review at the end as usual.

## 10. Design review (the one review, 2026-12-10)

Seven blocking findings (B1–B7) and one non-blocking (N1), all accepted and folded into
§2–§4 above where marked R-…; none changes an AC. Findings text: decisions.md.

## 11. Native profile (US-6, amendment 2026-12-10)

- **Definitions.** `config/workflows/native/{mvp,production}.json` (`"profile": "native"`), stages
  prepare → execute → review → verify → close, roles main-loop + `reviewer`. Validated as a
  second set: tiers ⊆ `catalogue.profiles.native.tiers`; new rule `profile-weakens` compares
  each native definition with the full definition of its tier and allows only the relaxations
  listed in `catalogue.profiles.native.substitutions` (eval, qe, security → review + checks;
  plan-approval → envelope; mutation → risk-adaptive). Compiled to `compiled/native/`.
- **Gate.** forge-state resolves `profile` (frontmatter > `.forge/manifest.json` > full) and,
  for native, applies the native GATE_CONDITIONS rows. `native-gate.py prepare|verify` is the
  deterministic executor: risk from footprint, then from the diff since `base`; scope; review
  record; mandatory checks from the compiled plan's blocking policy, run per stack from
  `config/verification-commands.yml`, evidence reused only when gate-produced and
  `evidence_applies` (new kinds `checks`, `review`). Outcome written to the run trace.
- **Trust.** The gate never accepts an agent's check claim; it accepts records it produced.
  In-repo records cannot be authenticated against a deliberately malicious agent with
  shell access; CI gates remain the merge-time anchor. Stated, not hidden.
- **Guards.** post-spec guard: profile only full→native refused (native→full allowed), `base`
  immutable, `footprint` may only narrow. stop-verify: native has no tasks.md, so no drift
  block; evidence invalidation covers spec edits.
