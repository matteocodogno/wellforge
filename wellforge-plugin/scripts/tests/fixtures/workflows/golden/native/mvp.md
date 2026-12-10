validation: complete — execution-ready plan: compiled/native/mvp.plan.json sha256:6243098be406e6a8ea3c0f7aec684950078768f39fb501331ae67f5637d99ae7

# native mvp pipeline (workflow/0.1)

Native execution: the coding agent works on its own between a machine-readable preparation and a deterministic verification; one independent review; the gate decides the outcome. MVP guarantees without the full pipeline's stages.

- Entry commands: `orchestrate`
- Budget key: `tiers.mvp` (rigor-budgets.yml; advisory only)
- Excluded model tiers: `frontier`

## Stage graph

prepare → ◆ spec-approval → execute → review → verify → close

`◆` is a human gate; `∥` joins stages that run in parallel.

| Step | Kind | Role | Needs | When | Reads | Writes |
|---|---|---|---|---|---|---|
| prepare | author | `main-loop` | none | always | none | `spec.md` |
| ◆ spec-approval | human-gate | main-loop asks user | `prepare` | always |  | `spec.md` -> approved |
| execute | author | `main-loop` | `spec-approval` | always | `spec.md` | `code`, `tests` |
| review | review | `reviewer` | `execute` | always | `spec.md`, `code`, `tests` | none |
| verify | check | `main-loop` | `review` | always | `spec.md`, `code`, `tests` | `run-trace` |
| close | close | `main-loop` | `verify` | always | `spec.md` | `spec.md` |

## Human gates

- ◆ `spec-approval` after `prepare`: `spec.md` becomes `approved`; asked by main-loop of the user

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
| tests | blocking | no | no | none |  |

## Verdicts

| Verdict | Enforcement | Produced by | Done condition | Evidence |
|---|---|---|---|---|
| review | blocking | `review` | verdicts.review == PASS | revision of `execute` |

## Retry policy

- Fix-round cap: 2 per feature, shared by `review`, `verify`
- Debugging attempt limit: 3
- Extension: granted by user, 1 round per grant, recorded in `fix_rounds.extensions[]`
- Escalation exits: `one-more-round`, `split`, `stop`

## Done gate

- Command: `done`; machine-checked by forge-state.py
- Graduates to `production` with `promote`

## Decisions

- K10: The native profile keeps every check the default profile blocks on at this tier, except the relaxations catalogue.json lists as authorized; the gate executes the checks instead of trusting a report of them.
