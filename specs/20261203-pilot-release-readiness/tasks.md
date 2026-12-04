---
spec: 20261203
generated: 2026-12-03
synced: 2026-12-04
---

# Tasks: Pilot and release readiness (WF-003)

Tasks marked **[HUMAN: Hn]** carry an external side effect (paid sessions, pushes, PRs,
dispatches, repo settings). The task does not start until the maintainer approves that
checkpoint, by name, for that step. Approving the plan approved none of them.

- [x] T1: Working copies and WF-003's parameterised `run.sh` — refs: AC-1.3, AC-2.1 — deps: none — domain: devops
  - touch: `../wellforge-plugin-v2781` (new worktree), `../wellforge-pilots-wf003` (new worktree), `../wellforge-pilots-wf003-neg` (new worktree), `../../audit-logs/WF-003/*`
  - done when: the three worktrees exist at the refs in the plan's "Working copies" table. `audit-logs/WF-003/run.sh --preflight-only` exits 0 against them. It exits 2 when the plugin dir's `plugin.json` is not 2.78.1, or when the pilot HEAD does not descend from `origin/main` (shown with a temporary wrong path). No `claude` invocation happens.

- [x] T2: `scripts/pilot-evidence.py` with fixture tests — refs: AC-1.1, AC-1.2, AC-1.3, AC-2.2, AC-3.1, AC-3.2, AC-3.3, AC-4.2, AC-5.3, AC-6.1 — deps: none — domain: backend
  - touch: `scripts/pilot-evidence.py`, `scripts/tests/pilot-evidence.test.py`, `scripts/tests/fixtures/pilot-evidence/**`, `scripts/check-all.sh`
  - done when: `python3 scripts/tests/pilot-evidence.test.py` passes every unit case in the plan's Test strategy rows: the SA-2 chain gives 3.42, not 9.22; a NOT GREEN run exits 1; zero runs exits 2; a FINDING red at another step is flagged; a FINDING without a follow_up fails lint; the `abandoned` guard fixture parses; NO RUN FOLLOWED is reported; the key allowlist is enforced. The suite is required by `check-all.sh`.

- [x] T3: `docs/RELEASING.md` pinned by `releasing-doc.test.py` — refs: AC-5.1, AC-5.2, AC-5.4 — deps: T2 (shared `check-all.sh`) — domain: devops
  - touch: `docs/RELEASING.md`, `scripts/tests/releasing-doc.test.py`, `scripts/check-all.sh`, `.github/workflows/ci.yml`
  - done when: the test passes on the real file and fails on each of the six mutated copies, including "cli section without formula". It runs in `check-all.sh` and as a `run:` line in ci.yml `hook-fixtures`. `check-docs.py` is green. release-guard's job list is unchanged.

- [x] T4: ADRs for the plan's decisions — refs: AC-6.1, AC-3.1 — deps: none — domain: adr-writer
  - touch: `docs/adr/20261203-pilot-evidence-in-repo.md`, `docs/adr/20261203-release-checklist-pinned-by-test.md`, `docs/adr/20261203-headless-session-cost-accounting.md`, `docs/adr/20261203-pilot-branch-policy.md`, `AGENTS.md`
  - done when: the four ADRs exist, each with the rejected alternatives from the plan. AGENTS.md has an index line for each. plan.md references them by path.

- [x] T5: Upgrade evidence — refs: AC-4.1, AC-4.2 — deps: T2 — domain: devops
  - touch: `docs/pilot/data/upgrades.json`, `docs/pilot/data/upgrade-scratch.json`, `../../audit-logs/WF-003/upgrade/*`
  - done when: `pilot-evidence.py upgrades` lists f134597, 7eb51f7, 2189a61 and 5fdd760, each with its following run (read-only `gh`). For spring-kotlin-react and hono-react, a scratch generation at v1.1.0 followed by `copier update` to the current template tag records the commands, files changed and conflict count, and every local gate task has rc = 0. A failure is recorded, not hidden.

- [x] T6: **[HUMAN: H1]** Observe a failed `continue-on-error` job at the guard (AC-5.3) — refs: AC-5.3 — deps: T2, T3 (shared `ci.yml`) — domain: devops
  - touch: `.github/workflows/ci.yml` (only on the throwaway branch `wf003-guard-observe`; on the WF-003 branch only if the fix is needed), `scripts/tests/release-guard.test.py`, `docs/adr/20261203-guard-reads-formula-completion-output.md`, `docs/pilot/data/guard-observation.json`, `specs/20261203-guard-followups/decisions.md`, `docs/VERSIONING.md`
  - done when: one dispatch on `wf003-guard-observe` is observed and the branch deleted, with the result in `guard-observation.json`. If the failure reads `failure`: decisions.md is closed with the run ID and VERSIONING cites it. If it reads `success`: the plan's guard fix lands with its four `release-guard.test.py` cases and the ADR, and an H1b re-dispatch shows the guard failing.

- [x] T7: **[HUMAN: H2, H3, G1/G2]** Catalog production feature flow, measured and pushed — refs: AC-1.1, AC-1.2, AC-1.3 — deps: T1, T2 — domain: devops (drives the headless sessions)
  - touch: `../wellforge-pilots-wf003/services/catalog/**`, `../../audit-logs/WF-003/run-catalog-*`, `docs/pilot/data/runs-catalog-*.json`, `docs/pilot/data/sessions-catalog.json`
  - done when: the pilot feature "product search by name prefix" is `status: done` with QE PASS, security PASS and eval ≥ 80. `feature` exits 0. After the H3 push, `runs` over `quality · catalog` at that SHA is recorded, green or not green as it is. `sessions` totals are recorded under SA-2. No invocation exceeds $6, and cumulative cost stays under $15.

- [x] T8: **[HUMAN: H4, H5, G1]** Storefront mvp feature flow, measured and pushed — refs: AC-2.1, AC-2.2 — deps: T7 (shared pilots worktree and budget) — domain: devops
  - touch: `../wellforge-pilots-wf003/services/storefront/**`, `../../audit-logs/WF-003/run-storefront-*`, `docs/pilot/data/runs-storefront-*.json`, `docs/pilot/data/sessions-storefront.json`, `docs/pilot/data/sessions-b01.json`
  - done when: the pilot feature "cart item count badge" is `status: done` with QE PASS. Its runs and sessions are recorded as in T7. `sessions-b01.json` is computed from `audit-logs/B-01` by the same command.

- [x] T9: **[HUMAN: H6]** Pilot branch policy (SA-1) — refs: AC-3.1 — deps: T8 (the feature pushes go in before protection) — domain: devops
  - touch: `docs/pilot/data/pilot-protection-before.json`, `docs/pilot/data/pilot-protection-after.json`
  - done when: on wellforge-pilots `main`, `allow_merge_commit=false`, linear history is required, the catalog, storefront and floor gate jobs are required checks, `enforce_admins=false` and no review is required. The before and after API responses are recorded.

- [x] T10: **[HUMAN: H7]** Negative gate cases 1a, 1b, 3a, 3b, 4a, 4b, 5, 6 — refs: AC-3.1, AC-3.2, AC-3.3, AC-3.4 — deps: T2, T9 — domain: devops
  - touch: `../wellforge-pilots-wf003-neg/**` (case branches only), `docs/pilot/data/cases.json`, `../../audit-logs/WF-003/neg/*`
  - done when: each case is pre-flighted locally with the gate's own tool, then frozen, pushed and opened as a draft PR. `case` records the run ID, job, step, log line and `required_check: true`. Each PR is closed unmerged and its branch deleted. `main == M0` holds before and after. Any case that does not go red is recorded as a FINDING with a follow-up, and never rewritten.

- [x] T11: **[HUMAN: H8]** Negative case 2 (secret scan), alone and last — refs: AC-3.1, AC-3.2, AC-3.3 — deps: T10 — domain: devops
  - touch: `../wellforge-pilots-wf003-neg/**` (the case-2 branch only), `docs/pilot/data/cases.json`
  - done when: the planted random value is caught by the secret scan in real CI, recorded without the value itself, the PR closed and the branch deleted at once, and `main == M0`. If push protection rejects the push, that is recorded, and any bypass waits for a new human decision.

- [x] T12: Evidence record and documentation — refs: AC-2.2, AC-6.1, AC-6.2, AC-6.3 — deps: T3, T4, T5, T6, T7, T8, T9, T10, T11 — domain: devops
  - touch: `docs/pilot/EVIDENCE.md`, `docs/pilot/data/**`, `docs/plans/PLAN.md`, `AGENTS.md`, `README.md`, `site/index.html`, `docs/VERSIONING.md`, `docs/RELEASING-CLI.md`, `scripts/README.md`, `docs/FEATURES.md`
  - done when: `pilot-evidence.py lint docs/pilot/EVIDENCE.md --data-dir docs/pilot/data` passes. The AC-6.2 and AC-6.3 greps from the Test strategy hold. `check-docs.py` is green. `mise run check -- --quick` is green, and `mise run check -- --preset spring-kotlin-react` and `--preset hono-react` are green.

- [x] T13: **[HUMAN: H9]** All gates green, spec → done, push — refs: all ACs — deps: T12 — domain: main loop
  - touch: `specs/20261203-pilot-release-readiness/*`
  - done when: `check-all.sh` (full) is green, QE PASS, owasp review PASS, eval ≥ 80, and `/wellforge:done` closes the spec. After H9, WF-003 is fast-forwarded to wellforge `main` and CI is green on it.
