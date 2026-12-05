---
spec: 20261205
status: approved
approved: 2026-12-05
approved_by: maintainer
---

# Plan: Workflow as Code (WF-006)

Baseline read at `758edf4` (spec with the plan-gate decisions: US-6, AC-3.4, revised K1 and K6,
validator distribution, Groma). Every `file:line` below was opened at that commit.

**Revision 2 (2026-12-05), after the maintainer's plan review.** This revision preserves every
existing security enforcement (K1), models check modes as blocking / advisory / unmodelled
(AC-3.4), drops the diagnostic eval (WF-011), adds the compiled execution plan (US-6), makes the
plugin's validator copy a generated artifact, and plans the Groma update through its tool.

## Architecture

### Shape

Four layers, kept apart on purpose:

| Layer | What it is | Where | Who reads it |
|---|---|---|---|
| **Orchestration** | per-tier workflow definitions (`workflow/0.1`) and the **compiled execution plans** (`workflow-plan/0.1`) derived from them | `wellforge-plugin/config/workflows/{spike,mvp,production}.json`, `…/compiled/<tier>.plan.json` | the plan: a future scheduler (WF-009). Nothing reads either at run time in WF-006 (AC-4.1, AC-6.6). |
| **Canonical policies** | machine sources that bound a definition: `catalogue.json` (check rules, retry limits, goal types, lifecycle exits) and the existing configs (`spec-frontmatter.schema.json`, `rigor-budgets.yml`, `security-triggers.yml`, `model-routing.yml`, `model-tiers.yml`), `forge-state.py` `GATE_CONDITIONS`, agent frontmatter (`tools`/`disallowedTools` only) | `wellforge-plugin/config/…`, `scripts/forge-state.py`, `agents/*.md` frontmatter | `workflow.py` at validate/compile time |
| **Canonical skills (prose)** | commands, agents, skills: still the executable instructions. Three blocks are **generated** from data; the rest is **pinned** by repository tests | `commands/`, `agents/` bodies, `skills/` | the model, as today |
| **Consistency safeguards** | tests that compare data with prose and with real behaviour (CI workflows, hooks, `done_gate()`) | `scripts/tests/workflow-compat.test.py`, `scripts/tests/workflow-prose.test.py`, mode-evidence fixture | CI and `check-all.sh` only, never the plan or a control plane (AC-6.5) |

The plugin script `workflow.py` has four operations: `validate`, `render`, `compile` and `rules`.
`validate` checks a definition set against the schema (with the generated copy of the WF-005
subset validator) and runs **35 named plan rules**. The plan rules read only *data*: JSON, YAML,
agent frontmatter and `GATE_CONDITIONS`. They never read a Markdown body. `compile` turns a fully
validated definition into a canonical, hashed JSON plan. `render` produces the human Markdown
view: the goldens and the generated prose blocks. The repository-only script
`scripts/workflow-sync.py` regenerates every derived artifact, and its `check` mode is the CI
drift gate. The derived artifacts are the plugin's validator copy, the compiled plans, the
rendered goldens and the three prose blocks.

### Files

| Path | New / changed | What |
|---|---|---|
| `wellforge-plugin/config/workflows/workflow-0.1.schema.json` | new | definition + catalogue schema (closed) |
| `wellforge-plugin/config/workflows/plan-0.1.schema.json` | new | **compiled plan** schema, its own version `workflow-plan/0.1` (AC-6.1) |
| `wellforge-plugin/config/workflows/catalogue.json` | new | canonical policy: check catalogue, limits, lifecycle exits, goal types (K9), decision records |
| `wellforge-plugin/config/workflows/{spike,mvp,production}.json` | new | definitions |
| `wellforge-plugin/config/workflows/compiled/{spike,mvp,production}.plan.json` | new, **generated** | compiled plans: the committed artifact is its own golden |
| `wellforge-plugin/scripts/schema_subset.py` | new, **generated** | header + bytes of `adapters/runtime/wellforge_harness/schema.py` |
| `wellforge-plugin/scripts/workflow.py` | new | `validate`, `render`, `compile`, `rules`; importable API |
| `scripts/workflow-sync.py` | new, repo-only | `sync` / `check` for every derived artifact |
| `wellforge-plugin/scripts/tests/workflow.test.py` | new | plan rules, fixtures, render goldens, compile determinism/hash/refusal |
| `wellforge-plugin/scripts/tests/fixtures/workflows/{golden,invalid,valid}/` | new | Markdown goldens (3), invalid patch fixtures (one per rule), valid fixtures |
| `scripts/tests/fixtures/workflows/mode-evidence.json` | new | per (check, tier): the encoded mode's evidence (quote-checked) or the unmodelled gap id |
| `scripts/tests/workflow-compat.test.py` | new | AC-4.2, AC-3.4 behaviour checks, generated-artifact drift, shipping lists |
| `scripts/tests/workflow-prose.test.py` | new | K1–K7/K9 prose pins incl. K4/K6 regressions (mutated copies must fail) |
| `adapters/deterministic.py` | changed | ships `workflow.py`, `schema_subset.py`, `config/workflows/**` (subdirectories in `ship()`) |
| `wellforge-codex-plugin/` | regenerated | never by hand |
| `groma/` | updated **only through the groma tool** | see "Groma" |

`adapters/runtime/wellforge_harness/schema.py` is **not edited**. (Amended during T1: the shipped
header names the source by glob, because `harness-runtime.test.py` forbids the runtime package
name in any shipped plugin file; `workflow-sync.py` and its `check` output name the exact path.)
The provenance lives in the
generated copy's header.

Groma components touched (`groma/` read, not edited by hand): `skill-rigor-tiers`,
`skill-spec-driven`, `skill-quality-gates`, `skill-observability`, `wellforge-orchestrate`,
`wellforge-implement`, `wellforge-promote`, `wellforge-spike`, `wellforge-eval`,
`wellforge-done`, `agent-quality-engineer`, `forge-state`, `security-triggers-config`,
`spec-frontmatter-schema`, `model-routing-and-tiers`, `rigor-budgets`, `hook-post-spec-guard`,
`deterministic`, `codex-generate`, `smoke-test`, `check-all-script`, `self-ci-workflow`.

### The validator copy is a generated distribution artifact

There is one canonical source, `adapters/runtime/wellforge_harness/schema.py` (its ADR
`20261204-contract-schema-subset-validator` keeps owning the keyword set).
`scripts/workflow-sync.py sync` writes `wellforge-plugin/scripts/schema_subset.py` as:

```python
# GENERATED by scripts/workflow-sync.py from the stdlib runtime's schema.py (adapters/runtime/*/schema.py)
# source sha256: <hex of the source bytes> — do not edit; edit the source and run sync.
<the source bytes, unchanged>
```

This output is deterministic: no clock, and the header holds only the source hash. `check`
regenerates the copy in memory and fails on any difference, naming the file and printing
`run: python3 scripts/workflow-sync.py sync`. It runs in CI and in `check-all.sh`. Rejected
alternatives:

- **Import across trees.** This breaks every installed plugin: a marketplace install ships only
  `wellforge-plugin/`.
- **Move the canonical file into the plugin.** The stdlib runtime package would then import from
  a plugin directory, and `harness-runtime.test.py` pins that it does not.
- **A second implementation.** This is the WF-005 ADR's failure shape: a checker that skips a
  keyword it does not know reports "valid".
- **A bare `cp` + `cmp`.** It has no provenance in the artifact and no one command to fix drift.

The workflow schema needs **no new keyword**. It uses `type`, `enum`, `const`, `properties`,
`required`, `additionalProperties`, `items`, `minItems`, `minLength`, `pattern`, `minimum`,
`$ref`/`$defs`, `allOf`/`if`/`then`. It `$ref`s nothing outside itself and nothing from the
harness contract (AC-1.6).

### Data format: JSON

Definitions, the catalogue and plans are JSON, so shape checks run on the stdlib and there is no
YAML implicit typing. The YAML policy sources are read with `yaml.safe_load`. Without pyyaml,
those rules are **not checked**: exit 3, never a pass.

### Where every value comes from (AC-1.3 — reference, never restate)

| Value | Canonical source | How a definition refers to it | Plan rule |
|---|---|---|---|
| roles | `agents/*.md` stems (as `adapters/canonical.py` defines them) + `main-loop` (catalogue) | `stages[].roles[]`, `human_gates[].recorded_by` | `unknown-role` |
| role capabilities | agent frontmatter `tools` / `disallowedTools` (no `tools` key = inherits all) | never restated; stages declare abstract `capabilities` | `capability-beyond-agent`, `role-cannot-write` |
| tiers + order | `spec-frontmatter.schema.json` `$defs.rigor.enum` (spike < mvp < production) | `tier`, `graduation.to`, `checks[].blocking_from` | `unknown-tier`, `tier-set`, `rigor-lowering` |
| statuses | `spec-frontmatter.schema.json` `artifacts.<file>.properties.status` | `sets: {artifact, status}` | `unknown-artifact`, `unknown-status` |
| done-gate conditions | `forge-state.py` `GATE_CONDITIONS` (imported via `importlib`, not parsed) | `verifications[].done_condition`, `stages[].preconditions[].condition` | `unknown-gate-condition`, `policy-vs-done-gate` |
| budget | `rigor-budgets.yml` `tiers.<name>` | `"budget": "tiers.mvp"` | `unknown-budget-key` |
| model tiers | `model-routing.yml` `agents.<name>.tier` | `"excluded_model_tiers": ["frontier"]` | `unknown-model-tier`, `excluded-model-tier` |
| security dispatch | `security-triggers.yml` `always_at_tier` | `"dispatch_by": "config/security-triggers.yml"`; every-batch vs on-match is **resolved** at render/compile | schema `const` + compat |
| check tier rule | `catalogue.json` `checks[].blocking_from` | `policy.<check-id>` | `mode-below-rule`, `floor-missing` |
| fix-round cap max, attempt limit, rounds per grant | no machine source today (prose: rigor-tiers L219 "Maximum 2 fix rounds", observability L135 "`cap` = 2", systematic-debugging L184 "3 attempts failed", rigor-tiers L228-230 "grants **one** further round") | **becomes** `catalogue.json` `limits`; the prose is pinned against it (C) | `fix-round-cap`, `debug-attempt-limit` |
| commands | `commands/*.md` stems | `stages[].command`, `entry_commands`, … as **procedure labels** | not a plan rule; checked by C against `canonical.commands()` (it is a Markdown inventory, AC-6.5) |

The **restatement test** is plan rule `restated-value`. It scans the free text (`summary`, `note`,
`label`, `closes_on`, `decisions[].text`) and rejects:

- a currency amount (`$n`, `n.nn`, `n USD`), or a minute count equal to a `rigor-budgets.yml`
  ceiling;
- a model id from `model-tiers.yml`;
- a trigger glob or substring from `security-triggers.yml`;
- a `GATE_CONDITIONS` *why* text.

Structured fields cannot restate anything: the schema has no field that could hold a budget, a
model or a trigger.

### Harness independence (AC-1.6)

Stage privileges use abstract **capabilities**: `read`, `search`, `write`, `execute`, `web`.
`workflow.py` derives each role's capabilities from its frontmatter with one mapping table:

- `Read` → read
- `Grep`, `Glob` → search
- `Write`, `Edit`, `MultiEdit`, `NotebookEdit` → write
- `Bash` → execute
- `WebFetch`, `WebSearch` → web
- no `tools` key → all five
- `disallowedTools` removes the mapped tool. `designer` denies `Edit` but keeps `Write`, so it
  still has `write`.

The mapping table is code that reads the plugin's agent format. It is not part of the schema and
not part of the plan.

Rule `harness-specific` rejects any string that names a harness, provider or model. The list is
derived from `model-tiers.yml`: its tool keys, its provider keys and every model id. The rule also
rejects a constant set of runtime-API tokens (`AskUserQuestion`, `subagent_type`,
`CLAUDE_PLUGIN_ROOT`, `installed_plugins.json`), matched case-insensitively as whole words.

### The workflow/0.1 schema (outline — every object `additionalProperties: false`)

```text
definition (required: workflow, tier, summary, entry_commands, budget, stages, human_gates,
            verifications, policy, retry, done_gate, graduation, decisions)
  workflow            const "workflow/0.1"   (x-stability: "0.x — not stable")
  tier                string                            -> $defs.rigor
  summary             string minLength 1
  entry_commands      [string] minItems 1               (procedure labels)
  budget              string pattern ^tiers\.[a-z][a-z0-9_-]*$
  excluded_model_tiers [string]                         (optional)
  stages              [stage] minItems 1
  human_gates         [human_gate]
  verifications       [verification]
  policy              object, additionalProperties: enum [blocking, advisory, ignored, unmodelled]
  retry               retry
  done_gate           done_gate
  graduation          null | {to: string, command: string}
  decisions           [{id: pattern ^K[0-9]+$, text}]

stage (required: id, kind, roles, command, needs, when, reads, writes)
  id            pattern ^[a-z][a-z0-9-]*$
  kind          enum [author, check, review, evaluate, close]
  roles         [string] minItems 1
  command       string                                  (procedure label)
  needs         [string]                                -> stage or human-gate ids
  when          enum [always, ui-feature, existing-code, trigger-match, adr-candidates]
  reads, writes [artifact]  artifact = pattern ^(code|tests|adr|run-trace|[a-z][a-z0-9-]*\.(md|json))$
  capabilities  [enum read|search|write|execute|web]   (optional)
  reviews       [stage id]       required when kind is review|evaluate (allOf if/then)
  dispatch_by   const "config/security-triggers.yml"   required when when == trigger-match
  preconditions [{condition: string, for: enum [official]}]   (K6; a later schema version may add values)
                (Amended 2026-12-05 (round 5): each entry also takes the optional `except: "closing-task"`,
                 added in fix round 3; see the K6 amendment below)
  sets          {artifact, status}                      (optional)
  note          string                                  (optional)

human_gate (required: id, after, artifact, sets, recorded_by, asks)   asks const "user"
verification (required: id, kind, produced_by, outcomes)
  kind          enum [check, verdict]
  produced_by   stage id | "ci"
  outcomes      [enum pass|fail|blocked|absent] minItems 1
  done_condition string                                 (optional, verdicts)
  evidence      {revision: stage id, invalidated_by: [enum revision-change] minItems 1}
                required when kind == verdict
retry (required: fix_round_cap, scope, debug_attempt_limit)
  fix_round_cap integer minimum 0 · scope const "feature" · debug_attempt_limit integer minimum 1
  shared_by [stage id] · extension {granted_by const "user", rounds_per_grant integer minimum 1,
  recorded_in const "fix_rounds.extensions[]"} · escalation_exits [enum one-more-round|split|stop]
  allOf: if fix_round_cap minimum 1 then required [shared_by, extension, escalation_exits]
done_gate (required: command, machine_checked)  closes_on required when machine_checked is false

catalogue (required: catalogue, main_loop, limits, checks, lifecycle_exits, goal_types, decisions)
  catalogue const "workflow-catalogue/0.1" · main_loop const "main-loop"
  limits {fix_round_cap_max, rounds_per_extension_max, debug_attempt_limit_max}
  checks [{id, label, floor: boolean, security: boolean, blocking_from: tier | null, source}]
  lifecycle_exits [{status, command}] · goal_types [{id, extra_human_gates: [goal_gate]}]
```

**Outcome vs enforcement (AC-1.4, AC-3.4).** A verification records an outcome: `pass | fail |
blocked | absent`. The tier's `policy` maps the verification id to an enforcement mode:

| Mode | Allowed on | Meaning |
|---|---|---|
| `blocking` | check, verdict | check: a `fail` fails the producing stage (QE's verdict, or CI). verdict: the done gate needs `pass`; `absent`/`blocked` are not a pass |
| `advisory` | check, verdict | reported with its gap, never blocks |
| `ignored` | verdict | produced, not read by the done gate. A stage in `retry.shared_by` still routes its `fail` as defects |
| `unmodelled` | check | no source states the mode, the check is absent, or nothing exercises it. **Nothing may be assumed.** It is never a synonym for advisory, and every unmodelled entry is a WF-010 gap (see "Mode evidence") |

Plan rule `policy-kind` rejects `ignored` on a check and `unmodelled` on a verdict. K7 option A
is `"security": "ignored"` in `mvp.json`, with `security-review` kept in `retry.shared_by`.
WF-010 becomes a policy edit plus the matching `done_gate()` change. Rule
`policy-vs-done-gate` refuses the policy edit on its own.

**Evidence provenance (AC-1.5).** Every verdict carries `evidence: {revision, invalidated_by:
["revision-change"]}`:

- `revision-mismatch` requires verdicts produced by **parallel** stages (no path between them) to
  name the same revision. QE and the security review both name `implement`.
- `revision-anchor` requires the anchor stage to write `code`.
- Invalidation is declared, not executed. There is no engine (non-goal).
- Commands record the sha in an additive trace field, `revisions` (K4).

### Example stage and a definition excerpt (mvp)

```json
{
  "id": "security-review", "kind": "review", "roles": ["owasp-reviewer"], "command": "implement",
  "needs": ["implement"], "when": "trigger-match", "dispatch_by": "config/security-triggers.yml",
  "reviews": ["implement"], "reads": ["code"], "writes": [],
  "capabilities": ["read", "search", "execute"],
  "note": "Runs in parallel with verify, on the revision implement produced (K4)."
}
```

```json
"verifications": [
  {"id": "secret-scan", "kind": "check", "produced_by": "verify", "outcomes": ["pass", "fail"]},
  {"id": "cve-audit", "kind": "check", "produced_by": "verify", "outcomes": ["pass", "fail"]},
  {"id": "build", "kind": "check", "produced_by": "verify", "outcomes": ["pass", "fail"]},
  {"id": "qe", "kind": "verdict", "produced_by": "verify",
   "outcomes": ["pass", "fail", "blocked", "absent"], "done_condition": "verdicts.qe == PASS",
   "evidence": {"revision": "implement", "invalidated_by": ["revision-change"]}},
  {"id": "security", "kind": "verdict", "produced_by": "security-review",
   "outcomes": ["pass", "fail", "absent"], "done_condition": "verdicts.security == PASS",
   "evidence": {"revision": "implement", "invalidated_by": ["revision-change"]}}
],
"policy": {"secret-scan": "blocking", "cve-audit": "blocking", "build": "unmodelled",
           "qe": "blocking", "security": "ignored"},
"retry": {"fix_round_cap": 2, "scope": "feature", "debug_attempt_limit": 3,
          "shared_by": ["verify", "security-review"],
          "extension": {"granted_by": "user", "rounds_per_grant": 1,
                        "recorded_in": "fix_rounds.extensions[]"},
          "escalation_exits": ["one-more-round", "split", "stop"]},
"done_gate": {"command": "done", "machine_checked": true},
"graduation": {"to": "production", "command": "promote"}
```

### The three definitions (`◆` human gate, `∥` parallel)

| Tier | Stages in order — id (roles) | Human gates | Notes |
|---|---|---|---|
| spike | specify (main-loop; brief.md, sets `in-progress`) → implement (main-loop) → verify (main-loop, kind `check`) → record (main-loop; run-trace) → close (main-loop; `done`) | none | `machine_checked: false`, `closes_on: "brief.md ## Findings"`; no security-review stage (K3); cap 0, attempt limit 3; graduation → mvp |
| mvp | specify (product-owner) → ◆ spec-approval → tasks (main-loop; tasks.md with `## Architecture notes`, sets spec `in-progress`) → implement (frontend-dev, backend-dev, devops) → security-review (owasp-reviewer, trigger-match) ∥ verify (quality-engineer) → record → close | spec-approval | `excluded_model_tiers: [frontier]`; cap 2 shared by verify + security-review; `security: ignored` (K7); graduation → production |
| production | specify → ◆ spec-approval → scout (scout, existing-code) → plan (architect) → ◆ plan-approval → adr (adr-writer, adr-candidates) ∥ design (designer, ui-feature) → tasks (main-loop) → implement → security-review ∥ verify → evaluate (evaluator; needs both) → record → close | spec-approval, plan-approval | cap 2 shared by verify + security-review + evaluate (K5); evaluate `preconditions` = every task checked + >0 tasks, `for: official` (K6); graduation `null` |

### Check catalogue and the encoded modes (K1 revised, AC-3.4)

| check id | floor | security | blocking_from | spike | mvp | production |
|---|---|---|---|---|---|---|
| secret-scan | **yes** | yes | spike | blocking | blocking | blocking |
| cve-audit | no — **workflow security check** | yes | spike | blocking (local, main loop) | blocking (explicit QE rule + CI) | blocking |
| linear-history | no | no | spike | blocking | blocking | blocking |
| commit-lint | no | no | spike | blocking | blocking | blocking |
| lint | no | no | mvp | advisory | blocking | blocking |
| typecheck | no | no | mvp | advisory | blocking | blocking |
| build | no | no | null | advisory | **unmodelled** | to be classified in T6 |
| sast-high | no | yes | mvp | unmodelled | blocking | blocking |
| sast | no | yes | production | unmodelled | **unmodelled** | blocking |
| coverage | no | no | production | unmodelled | advisory | blocking |
| mutation | no | no | production | unmodelled | advisory | blocking |

- **The global floor stays the secret scan only.** `cve-audit` is a *workflow security check*:
  `security: true`, `floor: false`, `blocking_from: spike`. `mode-below-rule` therefore rejects
  any relaxation of it at any tier. That is the mechanical form of "no existing security
  enforcement is weakened". A relaxation needs a catalogue edit, which is a WF-010 decision.
  > **Amended 2026-12-05 (round 5):** a catalogue edit alone is no longer enough, and the
  > validator is no longer purely generic. Fix round 3 (T19) added a trusted invariant in
  > `workflow.py` (`security_invariant_problems`): `secret-scan` must exist, be `floor: true` and
  > block from spike (reported as `floor-missing`), and `cve-audit` must exist and block from
  > spike (reported as `mode-below-rule`), checked for every entry with those ids. Without it, a
  > coordinated edit of the catalogue and the definitions passed `mode-below-rule`, which only
  > compares a definition with the catalogue it was given (eval 1). The invariant is a minimum:
  > raising another check into the floor still validates. The 35 plan-rule ids are unchanged.
- **Absence from a blocking list is never advisory.** Build at mvp is named by no source, and
  `quality-node.yml` has no build step, so it is `unmodelled`. The same holds for SAST of all
  severities at mvp ("A tier *may* make … SAST-medium advisory" — rigor-tiers L368 — states a
  permission, not a mode). It also holds for checks a spike never runs. No smoke-test or
  test-pass check is modelled (K2). Both are recorded as gaps.
- **"To be classified in T6".** For build at production, rigor-tiers L399 says "everything
  blocks". It stays `blocking` only if the mode-evidence check finds a production CI step that
  exercises it; otherwise it becomes `unmodelled` with `blocking_from: null`. The rule decides,
  not this plan.

### Mode evidence — every encoded mode validated against behaviour (AC-3.4)

`scripts/tests/fixtures/workflows/mode-evidence.json` is repository test data, not shipped. It
holds one entry per (check, tier):

```json
{"check": "lint", "tier": "mvp", "mode": "blocking",
 "evidence": [
   {"kind": "ci-step", "source": ".github/workflows/quality-node.yml", "step": "Lint",
    "rigor_conditional": false},
   {"kind": "quote", "source": "wellforge-plugin/agents/quality-engineer.md",
    "quote": "SAST-high, lint, typecheck"}]}
{"check": "build", "tier": "mvp", "mode": "unmodelled", "gap": "WF010-G2",
 "why": "no source states it; quality-node.yml has no build step"}
```

`workflow-compat.test.py` checks each entry:

- **`ci-step`.** The YAML job has a step with that name; `continue-on-error` is absent for
  `blocking` and present for `advisory`; for `rigor_conditional` the step is gated on
  `inputs.rigor`, which is how coverage reaches advisory at mvp (`quality-node.yml` L184-187) and
  mutation does (`quality-mutation.yml` L13-17, L185).
- **`template`.** For the spike build and the tier-independent floor/history jobs, the quote must
  occur inside, or outside, the `{%- if rigor == 'spike' %}` branch of every preset's
  `quality.yml.jinja`, as stated.
- **`quote`.** For prompt-driven behaviour (QE rows, the spike main loop), the quote must occur in
  the file.
- **Agreement with the definitions.** Every (check, tier) pair the definitions encode has exactly
  one entry, and its `mode` equals the definition's policy. A `blocking`/`advisory` entry needs at
  least one evidence item that checks out.
- **Gaps recorded.** Every `unmodelled` entry carries a gap id, and each gap id appears in the
  WF-010 item of `docs/plans/PLAN.md`.

Initial gaps (ids are fixed by T6):

- G1 — spike: sast-high, sast, coverage and mutation are not run.
- G2 — build at mvp.
- G3 — SAST of all severities at mvp.
- G4 — no test-pass check.
- G5 — no smoke-test check (K2).
- G6 — spike→mvp promote has no security step (item 6 of the review).
- G7 — build at production, if T6 finds it is not exercised.

### Goal types (K9) — `catalogue.json` `goal_types`

- `feature`, `bugfix`: no extra gate.
- `refactor`: `mini-plan-approval` (orchestrate.md:304-305).
- `redesign`: `audit-approval` (orchestrate.md:325-329).
- `infra`: `plan-of-record-approval`, `when: "production-like infrastructure or external
  services"` (orchestrate.md:352-354).

All have `recorded_by: main-loop` and `asks: user`, and none is counted in a tier.

### Plan rules and exact messages (AC-2.5)

```
<file>: <rule> at <location>: <what is wrong> (expected <expected value>)
```

`<file>` is `spike.json`/`mvp.json`/`production.json`/`catalogue.json`; `<location>` is a JSON
path (`$.stages[1].needs`). Output is sorted by file, then rule order, then location.

| Rule | AC | Message after `<rule> at <location>: ` |
|---|---|---|
| `schema-version` | 2.1 | `unknown schema version '<v>' (expected 'workflow/0.1')` — checked first; nothing else runs on that file |
| `closed-schema` | 2.1 | `unknown key '<k>' (expected one of: <sorted keys allowed here>)` |
| `required-field` | 2.1 | `missing required key '<k>' (expected it present)` |
| `malformed-value` | 2.1 | `<schema_subset message without its path> (expected a value valid under workflow/0.1)` |
| `duplicate-id` | 2.2 | `id '<id>' is already used at <first location> (expected unique stage and gate ids)` |
| `missing-dependency` | 2.2 | `'<ref>' is not a stage or human gate in this definition (expected one of: <ids>)` |
| `cycle` | 2.2 | `stage dependencies form a cycle <a> -> <b> -> … -> <a> (expected an acyclic stage graph)`. Arrows read "needs"; the cycle starts at its earliest-declared member, whose `needs` is the location |
| `unknown-ref` | 1.3 | `'<ref>' is not a <stage\|verification> id (expected one of: <ids>)` |
| `unknown-role` | 1.3 | `'<r>' is not an agent in agents/ or 'main-loop' (expected one of: <names>)` |
| `unknown-tier` | 1.3 | `'<t>' is not a rigor tier (expected one of: spike, mvp, production — spec-frontmatter.schema.json $defs.rigor)` |
| `tier-set` | 1.3 | `definitions cover <tiers> (expected exactly the rigor tiers: spike, mvp, production)` |
| `unknown-artifact` | 1.3 | `'<a>' has no frontmatter in spec-frontmatter.schema.json (expected one of: <keys>)` |
| `unknown-status` | 1.3 | `'<s>' is not a status of <artifact> (expected one of: <enum>)` |
| `unknown-gate-condition` | 1.3 | `'<c>' is not a done-gate condition (expected one of: <GATE_CONDITIONS conditions>)` |
| `unknown-budget-key` | 1.3 | `'<k>' is not a key in rigor-budgets.yml (expected one of: <tiers.* keys>)` |
| `unknown-model-tier` | 1.3 | `'<m>' is not a model tier in model-routing.yml (expected one of: <tiers>)` |
| `unknown-check` | 1.3 | `'<id>' is a check verification with no catalogue entry (expected one of: <ids>)` |
| `restated-value` | 1.3 | `'<fragment>' restates <source> (expected a reference to <source>, not its value)` |
| `harness-specific` | 1.6 | `'<token>' names a harness, provider, model or runtime API (expected harness-neutral roles, stages, artifacts, gates and policies)` |
| `policy-missing` | 1.4 | `verification '<id>' has no policy (expected policy.<id>)` — every catalogue check and every verdict needs one |
| `policy-kind` | 1.4/3.4 | `'<mode>' is not a mode for a <check\|verdict> (expected one of: <modes>)` |
| `policy-vs-done-gate` | 1.4 | `policy '<p>' for '<id>' but forge-state.py applies '<condition>' at <applies-at> (expected '<blocking\|ignored>')` |
| `revision-mismatch` | 1.5 | `'<a>' and '<b>' run in parallel on different revisions '<ra>' and '<rb>' (expected one revision)` |
| `revision-anchor` | 1.5 | `evidence revision '<s>' is a stage that does not write code (expected a stage whose writes include 'code')` |
| `role-cannot-write` | 2.3 | `stage '<s>' writes [<artifacts>] but role '<r>' cannot write (capabilities: <caps>) (expected a role with the write capability)` |
| `capability-beyond-agent` | 2.3 | `stage '<s>' gives role '<r>' capability '<c>' that agents/<r>.md does not grant (expected a subset of: <caps>)` |
| `agent-passes-human-gate` | 2.3 | `human gate '<g>' is recorded by agent '<r>' (expected 'main-loop' — approval is the main loop asking the person)` — also the catalogue's goal-type gates |
| `self-review` | 2.3 | `<kind> stage '<s>' is run by '<r>', which authored reviewed stage '<t>' (expected a role not in: <author roles>)` |
| `excluded-model-tier` | 1.2 | `role '<r>' is routed '<tier>' in model-routing.yml and <tier-name> excludes it (expected a role not routed: <excluded>)` |
| `floor-missing` | 2.4 | `tier '<t>' has no blocking security-floor check '<id>' (expected verification '<id>' with policy 'blocking')` |
| `tier-drops` | 2.4 | `drops <stage\|human gate\|blocking check> '<id>' that <lower> has (expected every stage, gate and blocking check of <lower>)` — blocking checks only; advisory→unmodelled is not a drop (AC-2.4 names blocking checks) |
| `mode-below-rule` | 2.4 | `'<id>' is <advisory\|unmodelled> at <tier> but catalogue.json blocks it from <blocking_from> (expected 'blocking')` — floor checks are reported by `floor-missing` only |
| `fix-round-cap` | 2.4 | `<field> <n> is above the rule (expected at most <max> — catalogue.json limits.<key>)` |
| `debug-attempt-limit` | 2.4 | `debug_attempt_limit <n> is above the rule (expected at most <max> — catalogue.json limits.debug_attempt_limit_max)` |
| `rigor-lowering` | 2.4 | `graduation to '<t>' is not above '<tier>' (expected a higher tier — rigor is raise-only)` |

These are 35 rules. `RULES` in `workflow.py` is the one list; the test compares it with the
invalid-fixture directory. Command existence is **not** a plan rule. It is checked against
`canonical.commands()` by C, because the command inventory is Markdown files (AC-6.5).

Exit codes:

| Code | Meaning |
|---|---|
| `0` | valid, and every plan rule was checked |
| `1` | at least one rejection |
| `2` | usage error, unreadable file or `SchemaError` |
| `3` | **incomplete**: no rejection, but some rules were not checked because a source is absent (pyyaml, `agents/`, `model-routing.yml` …). The rule ids are printed, and the run is never reported as success |

A shipped adapter layer has no `agents/`, so `validate` exits 3 there.

### Rendering, compiling, goldens and generated blocks

**`render` does not produce an execution-ready plan.** It produces Markdown for people. Its first
line states readiness:

- complete validation: `validation: complete — execution-ready plan: compiled/<tier>.plan.json sha256:<hex>`
- exit-3 validation: `validation: INCOMPLETE (not checked: <rules>) — NOT execution-ready`
  (AC-6.4).

`render` refuses an *invalid* set (exit 1). Rendering is deterministic: no clock, Kahn order with
declaration order as the tie-break, parallel groups joined with `∥`. The Markdown goldens live in
`wellforge-plugin/scripts/tests/fixtures/workflows/golden/<tier>.md`.

**`compile`** is the execution-ready path. It is new (AC-6.1–6.6); its contract is under "API
contracts". The committed `config/workflows/compiled/<tier>.plan.json` is both the artifact and
its golden.

**`scripts/workflow-sync.py`** has two modes:

- `sync` writes, in order: the validator copy, then the compiled plans, then the Markdown goldens,
  then the three prose blocks.
- `check` regenerates everything in memory and exits 1 on any difference, with a 12-line diff and
  `run: python3 scripts/workflow-sync.py sync`. This follows the `harness-contract.py matrix`
  precedent.

| Block marker | File, where | Source |
|---|---|---|
| `tier-table` | `skills/rigor-tiers/SKILL.md`, new `### The pipeline per tier` after the intent table (L30-34). Rows Pipeline depth, Human gates, Spec ceremony, Quality gates, Eval (L40-42, L45-46) move out of the levers table; Models, Advisor, Effort cue, Self-critique, Test-first stay hand-written | `render_tier_table()`: Stages, Human gates (+ goal-type footnote), Artifacts, Blocking / Advisory / Unmodelled checks, Security review, Eval, Fix rounds, Done gate, Budget key |
| `check-table` | `skills/quality-gates/SKILL.md` L131-139, the "Tier behaviour" table, which gains an "Unmodelled" column | `render_check_table()` |
| `done-gate` | `commands/done.md` L125-135 | the `|`-lines of `forge-state.py --explain-gate` (today byte-identical — verified) |

```
<!-- wellforge-workflow:<block>:start - generated by `python3 scripts/workflow-sync.py sync`; do not edit by hand -->
<!-- wellforge-workflow:<block>:end -->
```

### Groma — updated through the tool, never by hand

`mise.toml` `[tasks.groma]` runs `npx -y groma.md@0.6.6`; AGENTS.md says to run
`agent-instructions` first and never edit Groma-owned files. T14 does this:

> **Amended 2026-12-05 (round 5):** the pin is now **groma.md 0.8.0**, not 0.6.6 (fix round 3,
> T14). 0.6.6 reads only `scanners.json`, while the committed map was curated with 0.8.0 (config
> file `groma/config.json`), so under 0.6.6 `scan` matched nothing. The move was made after a
> breaking-change review: `scanner add` became `plugin add`, and the map needed no migration.
> T14 was first reported blocked (the fallback below), then ran through the tool at 0.8.0; the
> outcome, including the relations 0.8.0 cannot store (a code relation to a draft component is
> refused, so seven links live in component overviews), is in `docs/plans/PLAN.md` Phase 54,
> "Groma — T14 outcome". The steps and component list below are the original plan.

1. `mise run groma -- agent-instructions` — read the guide it names for "change files for a
   Backlog task" and for curation.
2. `mise run groma -- scan` — picks up `workflow.py`, `schema_subset.py` and `workflow-sync.py`
   (the python scanner covers `**/*.py`; `config.json` excludes `/specs/` and `**/tests/`).
3. Curate through the tool's commands, per that guide:
   - **Components:**
     - `workflow-definitions` (config: definitions + catalogue)
     - `workflow-compiled-plans`
     - `workflow-validator` (`workflow.py`, in `plugin-runtime-scripts`)
     - `schema-subset-copy` (generated, sourced from `wellforge_harness`)
     - `workflow-sync` (in `plugin-drift-guards` or `repo-release-and-ci`, whichever the guide puts
       repo scripts in)
   - **Relationships:**
     - `workflow-validator` → `forge-state` (reads `GATE_CONDITIONS`), → `schema-subset-copy`,
       and reads `workflow-definitions`, `spec-frontmatter-schema`, `rigor-budgets`,
       `security-triggers-config` and `model-routing-and-tiers`
     - `workflow-sync` → `skill-rigor-tiers`, `skill-quality-gates`, `wellforge-done`
     - `deterministic` ships `workflow-validator`, `workflow-definitions` and
       `workflow-compiled-plans`
4. `mise run groma -- view --plain` to confirm, then commit `groma/` with the rest.

**If the tool cannot run here** (no network for `npx -y`, no node, or a scan error), `groma/` is
left untouched. The intended components and relationships above go into PLAN.md Phase 54 under
"Groma — pending, for the owner", with the exact error. T14 is then reported as blocked on the
environment, not done. The pre-existing problem (no `agent-scout` component; the
`agent-plugin-content-agents` group lists 10 agents) is recorded **separately** under its own
heading. It is not fixed by WF-006 unless the tool's own scan adds the component, and in that case
the plan says so.

## Data model

No database. Persistent changes:

- New files under `wellforge-plugin/config/workflows/` (above), including the compiled plans.
- **Run trace, additive** (`wellforge-run/v3`, schema id unchanged — the `fix_rounds` precedent,
  observability L133): `"revisions": {"qe": "<sha>", "security": "<sha>", "eval": "<sha>"}`.
  Each value is the `git rev-parse HEAD` the verdict was produced against, present only when that
  verdict was recorded. `forge-state.py` and `run-report.py` ignore it today. It is the runtime
  half of AC-1.5.
- No `.forge/` schema bump, no new spec-directory artifact, no project file to edit.

## API contracts

### `workflow.py` CLI

```
workflow.py validate [--plugin DIR] [--definitions DIR] [--json]
workflow.py render   (<tier> | --all) [--plugin DIR] [--definitions DIR]
workflow.py compile  (<tier> | --all) [--plugin DIR] [--definitions DIR] [--out DIR]
workflow.py rules
```

`validate --json`:

```json
{"schema": "workflow-validate/v1", "ok": false, "complete": true,
 "rejections": [{"file": "mvp.json", "rule": "cycle", "location": "$.stages[1].needs",
                 "message": "stage dependencies form a cycle tasks -> verify -> implement -> tasks",
                 "expected": "an acyclic stage graph"}],
 "not_checked": [{"rule": "unknown-role", "missing": "agents/"}]}
```

`compile`:

- Runs `validate` first. On exit 1 it prints the rejections and exits 1. On exit 3 it prints
  `refusing to compile: validation incomplete (not checked: <rules>) — an execution plan is
  never produced from a partial check` and exits 3.
- In both of those cases nothing is written, not even with `--out`.
- On success it writes `<tier>.plan.json` (pretty JSON, sorted keys, two-space indent, LF,
  trailing newline) to `--out` or stdout, and exits 0.
- It validates its own output against `plan-0.1.schema.json` before writing. A failure there is
  exit 2, a bug.

### Compiled execution plan — `workflow-plan/0.1` (AC-6.1–6.5)

```json
{
  "plan": "workflow-plan/0.1",
  "tier": "mvp",
  "definition": {"schema": "workflow/0.1", "path": "config/workflows/mvp.json", "sha256": "<c14n>"},
  "validation": {"complete": true, "rules": 35, "validator": "workflow.py"},
  "sources": [
    {"id": "catalogue", "path": "config/workflows/catalogue.json", "sha256": "<c14n>"},
    {"id": "frontmatter-schema", "path": "config/spec-frontmatter.schema.json", "sha256": "<c14n>"},
    {"id": "gate-conditions", "path": "scripts/forge-state.py", "symbol": "GATE_CONDITIONS", "sha256": "<c14n>"},
    {"id": "rigor-budgets", "path": "config/rigor-budgets.yml", "sha256": "<c14n>"},
    {"id": "security-triggers", "path": "config/security-triggers.yml", "sha256": "<c14n>"},
    {"id": "model-routing", "path": "config/model-routing.yml", "sha256": "<c14n>"},
    {"id": "agent:product-owner", "path": "agents/product-owner.md", "part": "frontmatter.tools", "sha256": "<c14n>"}
  ],
  "steps": [
    {"id": "specify", "type": "stage", "kind": "author", "after": [], "when": "always",
     "roles": [{"role": "product-owner", "model_tier": "mid", "capabilities": ["read", "search", "write"]}],
     "requires_capabilities": ["read", "write"], "reads": [], "writes": ["spec.md"],
     "sets": {"artifact": "spec.md", "status": "draft"}, "procedure": {"command": "spec"}},
    {"id": "spec-approval", "type": "human-gate", "after": ["specify"], "approver": "user",
     "recorded_by": "main-loop", "sets": {"artifact": "spec.md", "status": "approved"}},
    {"id": "security-review", "type": "stage", "kind": "review", "after": ["implement"],
     "when": "trigger-match",
     "dispatch": {"rule": "on-match", "always_at_tier": false, "source": "security-triggers"},
     "...": "…"}
  ],
  "dag": {"order": ["specify", "spec-approval", "tasks", "implement", "security-review", "verify", "record", "close"],
          "parallel_groups": [["security-review", "verify"]]},
  "gates": [
    {"id": "qe", "kind": "verdict", "produced_by": "verify", "outcomes": ["pass", "fail", "blocked", "absent"],
     "enforcement": "blocking", "effect": {"blocks": ["close"], "pass_only": true},
     "done_condition": {"condition": "verdicts.qe == PASS", "applies_at": "every tier", "source": "gate-conditions"},
     "evidence": {"revision_from": "implement", "same_revision_as": ["security"], "invalidated_by": ["revision-change"]}},
    {"id": "security", "kind": "verdict", "enforcement": "ignored", "effect": {"blocks": [], "fix_loop": true}, "...": "…"},
    {"id": "build", "kind": "check", "produced_by": "verify", "enforcement": "unmodelled", "effect": {"assume": "nothing"}}
  ],
  "done_gate": {"step": "close", "machine_checked": true,
                "conditions": [{"condition": "tasks.md exists", "applies_at": "every tier"}, "…"],
                "not_read": ["verdicts.security == PASS"]},
  "limits": {"fix_round_cap": 2, "scope": "feature", "shared_by": ["verify", "security-review"],
             "debug_attempt_limit": 3,
             "extension": {"granted_by": "user", "rounds_per_grant": 1, "recorded_in": "fix_rounds.extensions[]"},
             "escalation_exits": ["one-more-round", "split", "stop"]},
  "budget": {"key": "tiers.mvp", "source": "rigor-budgets", "advisory_only": true,
             "values": {"cost_per_feature_usd": "10.00", "cost_per_run_usd": "4.00", "wallclock_per_batch_minutes": 60}},
  "graduation": {"to": "production", "procedure": {"command": "promote"}},
  "plan_sha256": "<sha256 of the canonical form of everything above>"
}
```

How each AC-6 requirement is met:

- **References resolved or immutably identified (AC-6.2).** Every value the plan relies on is
  *resolved* into it: role capabilities and model tier, gate conditions with `applies_at`,
  `always_at_tier` as a dispatch rule, budget values, limits, statuses. Each source it was
  resolved from is listed with path + `sha256` of its **canonical content**: the parsed JSON/YAML
  re-serialised (sorted keys, compact separators, UTF-8), `GATE_CONDITIONS` as a JSON list, and
  an agent's frontmatter `tools`/`disallowedTools` only. A comment-only or whitespace edit to a
  source therefore does not change the plan, and a semantic edit always does.
- **Required abstract capabilities per step (AC-6.2).** `requires_capabilities` = the stage's
  declared `capabilities` ∪ `write` if it writes anything ∪ `read` if it reads anything. Each role
  also lists its granted capabilities. `requires ⊆ granted` is already a plan rule.
- **Gates and their enforcement (AC-6.2).** Enforcement is machine-readable: an enum plus an
  `effect` object (`blocks` steps, `fails_step`, `fix_loop`, `assume: nothing`). It is never a
  sentence.
- **Validated DAG.** `dag.order` is the Kahn order and `steps[].after` its edges.
- **Determinism and hash (AC-6.3).** Arrays have defined orders (steps in `dag.order`; sources by
  id; conditions in `GATE_CONDITIONS` order). The written file is the pretty form;
  `plan_sha256` = sha256 of
  `json.dumps(plan_without_hash, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()`.
- **No Markdown (AC-6.5).** `procedure.command` is an informative label: no hash, and no
  semantics depend on it. The plan names no `skills/` path and no command body. Agent files
  contribute their frontmatter only.
- **No execution (AC-6.6).** `compile` writes a file and nothing more. There is no dispatch, no
  state, no persistence of runs, and nothing reads the plan at run time.
- **Validation is complete (AC-6.4).** The plan schema has `validation.complete` `const: true`,
  so a plan built from a partial check cannot validate.

### Python API (tests and `scripts/workflow-sync.py`)

```python
Sources = load_sources(plugin_dir)          # data sources only; absent ones -> Sources.missing
Problem = namedtuple("Problem", "file rule location message expected")
validate_set(defs, catalogue, sources) -> tuple[list[Problem], list[str]]   # (rejections, not_checked)
compile_tier(tier, defs, catalogue, sources) -> dict                         # raises Incomplete / Invalid
canonical_bytes(obj) -> bytes; plan_hash(plan) -> str
render_tier(tier, defs, catalogue, sources, plan_hash=None) -> str
render_tier_table(...) -> str; render_check_table(...) -> str
RULES: tuple[tuple[str, str], ...]
```

### Fixture format

```json
{ "rule": "cycle", "target": "mvp",
  "patch": [{"op": "add", "path": "/stages[id=tasks]/needs/-", "value": "verify"}],
  "expect": ["mvp.json: cycle at $.stages[1].needs: stage dependencies form a cycle tasks -> verify -> implement -> tasks (expected an acyclic stage graph)"] }
```

- Ops are `add` (`-` appends), `replace` and `remove`. Paths use keys, indexes or `[id=<x>]`
  selectors.
- `remove` with path `""` drops the target definition (used by the `tier-set` fixture).
- `target` is a tier or `catalogue`.
- `expect` is the exact message list. The first entry is the fixture's own rule.
- Valid fixtures, all with `expect: []`:
  - `mvp-build-raised-to-blocking` — raising a check is a policy edit (AC-1.4)
  - `production-fix-round-cap-1`
  - `spike-without-notes`

## Prose corrections (K1–K7, K9) — exact sites

Line numbers are at `758edf4`. Changes are wording-only unless marked **behaviour**.

### K1 — the floor is the secret scan; the CVE audit is a workflow check (wording; **no enforcement removed**)

| Site | Change |
|---|---|
| `commands/orchestrate.md:359-360` | "The **security floor** (the secret scan over the full history — also the no-hardcoded-credentials check) blocks in EVERY tier — `mvp` may make coverage advisory but never waives the floor. The dependency CVE audit is a **workflow check**, not the floor: it blocks at `mvp` and `production` (QE and the stack's quality gate)." |
| `commands/implement.md:206-207` | Same, "blocks in BOTH tiers … and so does the CVE audit, as a workflow check". |
| `commands/spike.md:37-38` | "**The security floor still blocks** (rigor-tiers): the secret scan over the full history, also the no-hardcoded-credentials check. Fast never means 'leaks credentials.' This workflow **also blocks** on a local critical-CVE audit — a spike workflow check, not part of the floor (a spike has no CVE gate in CI)." |
| `commands/spike.md:80-81` | "THEN run the **security floor** (secret scan) and this workflow's **critical-CVE audit**: if either trips, STOP and fix — a spike cannot skip either." Behaviour unchanged. |
| `commands/spike.md:113` | "The security floor and this workflow's critical-CVE audit are non-negotiable; everything else is advisory." |
| `agents/quality-engineer.md:177-178` | "**Blocking rows** (`rigor-tiers`): SAST-high, lint, typecheck, the **dependency CVE audit** (a workflow check — an explicit mvp rule, not part of the floor), and the **security floor** (the secret scan, also the hardcoded-credentials check)." Behaviour unchanged. |
| mvp "only … block" lists: `skills/rigor-tiers/SKILL.md:292-293`, `commands/orchestrate.md:256-257`, `commands/implement.md:195-196`, `commands/promote.md:109-110` | Add "the dependency CVE audit (a workflow check)" — the explicit mvp rule the maintainer approved. |
| `skills/rigor-tiers/SKILL.md:365-366` | "`/wellforge:spike` checks critical advisories locally, and local is not a gate" → "`/wellforge:spike` runs a blocking local critical-CVE audit as a workflow check — it stops the spike, but it is not a CI gate." |
| `skills/quality-gates/SKILL.md:94-95` | Same correction. |
| `README.md:158-159`, `docs/FEATURES.md:135-136` | "(a secret scan over the full git history — also the no-hardcoded-credentials check)"; the CVE audit is named as a workflow check that blocks in every tier's workflow. |
| `README.md:162` | Spike row "build + secret-scan floor (advisory)" → "lint/typecheck/build advisory; secret-scan floor and local CVE audit block". |

### K2 — no smoke-test rule at mvp (wording)

`skills/rigor-tiers/SKILL.md:45` moves into the generated `tier-table`, which has no smoke tests
(gap G5). `skills/rigor-tiers/SKILL.md:396-399` (the three tier bullets) becomes one sentence
pointing at the generated Blocking/Advisory/Unmodelled rows, keeping "`production`: everything
blocks" where evidence supports it.

### K3 — spike dispatches no reviewer (wording)

| Site | Change |
|---|---|
| `config/security-triggers.yml:68-69` | "`mvp` reviews only on a pattern match — that is the tier difference, and it is the deliberate one. `spike` is never reviewed from here: `/wellforge:spike` spawns no subagents, and a spike feature run through `/wellforge:implement` is treated as `mvp` and reviewed on a match." |
| `commands/implement.md:167-168` | "`production` reviews every batch; `mvp` reviews on a match (a spike feature runs here as `mvp`) — that tier difference is deliberate." |

### K4 — security review ∥ QE, one immutable revision, before the eval (**behaviour**, small)

| Site | Change |
|---|---|
| `commands/orchestrate.md:154-155` | "**Security review and QE — in parallel, on one revision.** After integration, take the batch revision once: `REV=$(git rev-parse HEAD)`. Then run the trigger check …" |
| `commands/orchestrate.md:179-186` | On `dispatch: true`, spawn `wellforge:owasp-reviewer` over `scope[]` **and** `wellforge:quality-engineer` in the same message, both handed `REV` and told to verify that revision; neither waits on the other. Record `verdicts.security`/`verdicts.qe` with `revisions.security`/`revisions.qe` = `REV`. |
| `commands/orchestrate.md:195-201` | "**Eval — only on a QE PASS, and once the security review has returned** (its findings ≥ medium routed and fixed first)"; record `revisions.eval`. |
| `commands/orchestrate.md:255-277` | mvp steps 5 + 5b become one step **5. Security review ∥ QE (light) — one revision**. It takes `REV`, then runs the trigger check (5b's content, its history paragraph cut to one line). `dispatch: false` → one line. `dispatch: true` → reviewer and QE-light in the same message, both on `REV`. No security step after QE. |
| `commands/implement.md:140` | "After integration, **alongside** QE (Step 4): take `REV=$(git rev-parse HEAD)`, run the trigger check, and dispatch the reviewer in the same message as Step 4's QE, both on `REV`." |
| `commands/implement.md:170`, `:193-194`, `:228-234` | "`dispatch: false` → say so in one line; Step 4's QE runs alone." QE is "handed `REV`, in the same message as Step 3b's reviewer". The trace lists `revisions`. |
| `commands/promote.md:119-145` | → production reorders to: 1 plan · 2 re-sync · **3 QE (full) ∥ 3b security review** (the old 4b body; "before the close" → "in parallel with step 3's QE, on the same `REV`, at the TARGET tier") · **4 Eval, after QE PASS and the security review's return** · 5 Close (unchanged). |
| `commands/eval.md:54-58` | The trace records `revisions.eval`. |
| `skills/quality-gates/SKILL.md:61` | "after integration and before QE" → "after integration, in parallel with QE and before the eval, both on one revision". |
| `wellforge-plugin/README.md:129` | "— what implement/orchestrate call before QE" → "— what implement, orchestrate and promote call after integration, alongside QE". |
| `skills/observability/SKILL.md:42-75` + bullet after L139 | `"revisions"` in the example. A **`revisions`** bullet: additive; QE and the security review of one batch name the same sha; nothing invalidates a verdict automatically yet (follow-up). |

### K5 — eval remediation shares the per-feature cap (wording)

`commands/eval.md:47-50` gains: "Remediation rounds count against the feature's fix-round cap
(rigor-tiers, *Routing a QE FAIL*) — the same per-feature count QE and security findings use,
never a fresh one; past it, escalate with the three exits."

- `commands/orchestrate.md:199-201` and `commands/promote.md:123-124`: "same bounded 2-round loop"
  → "the same per-feature fix-round count".
- `commands/promote.md:205`: "one per-feature cap of 2, shared by QE, security and eval
  remediation".
- `skills/rigor-tiers/SKILL.md:219`: "Security findings and eval remediation spend the same
  count."
- `skills/observability/SKILL.md:133-134`: "the fix-loop count — QE, security and eval
  remediation rounds share it".

### K6 — the official eval needs every task checked (**behaviour**)

| Site | Change |
|---|---|
| `commands/eval.md:23-25` | "This command runs the **official evaluation** — the `eval-report.md` that `/wellforge:done` reads. `tasks.md` must exist, have at least one task, and have **every** task checked (the done gate's 'every task checked' and 'tasks.md has >0 tasks'). Otherwise STOP and point at `/wellforge:implement`. An early, diagnostic evaluation that the done gate never reads is not offered yet (WF-011)." |
| `commands/eval.md:16-19` | Unchanged ("the most recent one whose tasks are all checked" already agrees). |

There is **no** `--diagnostic` flag, no `eval-diagnostic.md` and no evaluator diagnostic mode.
The schema leaves room through `preconditions[].for: "official"`; a later version may add a
value.

> **Amended 2026-12-05 (round 5) — K6 is option A (maintainer decision after eval 1 FAIL 72.7;
> eval 2 PASS 84.5).** The text above, "have **every** task checked", deadlocked the standard
> flow: `/wellforge:tasks` always appends a closing task ("all gates green, spec status → done")
> that can only be ticked after the eval passes. The shipped rule: the official eval requires
> every **engineering** task checked, excluding the single canonical closing task, which
> `forge-state.py` identifies by structure and reports as `tasks.closing`, `closing_status`,
> `closing_reason`, `engineering_unchecked` and `official_eval_ready`. The production
> definition carries it as `except: "closing-task"` on the "every task checked" precondition.
> The done gate is unchanged: it needs every task, the closing one included.
>
> **The closing task's canonical format** (stated in `commands/tasks.md` and the spec-driven
> skill's tasks.md block, and pinned by a producer-consumer contract test): the title phrase
> `all gates green` … `→ done`, `refs: all ACs` exactly, `deps:` on the other tasks, and a
> `touch:` confined to the feature's own spec directory (`specs/<id>-<slug>/*`). Any other shape,
> or zero or several carriers, is `none`, `malformed` or `duplicate`, exempts nothing, and
> `closing_reason` names the offending field or path and the canonical format. Fail-closed is
> deliberate: `specs/20261202-guard-degraded-mode` T8 touches `.forge/runs/*` and stays
> `malformed`. The eval 1 / eval 2 history is preserved in `decisions.md` and the two eval reports.

### K7 — mvp ignores the security verdict at close (wording; option A)

| Site | Change |
|---|---|
| `commands/done.md:155-156` | "**`mvp`** applies the 'every tier' rows only — no security verdict, no eval. A security review that ran at mvp still routes its findings ≥ medium as defects in the fix loop, but this gate does **not** read `verdicts.security`: a recorded FAIL does not block an mvp close (WF-006 K7, option A). Stricter mvp enforcement is WF-010: a policy edit in the mvp workflow definition together with `done_gate()`." |
| `skills/rigor-tiers/SKILL.md:386-388` | After "`mvp` has neither": "— a recorded security FAIL at mvp is fixed in the loop but does not block the close (K7; WF-010 tracks a stricter policy)". |
| `skills/spec-driven/SKILL.md:115` | "(no eval, no security verdict)" → "(no eval; the security verdict is not read at mvp, even a FAIL — WF-006 K7)". |

### K8 — closed by AC-3.3

`commands/done.md:125-135` gets the `done-gate` markers. In the `:137-144` blockquote, the last
sentence becomes: "If you change a condition, change it in `done_gate()` and run
`python3 scripts/workflow-sync.py sync` in the wellforge repository; CI fails on a stale table."

### K9 — goal-type gates are data (wording)

`commands/orchestrate.md:23-25` gains: "Their extra human gates — refactor +1 (the mini-plan),
redesign +1 (the audit), infra +1 only for production-like infrastructure or external services;
bugfix none — are recorded per goal type in `config/workflows/catalogue.json` and are not
counted in a tier's gate count."

### PLUGIN-MIGRATIONS.md (AC-5.2) — K4 and K6 only

```markdown
## 2.79.0 — workflow as code: security review beside QE, official eval after the last task

**Behaviour change, no project file to edit.** The tier pipelines are now data
(`config/workflows/`, `workflow/0.1`, not stable) with a compiled plan per tier. Two
behaviours change (WF-006, specs/20261205-workflow-as-code):
- **Security review order (K4).** `/wellforge:promote … --to production` ran the security review
  after the eval; implement and orchestrate's mvp pipeline ran it before or after QE. Every
  command now dispatches it in parallel with QE, both on one recorded revision (`revisions` in
  the run trace), before the eval. Why: one rule, and verdicts that name the code they judged.
  To keep the old order: run the steps by hand — `/wellforge:eval` first, then
  `/wellforge:implement`'s Step 3b; the done gate reads the same verdicts either way.
- **`/wellforge:eval` precondition (K6).** The official eval — the report `/wellforge:done`
  reads — now refuses unless every task is checked; it used to accept "all or nearly all".
  Why: the done gate needs all of them, so an earlier report could never close the feature.
  To keep the old behaviour: stay on plugin 2.78.x. An early diagnostic eval that no gate reads
  is planned as WF-011.
```

> **Amended 2026-12-05 (round 5):** the entry above is the plan-time text and its K6 reason is
> wrong (ticking a box under `specs/` does not stale an eval: `last_code_change()` ignores
> `specs/` and `.forge/`). The shipped 2.79.0 entry says "every engineering task", names the
> single canonical closing task and the done gate's unchanged rule, gives the corrected reason
> (an official report must not be written while engineering work is open), and tells a user
> whose existing closing task does not match how to bring it to the canonical format. See
> `PLUGIN-MIGRATIONS.md`.

The version is the next plugin minor. The release step re-heads the entry if it ships under
another number, as happened with 2.78.1.

## Adapter regeneration and wiring

- **`adapters/deterministic.py`.**
  - `SCRIPTS += ("workflow.py", "schema_subset.py")`.
  - `CONFIGS +=` the schema files, the catalogue, the three definitions and
    `workflows/compiled/<tier>.plan.json`.
  - `ship()` creates `os.path.dirname(dst)` before copying.
  - The generated README gains one sentence: "`workflow.py` loads `schema_subset.py` and
    `forge-state.py` from here. Its `validate` exits 3 (incomplete) here, because `agents/` is not
    shipped, so it never compiles; the compiled plans under `config/workflows/compiled/` are the
    execution-ready artifacts."
  - `smoke-test.py` runs `--help` on each shipped script. `workflow.py` parses arguments before
    importing yaml, and `schema_subset.py` has no main, so it exits 0.
- **Codex package.** Regenerate with `uv run --with pyyaml python adapters/codex/generate.py
  --package wellforge-codex-plugin --marketplace .agents/plugins/marketplace.json` after each
  plugin edit and once more at the end. `codex-plugin.test.py` diffs it.
- **`.github/workflows/ci.yml`**, job `hook-fixtures`, beside the WF-005 lines (~L1369-1394):
  ```yaml
  # WF-006: the tier pipelines as data — plan rules (one invalid fixture each), goldens, and the
  # compiled plans' determinism, hash and refusal on invalid or incompletely validated input.
  - run: uv run --with pyyaml python wellforge-plugin/scripts/tests/workflow.test.py
  - run: uv run --with pyyaml python wellforge-plugin/scripts/workflow.py validate
  # WF-006: every derived artifact (validator copy, compiled plans, goldens, prose blocks) equals
  # its regeneration; the definitions agree with commands, hooks, forge-state and CI behaviour.
  - run: uv run --with pyyaml python scripts/workflow-sync.py check
  - run: uv run --with pyyaml python scripts/tests/workflow-compat.test.py
  # WF-006: the settled conflicts stay settled (K4 and K6 regression pins; mutated copies fail).
  - run: python3 scripts/tests/workflow-prose.test.py
  ```
- **`scripts/check-all.sh`.**
  - Required-name guards for the three suites, `wellforge-plugin/scripts/workflow.py` and
    `scripts/workflow-sync.py`.
  - In section 3b: `run "workflow definitions" pyrun wellforge-plugin/scripts/workflow.py validate`.
  - In 3c, mirrors: `run "workflow derived artifacts" pyrun scripts/workflow-sync.py check`. This
    covers the validator copy; there is no separate `cmp`.

## Docs (house rule: docs/, README, site)

| File | Change |
|---|---|
| `README.md` §Rigor tiers (L155-165) | K1 wording and the spike row; one paragraph: pipelines are data in `wellforge-plugin/config/workflows/` (`workflow/0.1`, not stable), validated, golden-pinned, compiled into hashed execution plans; the tier table is generated. |
| `site/index.html` §tiers (L658-684) | The `.floor` paragraph names the CVE audit as a workflow check and adds one sentence on workflow-as-code. The spike **Coverage** cell "Advisory" → "Not run" (CI runs no coverage at spike: the spike branch of `quality.yml.jinja` is build-only; gap G1). |
| `docs/FEATURES.md` (L123-137, L155, L220) | K1 wording; a "Workflow as code" paragraph (definitions, plan rules, goldens, compiled plan, outcome vs policy, unmodelled modes, provenance); K4 wording. |
| `wellforge-plugin/README.md` (L119-135) | Rows for `scripts/workflow.py`, `scripts/schema_subset.py` (generated), `config/workflows/` incl. `compiled/`. |
| `AGENTS.md` Commands | "**After editing a workflow definition, the catalogue, `GATE_CONDITIONS`, or `adapters/runtime/wellforge_harness/schema.py`:** `python3 scripts/workflow-sync.py sync`; `check` is the CI form." |
| `AGENTS.md` Gotchas | `wellforge-plugin/scripts/schema_subset.py` and `config/workflows/compiled/` are generated — never edit them by hand. |
| `AGENTS.md` Where the rules live | Row: "tier pipelines — `wellforge-plugin/config/workflows/` (`workflow/0.1`); the execution-ready form is `compiled/<tier>.plan.json` (`workflow-plan/0.1`)". |
| `AGENTS.md` Open work | WF-009 (scheduler consumes the compiled plans); WF-010 (stricter security enforcement, unmodelled modes G1–G7, the spike→mvp promote security gap, any relaxation of a workflow security check); WF-011 (diagnostic eval); evidence invalidation. |
| `docs/plans/PLAN.md` | New **Phase 54 — WF-006: workflow as code (added 2026-12-05)** above Phase 53: ☑ per task; ☐ WF-009, ☐ WF-010 (with the gap ids, read by C), ☐ WF-011, ☐ invalidation engine, ☐ full goal-type pipelines. Separately recorded findings: "rigor-tiers L14 says 7 agents; there are 11" and "Groma: no `agent-scout` component (pre-existing)", plus the Groma outcome of T14. |
| `wellforge-plugin/PLUGIN-MIGRATIONS.md` | The 2.79.0 entry (K4, K6). |

## Test strategy

Suites:

- **W** = `wellforge-plugin/scripts/tests/workflow.test.py`
- **C** = `scripts/tests/workflow-compat.test.py`
- **P** = `scripts/tests/workflow-prose.test.py`
- **F** = `wellforge-plugin/scripts/tests/forge-state.test.py` (one new case)
- **S** = `scripts/workflow-sync.py check`

All are deterministic, with no network and no paid evals.

| AC | Level | What proves it |
|---|---|---|
| AC-1.1 | unit (W) | The committed set validates (exit 0, complete). A shape test confirms each definition has stages with roles/needs/reads/writes, human gates, verifications with a policy each, retry with cap + attempt limit + extension (mvp, production), done_gate, `workflow/0.1` with `x-stability`. |
| AC-1.2 | unit (W) + goldens | `tier_semantics`: spike — all roles `main-loop`, 0 gates, no verdicts, secret-scan and cve-audit blocking; mvp — product-owner spec, `spec-approval` only, tasks by main-loop, the three dev roles, QE, trigger-match security, no plan/design/evaluate, no frontier role; production — all eleven agents, both gates, design `ui-feature`, evaluate, close via `done`, dispatch resolved to every-batch. |
| AC-1.3 | unit (W) | Invalid fixtures for `unknown-role`, `unknown-tier`, `unknown-status`, `unknown-artifact`, `unknown-gate-condition`, `unknown-budget-key`, `unknown-model-tier`, `unknown-check`, `restated-value`. `sources_are_read_live`: a temp plugin copy with an agent renamed fails `unknown-role`. |
| AC-1.4 | unit (W) + compat (C) | The schema has a separate `policy` and the outcome enum. Valid `mvp-build-raised-to-blocking`. Invalid `policy-missing`, `policy-kind`, `policy-vs-done-gate`. C: for every tier and verdict, `blocking` ⇔ `done_gate()` fails on a non-PASS, and `ignored` ⇔ it passes. |
| AC-1.5 | unit (W) | Schema `if/then` requires evidence on verdicts. Invalid `revision-mismatch`, `revision-anchor`. `k4_graph`: security-review and verify both need only `implement`, and evaluate needs both. The compiled plan's `same_revision_as` pairs qe↔security. |
| AC-1.6 | unit (W) + compat (C) | Invalid `harness-specific`. The schema and compiled plans contain none of the derived denylist tokens and no external `$ref`. `workflow.py` imports nothing from `adapters/` and reads nothing under `adapters/contract/`. |
| AC-2.1 | unit (W) | Invalid `schema-version`, `closed-schema` (message lists the allowed keys), `required-field`, `malformed-value`. |
| AC-2.2 | unit (W) | Invalid `cycle` (exact text), `missing-dependency`, `duplicate-id`, `unknown-ref`. |
| AC-2.3 | unit (W) | Invalid `role-cannot-write` (scout writes plan.md), `capability-beyond-agent` (scout given `execute`), `agent-passes-human-gate` (+ a catalogue goal-type gate), `self-review`, `excluded-model-tier`. `capability_derivation` pins the mapping per agent: scout read, search; owasp-reviewer read, search, execute; product-owner read, search, write; designer all five (`Edit` denied, `Write` kept); no `tools` key: all five. |
| AC-2.4 | unit (W) + compat (C) | Invalid `floor-missing`, `tier-drops`, `mode-below-rule` (mvp `cve-audit: advisory` — the K1 guard), `fix-round-cap`, `debug-attempt-limit`, `rigor-lowering`. C: raise-only agrees with `post-spec-guard.sh` — for each pair a<b in enum order, an edit b→a exits 2 and a→b exits 0. |
| AC-2.5 | unit (W) | Every invalid fixture's `expect` is exact. Every message matches the format regex and names a rule in `RULES`. |
| AC-3.1 | golden (W, S) | `render <tier>` == the Markdown golden. Rendering twice and from shuffled key order is byte-identical. A mutated `mvp.json` differs from its golden. S fails on a stale golden. |
| AC-3.2 | unit (W) | The invalid fixture stems equal the `RULES` ids (one per rule, enforced by the suite). Each fixture is rejected with its exact messages. Each valid fixture exits 0; a rejected valid fixture fails the suite. |
| AC-3.3 | drift (S) + compat (C) | S passes on the repo. On temp copies, a hand edit inside each block, a changed `GATE_CONDITIONS` row and a changed definition each make S fail, naming the block. The `done-gate` block equals `--explain-gate`'s table. |
| **AC-3.4** | unit (W) + compat (C) | W: `policy-kind`; `unmodelled` allowed on checks only; advisory→unmodelled across tiers is not a `tier-drops`; the rendered and compiled forms show `unmodelled` with `assume: nothing`, never "advisory". C: `mode-evidence.json` covers exactly the encoded (check, tier) pairs, and each mode equals the definition's. Every blocking/advisory entry has evidence that checks out (`ci-step` structural, `template` branch, `quote`). Every unmodelled entry has a gap id present in PLAN.md's WF-010 item. A mutated evidence file (lint@mvp claimed advisory; a gap id missing from PLAN.md) fails. |
| AC-4.1 | compat (C) + existing | No file under `commands/`, `agents/`, `hooks/` invokes `workflow.py` or reads `compiled/`. `forge-state.test.py`, the hook matrices, `security-triggers.test.py`, the three adapter smoke tests, `codex-plugin.test.py` and `adapter-agents.test.py` stay green. |
| AC-4.2 | compat (C) | Every procedure command ∈ `canonical.commands()`; every role ∈ `canonical.agents()` ∪ {main-loop}; the validator's agent list == `canonical.agents()`. `post-spec-guard.sh` per tier: spike refuses a new tasks.md; mvp refuses on spec `draft` and allows on `approved`; production refuses on plan `draft` with spec approved and allows on plan `approved`. That artifact is the one each tier's `tasks` stage reaches through its last human gate. `done_gate()` agrees with every verdict policy and with `machine_checked` (spike → `null`). Tier set == `$defs.rigor.enum`. Statuses set ∪ `lifecycle_exits` == `$defs.status.enum`. Gate counts == `**HUMAN GATE` in orchestrate `Pipeline: feature` (2) / `mvp` (1); spike.md says "No human approval gate"; rigor-tiers L14 "2 approval gates"; spec-driven L15-16 "two". Goal-type gates == one each in refactor/redesign/infra. `limits` == the prose. Each catalogue `source` exists. |
| AC-4.3 | CI + compat (C) | `codex-plugin.test.py` is green after regeneration. Smoke tests find `workflow.py`, `schema_subset.py`, `config/workflows/**` incl. compiled plans, and `--help` exits 0. C: the files are in `deterministic.SCRIPTS`/`CONFIGS`. |
| AC-5.1 | prose (P) + unit (W) | K1–K7 and K9 each appear in a `decisions[]`. P pins per decision, each failing on a mutated copy: **K1** — no "critical-CVE" inside a floor description in orchestrate/implement/spike/quality-engineer/README/FEATURES; spike.md still STOPs on the CVE audit; QE and the four mvp lists name the CVE audit as a workflow check. **K2** — the tier block has no "smoke". **K3** — security-triggers.yml's comment. **K5** — the eval.md shared cap. **K7** — done.md and rigor-tiers state that mvp does not read the security verdict, naming WF-010. **K9** — orchestrate names the catalogue goal types. |
| AC-5.2 | prose (P) | The top PLUGIN-MIGRATIONS entry names K4 and K6, each with reason and "To keep the old behaviour". No other K appears. No spike or CVE relaxation appears. |
| **AC-6.1** | unit (W) | Compiled plans carry `"plan": "workflow-plan/0.1"` and validate against `plan-0.1.schema.json`; the definition schema id differs; a plan with `"plan": "workflow/0.1"` is rejected by the plan schema. |
| **AC-6.2** | unit (W) | For each tier, `steps[].after` forms a DAG equal to the definition graph, and `dag.order` is a valid topological order. Every `sources[]` entry's sha256 equals a fresh canonical hash of its path/part. Every role carries resolved capabilities + model tier; every step's `requires_capabilities` ⊆ its roles' granted set. Gates carry `enforcement` + `effect`, done-gate conditions are resolved from `GATE_CONDITIONS`, and `limits` equal the definition. |
| **AC-6.3** | unit (W, S) | Compiling twice, and from shuffled input key order, is byte-identical. `plan_sha256` recomputes from the canonical form. A comment-only edit to `rigor-budgets.yml` and a re-indent of `mvp.json` leave the plan **unchanged**; a semantic edit (cap 2→1, a trigger added) changes the hash. S: the committed plans equal the compile. |
| **AC-6.4** | unit (W) | `compile` on each invalid fixture exits 1 and writes nothing. On a temp plugin without `agents/` (exit-3 validation) it exits 3 with the refusal message and writes nothing. `render` on the same incomplete set succeeds and its first line says `NOT execution-ready`. The plan schema's `validation.complete` is `const: true`. |
| **AC-6.5** | unit (W) + compat (C) | Compile succeeds on a temp plugin copy with `commands/` and `skills/` **removed** and agent bodies replaced by empty text after the frontmatter: the plan is byte-identical to the committed one. The plan contains no `skills/` path and no `.md` path outside `sources[].path` with `part: frontmatter.tools`. C: the prose-comparing checks live only in C and P (no import of them from `workflow.py`). |
| **AC-6.6** | unit (W) + compat (C) | AST check: `workflow.py` imports no `subprocess`, `threading`, `socket` or `multiprocessing`, and writes only under `--out`. C: nothing under `commands/`, `agents/`, `hooks/`, `skills/` or `scripts/` (except the sync script and tests) opens `compiled/`. |
| **K4 regression** | prose (P) + unit (W) | orchestrate feature: the step dispatching the reviewer also dispatches QE, says "in parallel" and `git rev-parse HEAD`, and precedes the eval step, which requires the security review to have returned. orchestrate mvp: no security step numbered after QE-light. implement: 3b says "alongside", not "before QE", and Step 4 names `REV`. promote → production: the security step precedes Eval and has "in parallel" + `REV`; no "after the eval". quality-gates has no "before QE"; observability documents `revisions`. Each of three mutated copies fails. W: `k4_graph`, `revision-mismatch`. |
| **K6 regression** | prose (P) + unit (W, F) | eval.md requires every task checked for the official eval, names WF-011, and contains no "nearly all", no `--diagnostic`, no `eval-diagnostic.md`. evaluator.md names no diagnostic mode and no `eval-diagnostic.md`. W: production `evaluate.preconditions` reference real gate conditions with `for: official`. F: an early `eval-report.md` PASS with unchecked tasks still fails the production gate on "tasks unchecked" (pins that the done gate reads the official report under the same precondition). Mutated eval.md copies ("all or nearly all"; a `--diagnostic` flag) fail. |

> **Amended 2026-12-05 (round 5):** the K6 regression set grew beyond the plan: the closing-task lifecycle, 11 malformed shapes, the hardened exemption (all `touch:` lines, un-backticked paths, anchored `refs:`, symlinks) and, in round 5, a producer-consumer contract test that runs the closing-task examples documented in `commands/tasks.md` and the spec-driven skill through `forge-state.py`, the real guard-degraded-mode T8 (malformed with an actionable reason) and its canonical rewrite (single).

| K7 pin (no change) | unit (F) | mvp, `verdicts.security: "FAIL"`, QE PASS, tasks checked → `passes: true`; production on the same inputs fails on security. |

The AC→test mapping is **total**: every AC from AC-1.1 to AC-6.6 has at least one row, and both
behaviour changes (K4, K6) have focused regression rows. No AC was unmappable.

## Risks

| Risk | Mitigation / early check |
|---|---|
| An encoded mode is wrong about real behaviour. | AC-3.4 evidence: every blocking/advisory mode needs checkable evidence (CI step structure, template branch, quote), or it must be `unmodelled` with a WF-010 gap. |
| Evidence quotes are brittle (a prose edit breaks C). | Quotes are short and decision-bearing, and the failure names the entry. CI-step evidence is structural, not textual. |
| Compiled-plan churn on unrelated edits. | Hashes are over canonical content (comments and whitespace ignored), agent files contribute only frontmatter tools, and commands are hash-free labels. S names the one command to run. |
| A future scheduler reads `procedure.command` as semantics. | Plan schema `description`: informative only. AC-6.5's test removes `commands/` and gets the same plan. |
| Shipped `validate` always exits 3 in adapter layers. | By design, never a false 0. The shipped README says so, and the compiled plans ship as the execution-ready form. |
| K4 parallel dispatch: QE commits tests after `REV`. | Both verdicts name `REV`, the code they verified. Re-review on a later revision is the declared-but-unenforced invalidation follow-up, the same as today. |
| Generated blocks lose numbers from rigor-tiers ("80%", "60%"). | `check-docs.py` requires them in quality-gates and gates README; rigor-tiers is a "may" site. Thresholds stay in the gate workflows (AC-1.3, non-goal). |
| The Groma tool cannot run offline (`npx -y`). | T14 fallback: `groma/` untouched, the intended changes and the exact error recorded in PLAN.md, the task reported blocked on the environment. |
| A version other than 2.79.0 ships. | The release step re-heads the migration entry. |
| Codex package stale after a late edit. | `codex-plugin.test.py`; T12 re-runs after T15. |

## Security

**Security-sensitive: YES** — process security, not a new attack surface. The feature redefines
four things:

- the **security floor**, and separates it from workflow security checks (K1);
- when the **security review** runs, and against which revision (K4);
- how the security verdict is **enforced** per tier (K7, as policy data);
- the encoding of `cve-audit`, a security check whose relaxation `mode-below-rule` now rejects.

A wording or data slip here silently weakens review coverage. No auth, PII, upload, payments or
outbound calls. The validator reads committed JSON and uses `yaml.safe_load`, and `ship()` copies
fixed names. The Groma step runs `npx -y` with a pinned version, from `mise.toml`.

Surfaces for the `owasp-reviewer` pass (mid tier), in parallel with QE:

- the K1 sites (orchestrate.md:359-360, implement.md:206-207, spike.md:37-38/80-81/113,
  quality-engineer.md:177-178, rigor-tiers:292-293/365-366, quality-gates:94-95, the mvp lists);
- the K4 dispatch prose;
- `security-triggers.yml:68-69` and `done.md:155-156`;
- the `cve-audit`/`secret-scan` catalogue entries and the `floor-missing`, `mode-below-rule` and
  `policy-vs-done-gate` rules;
- the compiled plans' `gates` for security, and `deterministic.ship()`.

> **Amended during T9 (2026-12-05):** command, agent and hook prose names "the mvp workflow
> definition" / "the workflow catalogue", never a `config/workflows/*.json` path, because the
> AC-6.5 compat guard forbids commands, agents and hooks from naming the definitions.

## ADR candidates

Written (2026-12-05), one per candidate below in order:

1. `docs/adr/20261205-workflow-definitions-as-data.md`
2. `docs/adr/20261205-compiled-execution-plan.md`
3. `docs/adr/20261205-generated-schema-subset-copy.md`
4. `docs/adr/20261205-verification-outcome-vs-policy.md`
5. `docs/adr/20261205-evidence-names-its-revision.md`
6. `docs/adr/20261205-check-catalogue-floor-vs-workflow-checks.md`
7. `docs/adr/20261205-official-eval-precondition.md`
8. `docs/adr/20261205-workflow-capability-vocabulary.md`

1. **Workflow pipelines are versioned JSON data with named plan rules**
   (`workflow-definitions-as-data`). Rejected: YAML definitions (pyyaml for structure; implicit
   typing), a Python DSL (logic, not data), extending `forge-state.py` (it reports state; it does
   not define process).
2. **A validated definition compiles into a separate, hashed execution plan; the plan, not the
   definition or the prose, is what a scheduler consumes** (`compiled-execution-plan`). Rejected:
   - the scheduler reading definitions directly — it would re-run validation and need every
     source at run time;
   - `render` Markdown as the contract — that is prose interpretation, the very thing AC-6.5
     forbids;
   - hashing whole source files — every comment edit would churn the plan;
   - compiling from partially validated input — a plan would claim checks that never ran.
3. **The plugin's validator copy is a generated artifact of one canonical source**
   (`generated-schema-subset-copy`). Rejected: cross-tree import, moving the canonical file, a
   second implementation, a bare `cp` + `cmp` (no provenance, no fix command).
4. **A verification records an outcome; the tier's policy decides enforcement, including
   `unmodelled`** (`verification-outcome-vs-policy`). Rejected:
   - a `mode` field on the gate — outcome and enforcement in one place;
   - a boolean `blocking` — it cannot state `ignored` (K7) or `unmodelled`;
   - treating absence from a blocking list as advisory — the AC-3.4 failure shape.
5. **Evidence names its revision; invalidation is declared, not executed**
   (`evidence-names-its-revision`). Rejected: clock-based staleness for every verdict, an
   invalidation engine now.
6. **A check's tier rule is `blocking_from` in one catalogue, and the floor is distinct from
   workflow security checks** (`check-catalogue-floor-vs-workflow-checks`). Rejected: modes with no
   rule (relaxation uncheckable), the CVE audit in the floor (contradicts `security-floor.yml`),
   rules hard-coded in the validator.
7. **The official eval's precondition is every task checked; diagnostic evals are a separate
   later artifact** (`official-eval-precondition`). Rejected: "all or nearly all" (an official
   report the done gate can never accept), a diagnostic flag inside `eval-report.md` (the done
   gate would have to learn it — deferred to WF-011).
   > **Amended 2026-12-05 (round 5):** as shipped (K6 option A), the precondition is every
   > **engineering** task checked, excluding the structurally identified canonical closing task;
   > "every task, closing included" joins the rejected options (it deadlocks the standard flow;
   > eval 1 FAIL). The ADR's amendment records the canonical closing-task format.
8. **Stage privileges use a harness-neutral capability vocabulary derived from agent frontmatter**
   (`workflow-capability-vocabulary`). Rejected: harness tool names in the schema (AC-1.6), no
   privilege data (AC-2.3 uncheckable).

## Order of work

| # | Task | Depends on | Touch |
|---|---|---|---|
| T1 | `scripts/workflow-sync.py` (validator target first) + generated `schema_subset.py` | — | `scripts/workflow-sync.py`, `wellforge-plugin/scripts/schema_subset.py` |
| T2 | Definition schema, catalogue, three definitions | T1 | `wellforge-plugin/config/workflows/{workflow-0.1.schema.json,catalogue.json,spike.json,mvp.json,production.json}` |
| T3 | `workflow.py` validate: loaders, 35 plan rules, `rules`, exit codes | T2 | `wellforge-plugin/scripts/workflow.py` |
| T4 | Invalid/valid fixtures + W (plan-rule half) | T3 | `wellforge-plugin/scripts/tests/workflow.test.py`, `…/fixtures/workflows/{invalid,valid}/*` |
| T5 | `compile` + plan schema + compiled plans + W (AC-6 half) | T3 | `workflow.py`, `config/workflows/plan-0.1.schema.json`, `config/workflows/compiled/*`, `workflow.test.py` |
| T6 | Mode evidence: `mode-evidence.json`, gap ids, classify build@production; C (AC-3.4 half); the Phase 54 stub in PLAN.md with the WF-010 gap ids | T2 | `scripts/tests/fixtures/workflows/mode-evidence.json`, `scripts/tests/workflow-compat.test.py`, `docs/plans/PLAN.md`, possibly `config/workflows/*.json` |
| T7 | `render` + Markdown goldens + three marker blocks; sync targets for plans/goldens/blocks | T5 | `workflow.py`, `…/fixtures/workflows/golden/*`, `scripts/workflow-sync.py`, `skills/rigor-tiers/SKILL.md`, `skills/quality-gates/SKILL.md`, `commands/done.md` |
| T8 | C complete (AC-4.2, AC-6.5/6.6 halves, shipping lists) | T6, T7 | `scripts/tests/workflow-compat.test.py` |
| T9 | Wording: K1 (no enforcement removed), K2, K3, K5, K7, K8, K9 + P pins | T7 | K1/K2/K3/K5/K7/K8/K9 sites, `scripts/tests/workflow-prose.test.py` |
| T10 | K4 behaviour + observability `revisions` + migration (K4) + P pins | T9 | K4 sites, `PLUGIN-MIGRATIONS.md`, `workflow-prose.test.py` |
| T11 | K6 behaviour (eval.md only) + F case + migration (K6) + P pins | T10 | `commands/eval.md`, `forge-state.test.py`, `PLUGIN-MIGRATIONS.md`, `workflow-prose.test.py` |
| T12 | `deterministic.py` shipping; regenerate the Codex package | T5, T10, T11 | `adapters/deterministic.py`, `wellforge-codex-plugin/**` |
| T13 | Wiring: ci.yml run lines, check-all.sh | T4, T8, T9 | `.github/workflows/ci.yml`, `scripts/check-all.sh` |
| T14 | Groma through the tool (or the recorded fallback) | T5, T7 | `groma/**` via `mise run groma`, or PLAN.md only |
| T15 | Docs house rule; PLAN.md Phase 54 (WF-009/010/011, gap ids, "7 agents", agent-scout, Groma outcome); final `workflow-sync.py sync`, Codex regeneration, `mise run check -- --quick` | T12, T13, T14 | `README.md`, `site/index.html`, `docs/FEATURES.md`, `wellforge-plugin/README.md`, `AGENTS.md`, `docs/plans/PLAN.md` |

Constraints on parallelism:

- T9, T10 and T11 share `workflow-prose.test.py`, and T10/T11 share `PLUGIN-MIGRATIONS.md`, so
  they run sequentially.
- T7 and T9 both edit rigor-tiers and quality-gates (T7 first).
- T6 may change a definition's policy (build@production), so T7's goldens follow it.
- The C test reads PLAN.md's WF-010 gap ids; T6 writes them into a Phase 54 stub, and T15
  completes that phase (both touch PLAN.md, so T15 follows T6).
