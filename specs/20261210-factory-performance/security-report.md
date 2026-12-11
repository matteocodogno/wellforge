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

## Evidence chain for the final candidate, and a reporting limitation (2026-12-11)

**One full review, then incremental confirmations.** The final candidate's security evidence is
cumulative. It is not a single full review.
- The **full review** was at `e55c3cb`: the whole branch diff `ced58f3..e55c3cb`, 28 commits.
  It returned REVIEW REQUIRED (1 high, 5 medium, 7 low).
- **Fix-round confirmations**, each over one fix commit:
  - `a3cafff`: REVIEW REQUIRED, 2 medium;
  - `3600e3d`: REVIEW REQUIRED;
  - `76506ef`: PASS WITH NOTES.
- **Incremental confirmations**, each over the full diff since the previous one, all PASS with
  0 new findings:
  - `76506ef..b1d1710`;
  - `b1d1710..a117268` (excluding 2 report-only commits);
  - `a117268..888b7ad`;
  - `888b7ad..14b2f70`;
  - `14b2f70..ae19454`.
- **Contiguity**, checked with `git rev-list` on each link:
  - every commit from `ced58f3` to the eval candidate `ae19454` lies in a reviewed diff, except
    QE and eval report outputs (`9e75fa0`, `ae63e05`, `8c5ae68`, `e0e04d6`, `cabd949`);
  - `184e67f` is lifecycle only (`status`, `done`, the T10 checkbox);
  - all of those are non-inputs under evidence-v1.

Together the chain is valid evidence for the final candidate. None of the incremental
confirmations is a full review.

**Reporting limitation (records preserved, not rewritten).** The traces for the six incremental
confirmations (`b1d1710`, `a117268`, `888b7ad`, `14b2f70`, `ae19454`, and the operator-authorized
`76506ef` round) record `evidence.security.scope: "full"`. evidence-v1 has only `full` or
`targeted`, so it cannot say "incremental on a full chain". The 16:44 trace for `b1d1710` also
says "plus full-scope confirmation"; that review covered `76506ef..b1d1710` only. Each trace's
`agents[].scope` text states the delta it actually covered. Three of the confirmations took
9–12 s, consistent with markdown-only or pin-only deltas. An `incremental` scope kind is recorded
as debt (docs/plans/PLAN.md, Phase 57).
