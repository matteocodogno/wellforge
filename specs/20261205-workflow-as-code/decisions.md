# Decisions — Workflow as Code (WF-006)

Choices the agents made that the spec, plan and tasks did not dictate. Disagree with one?
It is drift: amend the spec/plan and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-05
- reinterpretation: the generated copy's header names its source by glob (`adapters/runtime/*/schema.py`) — why: `harness-runtime.test.py` forbids the runtime package name in shipped plugin files; plan and ADR amended — where: `scripts/workflow-sync.py`
- default: `sync` prints `wrote`/`ok`; `check` prints `DRIFT` with a 12-line diff and the repair command (harness-contract precedent) — where: `scripts/workflow-sync.py`

## T2 · backend-dev · 2026-12-05
- assumption: production `build` is `unmodelled` for now (no quality-*.yml has a build step); T6 reclassifies by evidence (gap G7) — where: `production.json`
- assumption: every catalogue check is a verification with a policy in all three tiers; producers: `verify` (secret-scan, cve-audit, lint, typecheck, build) and `ci` (linear-history, commit-lint, sast-high, sast, coverage, mutation) — where: definitions
- default: production `security-review` uses `when: trigger-match` with `dispatch_by`; "every batch" resolved at compile time from `always_at_tier` — where: `production.json`
- scope: production has an `eval` verdict with `evidence.revision: implement`; `evaluate` has K6 preconditions `for: official` — where: `production.json`
- default: stage `command` values are informative labels (scout/adr/design use plan/design; record uses implement) — where: definitions
- default: K decisions spread so each appears at least once (catalogue K1/K2/K9; spike K1/K3; mvp K1/K4/K7; production K4/K5/K6) — where: definitions, catalogue
- default: catalogue `source` values are repository-relative paths (checked by T8) — where: `catalogue.json`
- assumption: mvp sets spec.md `draft` at `specify` and `in-progress` at `tasks` — where: `mvp.json`

## T3 · backend-dev · 2026-12-05
- reinterpretation: model ids, tool/provider keys and runtime-API tokens are reported only by `harness-specific`; `restated-value` covers currency, budget-equal minute counts, trigger globs/words, GATE_CONDITIONS why-text — why: avoid double-reporting — where: `workflow.py`
- assumption: trigger `path_contains` words count as restated only when quoted or three or more together — where: `workflow.py`
- default: plan rules skip a file with a required-field/malformed-value problem or another version; a lone closed-schema problem does not stop them — where: `workflow.py`
- default: `tier-set`/`tier-drops` report on `definitions` at `$`; `tier-drops` compares adjacent tiers present and counts blocking verdicts too — where: `workflow.py`
- default: `agent-passes-human-gate` fires for any gate recorder other than `main-loop` and for a stage setting `approved`; covers catalogue goal-type gates — where: `workflow.py`
- default: `duplicate-id` covers verification and catalogue check ids; `policy-missing` fires for a catalogue check that is not a verification; `floor-missing` is never "not checked"; `unknown-artifact`/`unknown-status` check `sets.artifact` and the human-gate artifact — where: `workflow.py`
- default: `rules` prints id/AC/description; `validate --json` follows `workflow-validate/v1`, `ok` true only on exit 0 — where: `workflow.py`
- follow-up: `workflow.py` calls `S._type_name`, a private helper of the generated validator copy
