## QE verdict: FAIL        (measured at a117268; full sha a117268f512106f59a41477478379171043a58d9)

Full mode, rigor production, risk critical, profile full. Supersedes the b1d1710 PASS (evidence-v1: the b1d1710..a117268 changes are inputs). Tree clean at start (`git status --short` empty, branch wf024-factory-performance). Nothing edited or committed except this file. No code changes, benchmarks or mutation runs.

Blocked rows: none. One defect (AC-5.1, documentation only).

### Evidence
- CI run 48664453131, headSha a117268f, completed/success, 60 jobs: 57 success, 3 skipped (checked with `gh run view`).
  - REQUIRED jobs, passed: "forgeworker real Docker (Linux, rootful dockerd)", "forgeworker real Docker (Linux, rootless dockerd as the runner user)", "adapter smoke test (codex)".
  - SKIPPED, none required: Homebrew formula (advisory), prompt evals (paid, optional), release guard (release tags only).
- CI runs every suite: `wellforge-plugin/scripts/check-docs.py` run by me at a117268 prints "docs consistent ... version 2.80.0 in sync" (it requires each test file in ci.yml). Independent grep: every tracked `*.test.*` is named in ci.yml except benchmark held-out fixtures (`benchmark/tasks/t1,t2`) and copier template files, which are not repo suites.
- Security confirmation at a117268 PASS: .forge/runs/20261210T224058-security-a117268.json (taken from the caller, not re-run).

### Focused suites run by me at a117268
| Suite | Result (was at b1d1710) |
|---|---|
| native-gate.test.py | 130/0 (126) |
| forge-state.test.py | 398/0 (391) |
| workflow.test.py | 1024/0 (1011) |
| evidence-replay.test.py | 208/0 (204) |
| context-pack.test.py | 24/0 |
| run-report.test.py | 71/0 |
| security-triggers.test.py | 73/0 |
| scripts/tests workflow-prose / workflow-compat / adapters-drift / codex-plugin | 95/0, 166/0, 18/0, 25/0 |
| post-spec-guard.test.sh | 175/0 |

### Delta rows (b1d1710..a117268), assertions seen in the diff
| Row | Evidence | Result |
|---|---|---|
| AC-6.2 goal validation | native-gate.test.py: `## Goal` without title accepted (goal {text "Say hello.", from "## Goal"}); empty Goal section falls back to title and never borrows the next section; spec with no goal refused ("states no goal") and gets no base | PASS |
| full-profile `tests: unmodelled` | workflow.test.py `full_profile_tests_check_tests`, per spike/mvp/production: policy is "unmodelled"; dropping it gives policy-missing (exit 1); removing the verification as well is still rejected; compiled gate blocks nothing; native/production stays blocking | PASS |
| rubric_version | forge-state.test.py: order project gates/, then .wellforge-gates/, then bundled; quotes/comments stripped; first file without a version gives None; no rubric gives None; eval environment carries it | PASS |
| native ADR points at plan §11 (AC-4.3) | docs/adr/20261210-native-profile-and-risk-v2.md links plan §11 and says relaxations are defined there; check-docs green | PASS |
| AC-5.1 amendment vs benchmark.md | see AC-5.1 below | FAIL |

### AC verdicts (28 ACs counted in spec.md)
Rows 1.1-6.8 other than the delta rows rest on the suites above re-run green at a117268; the assertion-level mapping is carried from the b1d1710 pass and not re-read by me, except where stated.
| AC | Evidence | Result |
|---|---|---|
| 1.1 | forge-state, post-spec-guard 175/0 | PASS |
| 1.2 | workflow-prose 95/0 | PASS |
| 1.3 | forge-state schedule fixtures | PASS |
| 1.4 | forge-state 398/0 | PASS |
| 1.5 | workflow-prose, workflow-compat 166/0 | PASS |
| 2.1 | evidence-replay 208/0, forge-state | PASS |
| 2.2 | forge-state, evidence-replay | PASS |
| 2.3 | evidence-replay shadow-mode parity | PASS |
| 2.4 | forge-state scope targeted/full | PASS |
| 2.5 | forge-state eval/trace fixtures; rubric_version (new) | PASS |
| 3.1 | forge-state risk fixtures | PASS |
| 3.2 | security-triggers 73/0 | PASS |
| 3.3 | post-spec-guard 175/0 | PASS |
| 4.1 | context-pack 24/0 | PASS |
| 4.2 | workflow-prose | PASS |
| 4.3 | check-docs green; ADR points at plan §11 | PASS |
| 4.4 | post-spec-guard, hook tests | PASS |
| 4.5 | run-report 71/0, native-gate 130/0 | PASS |
| 5.1 | benchmark.md matches the amended AC on: every executed run classified (8 rows: completed t1-D, t2-D, t2-E; incomplete t1-A, t1-B, t1-C, t2-C; invalid t1-D-auth-fault); capped/failed/invalid included; token target "missed" stated (3.1x D); no claim of the original A/B/C matrix; no significance claim ("one run per arm, so there is no variance"). It does NOT list the omitted cells: the words omitted/omit do not appear; t2-A and t2-B are never named; only "T3, T4 and further runs are not executed" and "no T3/T4". The omitted list lives in plan §6.1, not in benchmark.md (D1). The "Wall" column never states it excludes human wait (D2) | FAIL |
| 5.2 | CI at a117268: both real-Docker jobs and codex smoke success; WF-007/WF-008 suites inside the 57 passed jobs | PASS |
| 6.1 | workflow.test.py 1024/0, workflow-compat 166/0; full-profile tests row | PASS |
| 6.2 | native-gate 130/0 incl. new goal cases | PASS |
| 6.3 | native-gate 130/0 | PASS |
| 6.4 | workflow.test.py profile-weakens, catalogue | PASS |
| 6.5 | native-gate | PASS |
| 6.6 | native-gate | PASS |
| 6.7 | post-spec-guard 175/0, security-triggers | PASS |
| 6.8 | native-gate enforcement tests; benchmark/results/t1-E.smoke.json and t2-E.json exist; CI green | PASS |

27/28 PASS, 1 FAIL.

### Defects
1. D1 (AC-5.1, missed earlier: b1d1710 passed it on the old wording): specs/20261210-factory-performance/benchmark/benchmark.md has no omitted-cells list. Repro: `grep -n -i 'omit' benchmark/benchmark.md` returns nothing; t2-A and t2-B absent. Plan §6.1 "Deliberately omitted: t2-A, t2-B, all of T3 and T4" is the source to copy.
2. D2 (same row, minor): benchmark.md does not state the elapsed basis ("excluding human wait") that the AC requires; the Wall column is unqualified. Either a one-line statement or the AC wording needs to change.
Both are fixed by editing benchmark.md; no code or test changes. Not new since the fix round: they predate it (missed earlier).

Environment faults: none. Owasp-reviewer: not recommended (security PASS at a117268 already on record).
