validation: complete — execution-ready plan: compiled/production.plan.json sha256:d0a17d209bb8c9dfb26b2d5348b90c202df3dc1138954c3d52cecac0eb3eeef9

# production pipeline (workflow/0.1)

The full team and two human gates (spec and plan): scout, architect, design for UI features, dev agents, QE and a security review on every batch in parallel, then an official eval, then the machine-checked done gate.

- Entry commands: `orchestrate`, `implement`
- Budget key: `tiers.production` (rigor-budgets.yml; advisory only)

## Stage graph

specify → ◆ spec-approval → scout → plan → ◆ plan-approval → (adr ∥ design) → tasks → implement → (security-review ∥ verify) → evaluate → record → close

`◆` is a human gate; `∥` joins stages that run in parallel.

| Step | Kind | Role | Needs | When | Reads | Writes |
|---|---|---|---|---|---|---|
| specify | author | `product-owner` | none | always | none | `spec.md` |
| ◆ spec-approval | human-gate | main-loop asks user | `specify` | always |  | `spec.md` -> approved |
| scout | author | `scout` | `spec-approval` | existing-code | `spec.md`, `code` | none |
| plan | author | `architect` | `spec-approval`, `scout` | always | `spec.md` | `plan.md` |
| ◆ plan-approval | human-gate | main-loop asks user | `plan` | always |  | `plan.md` -> approved |
| adr | author | `adr-writer` | `plan-approval` | adr-candidates | `plan.md` | `adr` |
| design | author | `designer` | `plan-approval` | ui-feature | `spec.md`, `plan.md` | `design.md` |
| tasks | author | `main-loop` | `plan-approval`, `adr`, `design` | always | `spec.md`, `plan.md`, `design.md` | `tasks.md` |
| implement | author | `frontend-dev`, `backend-dev`, `devops` | `tasks` | always | `spec.md`, `plan.md`, `tasks.md` | `code`, `tests`, `tasks.md` |
| security-review | review | `owasp-reviewer` | `implement` | trigger-match | `code` | none |
| verify | check | `quality-engineer` | `implement` | always | `spec.md`, `plan.md`, `tasks.md`, `code`, `tests` | `tests` |
| evaluate | evaluate | `evaluator` | `verify`, `security-review` | always | `spec.md`, `plan.md`, `tasks.md`, `code`, `tests` | `eval-report.md` |
| record | author | `main-loop` | `evaluate` | always | none | `run-trace` |
| close | close | `main-loop` | `record` | always | `spec.md`, `tasks.md`, `eval-report.md` | `spec.md` |

## Human gates

- ◆ `spec-approval` after `specify`: `spec.md` becomes `approved`; asked by main-loop of the user
- ◆ `plan-approval` after `plan`: `plan.md` becomes `approved`; asked by main-loop of the user

## Checks

| Check | Mode | Floor | Security | Blocking from | Note |
|---|---|---|---|---|---|
| secret-scan | blocking | yes | yes | spike |  |
| cve-audit | blocking | no | yes | spike |  |
| linear-history | blocking | no | no | spike |  |
| commit-lint | blocking | no | no | spike |  |
| lint | blocking | no | no | mvp |  |
| typecheck | blocking | no | no | mvp |  |
| build | unmodelled | no | no | none | assumes nothing |
| sast-high | blocking | no | yes | mvp |  |
| sast | blocking | no | yes | production |  |
| coverage | blocking | no | no | production |  |
| mutation | blocking | no | no | production |  |
| tests | unmodelled | no | no | none | assumes nothing |

## Verdicts

| Verdict | Enforcement | Produced by | Done condition | Evidence |
|---|---|---|---|---|
| qe | blocking | `verify` | verdicts.qe == PASS | revision of `implement` |
| security | blocking | `security-review` | verdicts.security == PASS | revision of `implement` |
| eval | blocking | `evaluate` | eval-report.md verdict PASS | revision of `implement` |

## Retry policy

- Fix-round cap: 2 per feature, shared by `verify`, `security-review`, `evaluate`
- Debugging attempt limit: 3
- Extension: granted by user, 1 round per grant, recorded in `fix_rounds.extensions[]`
- Escalation exits: `one-more-round`, `split`, `stop`

## Done gate

- Command: `done`; machine-checked by forge-state.py

## Decisions

- K4: The security review runs in parallel with QE, after implementation and before the eval, and both verdicts name the same immutable revision. A fix round that changes the revision invalidates those verdicts: the verifications it invalidates are re-run on the new revision before the eval, and the verdict recorded is the one on the final revision (declared, not executed).
- K5: Eval remediation rounds spend the same per-feature fix-round count as QE and security findings, never a fresh one.
- K6: The official eval, the one the done gate reads, requires every engineering task checked, excluding the single canonical closing task that moves the feature to done, and at least one task. The closing task is identified structurally (forge-state.py), never by position alone; a missing, duplicate or ambiguous closing task exempts nothing. The done gate still requires every task, the closing task included. A diagnostic evaluation the done gate never reads is not modelled (WF-011).
