# Security report: WF-024 factory performance

**Final verdict: PASS WITH NOTES** (recorded as `verdicts.security: "PASS"`) on revision
`76506ef7cf18cbd7eef2f68281707796f6e59d42`, by `wellforge:owasp-reviewer`, 2026-12-10.

## Rounds

| Revision | Verdict | Findings |
|---|---|---|
| e55c3cb | REVIEW REQUIRED | 1 high, 5 medium, 7 low |
| a3cafff (round 1) | REVIEW REQUIRED | high partly open (N1), N2 medium |
| 3600e3d (round 2) | REVIEW REQUIRED | N1 closed; N2 open (dot-paths never matched) |
| 76506ef (round 3, operator-authorized extension) | PASS WITH NOTES | 0 critical, 0 high, 0 medium, 2 low |

Fix and decision records: `decisions.md`, "Finalization · security fix round 1–3".

## Notes (low, accepted as debt)

- A nested `sub/.github/workflows/**` is not critical, because the pattern is root-anchored and
  GitHub reads only the root `.github`.
- `../` paths outside a subdirectory project no longer match anchored patterns. Such a path is
  already outside any footprint, so the outcome is incomplete.
- The remaining low findings from the first round are listed in the ADR's "Accepted debt" section.

## Pre-push scan (operator-authorized push of the feature branch for CI)

- betterleaks 1.9.0 over `ced58f3..76506ef` with the gate config found 1 hit: a public sample JWT
  in `benchmark/tasks/t1/forgerun-obligations-api.heldout.test.py`. That file is a copy of a test
  already on main, which contains the same fixture. The AWS documented example key
  `AKIAIOSFODNN7EXAMPLE` is in the same fixture.
- No credentials and no sensitive transcripts were found. The run records hold short excerpts of
  the agents' final messages.
- Three benchmark artifacts carry the local home path. The same path is already public on main.
