validation: complete — execution-ready plan: compiled/mvp.plan.json sha256:4bfb45f863c8cfb9a066409f3c0580f52a969e15a0453f59d1ae51b910b29a19

# mvp pipeline (workflow/0.1)

One human gate (the spec), mid-tier agents only: a product owner writes the spec, the main loop derives tasks with architecture notes, dev agents implement, QE verifies in light mode and a security review runs on a trigger match.

- Entry commands: `orchestrate`, `implement`
- Budget key: `tiers.mvp` (rigor-budgets.yml; advisory only)
- Excluded model tiers: `frontier`

## Stage graph

specify → ◆ spec-approval → tasks → implement → (security-review ∥ verify) → record → close

`◆` is a human gate; `∥` joins stages that run in parallel.

| Step | Kind | Role | Needs | When | Reads | Writes |
|---|---|---|---|---|---|---|
| specify | author | `product-owner` | none | always | none | `spec.md` |
| ◆ spec-approval | human-gate | main-loop asks user | `specify` | always |  | `spec.md` -> approved |
| tasks | author | `main-loop` | `spec-approval` | always | `spec.md` | `tasks.md` |
| implement | author | `frontend-dev`, `backend-dev`, `devops` | `tasks` | always | `spec.md`, `tasks.md` | `code`, `tests`, `tasks.md` |
| security-review | review | `owasp-reviewer` | `implement` | trigger-match | `code` | none |
| verify | check | `quality-engineer` | `implement` | always | `spec.md`, `tasks.md`, `code`, `tests` | `tests` |
| record | author | `main-loop` | `verify`, `security-review` | always | none | `run-trace` |
| close | close | `main-loop` | `record` | always | `spec.md`, `tasks.md` | `spec.md` |

## Human gates

- ◆ `spec-approval` after `specify`: `spec.md` becomes `approved`; asked by main-loop of the user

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
| sast | unmodelled | no | yes | production | assumes nothing |
| coverage | advisory | no | no | production |  |
| mutation | advisory | no | no | production |  |
| tests | unmodelled | no | no | none | assumes nothing |

## Verdicts

| Verdict | Enforcement | Produced by | Done condition | Evidence |
|---|---|---|---|---|
| qe | blocking | `verify` | verdicts.qe == PASS | revision of `implement` |
| security | ignored | `security-review` | verdicts.security == PASS | revision of `implement` |

## Retry policy

- Fix-round cap: 2 per feature, shared by `verify`, `security-review`
- Debugging attempt limit: 3
- Extension: granted by user, 1 round per grant, recorded in `fix_rounds.extensions[]`
- Escalation exits: `one-more-round`, `split`, `stop`

## Done gate

- Command: `done`; machine-checked by forge-state.py
- Graduates to `production` with `promote`

## Decisions

- K1: At mvp the dependency CVE audit blocks through an explicit quality-engineer rule and the stack gate. It is a workflow security check, not part of the global floor, and its policy cannot be relaxed here.
- K4: The security review runs in parallel with QE, after implementation and before any eval, and both verdicts name the same immutable revision. A fix round that changes the revision invalidates those verdicts: the verifications it invalidates are re-run on the new revision before the eval, and the verdict recorded is the one on the final revision (declared, not executed).
- K7: The mvp close does not read the security verdict, even a recorded fail; a fail is still routed as a defect in the fix loop. Stricter mvp enforcement is a WF-010 policy edit together with the done gate.
