validation: complete — execution-ready plan: compiled/spike.plan.json sha256:eea7048b4aef0676c28556bb048c47bae851fbe8306f416deb49aeab749415f7

# spike pipeline (workflow/0.1)

The fastest path: the main loop alone builds from a one-paragraph brief, with no agents and no human gate. Checks other than the security floor and the local CVE audit report without stopping the run.

- Entry commands: `spike`
- Budget key: `tiers.spike` (rigor-budgets.yml; advisory only)

## Stage graph

specify → implement → verify → record → close

`◆` is a human gate; `∥` joins stages that run in parallel.

| Step | Kind | Role | Needs | When | Reads | Writes |
|---|---|---|---|---|---|---|
| specify | author | `main-loop` | none | always | none | `brief.md` |
| implement | author | `main-loop` | `specify` | always | `brief.md` | `code`, `tests` |
| verify | check | `main-loop` | `implement` | always | `code`, `tests` | none |
| record | author | `main-loop` | `verify` | always | none | `run-trace` |
| close | close | `main-loop` | `record` | always | `brief.md` | `brief.md` |

## Human gates

None: the human reviews the result.

## Checks

| Check | Mode | Floor | Security | Blocking from | Note |
|---|---|---|---|---|---|
| secret-scan | blocking | yes | yes | spike |  |
| cve-audit | blocking | no | yes | spike |  |
| linear-history | blocking | no | no | spike |  |
| commit-lint | blocking | no | no | spike |  |
| lint | advisory | no | no | mvp |  |
| typecheck | advisory | no | no | mvp |  |
| build | advisory | no | no | none |  |
| sast-high | unmodelled | no | yes | mvp | assumes nothing |
| sast | unmodelled | no | yes | production | assumes nothing |
| coverage | unmodelled | no | no | production | assumes nothing |
| mutation | unmodelled | no | no | production | assumes nothing |
| tests | unmodelled | no | no | none | assumes nothing |

## Verdicts

None.

## Retry policy

- Fix-round cap: 0 per feature
- Debugging attempt limit: 3

## Done gate

- Command: `done`; not machine-checked; closes on brief.md ## Findings
- Graduates to `mvp` with `promote`

## Decisions

- K1: A spike keeps its blocking local critical-CVE audit next to the secret scan: the audit is a spike workflow check, not part of the global floor, and no enforcement is removed.
- K3: The spike dispatches no security reviewer: it spawns no agents. A spike feature run through implement is treated as mvp and reviewed on a trigger match.
